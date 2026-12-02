"""Read WndDevice layouts and stage the verified empty Stu serial baud change."""
from __future__ import annotations

from contextlib import contextmanager
import csv
import hashlib
from ipaddress import IPv4Address
import json
import os
from pathlib import Path, PureWindowsPath
import stat
import re
import struct
import sys
from tempfile import TemporaryDirectory

import native_format as native
from mcs_window_archive import Reader


DOCUMENT_PREFIX = {
    "Pro": bytes.fromhex("0100000000cdcccccccc1cc840"),
    "Stu": bytes.fromhex("0400000000cdcccccccc1cc840"),
}
DOCUMENT_NAME = "MCGS-SET DOCUMENT;VERSION 01.00"
EMPTY_LIST = b"\x00\x00"
PRO_SIMULATOR_TAG = bytes.fromhex("0100ffff00000700") + b"CDevDll"
# Installed Pro OEM E/G and 4.3-inch examples carry two verified simulator
# archive variants. The root, name and path match. Channels remain opaque.
PRO_SIMULATOR_BYTES = 1246
PRO_SIMULATOR_SHA256 = frozenset((
    "62a4e6c830555660fd663b904ce84963480b95092ffb26b1dcf9aed71c4ba905",
    "5afc8fe950d5bdb3c73ae91b989bf17ece89dfe8fc7f2401e2371e914ad12626",
))
PRO_SIMULATOR_PATH_OFFSET = 386
SERIAL_PARENT_TAG = bytes.fromhex("0100ffff00000b00") + b"CDevHalComm"
SERIAL_PARENT_FIELDS = struct.pack("<8IH3I", 1, 0, 1, 0, 0, 0, 0, 0, 0, 0, 1, 0)
SERIAL_PARENT_TRAILER = struct.pack("<10I", 0, 0, 1, 0, 0, 0, 0, 3, 60, 0) + bytes.fromhex("fffeff00ffffffff")
SERIAL_BAUD_RATES = {6: 9600, 8: 19200}
ETHERNET_PARENT_TAG = bytes.fromhex("0100ffff00000c00") + b"CDevHalTcpip"
ETHERNET_PARENT_FIELDS = struct.pack("<4IH", 1, 0, 4, 0, 0)
ETHERNET_CHILD_TAG = bytes.fromhex("0100ffff00000d00") + b"CDeviceDllTag"
ETHERNET_CHILD_FIELDS = struct.pack("<5I", 1, 1, 4, 0, 0)
ETHERNET_CHILD_PAYLOAD_SIZE = 242999
CSV_FIELDS = (
    "window_id", "parent_path", "device_path", "driver_key", "driver_path",
    "channel_index", "variable_name", "address", "data_type", "channel_processing",
)


def _wide_text(reader: Reader):
    value, _, wide = reader.cstring()
    if not wide or "\0" in value or not value.strip():
        raise ValueError("Device archive text does not match the recognized format")
    return str(value)


def _expect_bytes(reader: Reader, expected: bytes, context: str):
    if reader.take(len(expected)) != expected:
        raise ValueError(f"Unrecognized {context}")


def _require_end(reader: Reader):
    if reader.pos != len(reader.data):
        raise ValueError("Unrecognized device archive tail")


def _device_node(name, driver, native_class, *, driver_path=None, parent_path=(), children=None, channels=None, properties=None):
    return {
        "name": name,
        "path": [*parent_path, name],
        "parent_path": list(parent_path),
        "native_class": native_class,
        "driver_key": driver,
        "driver_path": driver_path,
        "children": [] if children is None else children,
        "channels": [] if channels is None else channels,
        "channel_count": None if channels is None else len(channels),
        "channels_status": "unsupported" if channels is None else "recognized",
        "properties": {} if properties is None else properties,
    }


def _stu_serial_parent(reader: Reader):
    _expect_bytes(reader, SERIAL_PARENT_TAG, "Stu serial parent tag")
    name = _wide_text(reader)
    driver = _wide_text(reader)
    if driver != "通用父设备_串口":
        raise ValueError("Unrecognized Stu serial driver identity")
    _expect_bytes(reader, SERIAL_PARENT_FIELDS, "Stu empty serial parent fields")
    baud_offset = reader.pos
    baud_rate = SERIAL_BAUD_RATES.get(reader.u32())
    if baud_rate is None or reader.u32() != 1:
        raise ValueError("Unrecognized Stu serial parameters")
    _expect_bytes(reader, SERIAL_PARENT_TRAILER, "Stu empty serial parent tail")
    _require_end(reader)
    node = _device_node(name, driver, "CDevHalComm", channels=[], properties={
        "port": 1, "baud_rate": baud_rate, "data_bits": 8, "stop_bits": 1, "parity": "none",
    })
    return node, baud_offset


def _stu_ethernet_parent(reader: Reader):
    _expect_bytes(reader, ETHERNET_PARENT_TAG, "Stu Ethernet parent tag")
    name = _wide_text(reader)
    driver = _wide_text(reader)
    if driver != "通用父设备_以太网":
        raise ValueError("Unrecognized Stu Ethernet driver identity")
    _expect_bytes(reader, ETHERNET_PARENT_FIELDS, "Stu Ethernet parent fields")
    _expect_bytes(reader, ETHERNET_CHILD_TAG, "Stu Ethernet child tag")
    child = _wide_text(reader)
    child_driver = _wide_text(reader)
    if child != "设备0" or child_driver != "Inovance_EVOs_Ethernet_FreeTag":
        raise ValueError("Unrecognized Stu Ethernet child identity")
    _expect_bytes(reader, ETHERNET_CHILD_FIELDS, "Stu Ethernet child fields")
    reader.take(ETHERNET_CHILD_PAYLOAD_SIZE)
    local = _wide_text(reader)
    remote = _wide_text(reader)
    local_port, remote_port, mode, option = struct.unpack("<4I", reader.take(16))
    if (local_port, mode, option) != (0, 1, 0) or not 1 <= remote_port <= 65535:
        raise ValueError("Unrecognized Stu Ethernet endpoint layout")
    if any(not IPv4Address(value).is_loopback or str(IPv4Address(value)) != value for value in (local, remote)):
        raise ValueError("Unrecognized Stu Ethernet endpoints")
    _require_end(reader)
    child_node = _device_node(child, child_driver, "CDeviceDllTag", parent_path=(name,))
    return _device_node(name, driver, "CDevHalTcpip", children=[child_node], channels=[], properties={
        "local_ip": local, "local_port": local_port, "remote_ip": remote, "remote_port": remote_port,
    })


def _pro_oem_simulator(reader: Reader):
    _expect_bytes(reader, PRO_SIMULATOR_TAG, "Pro OEM simulator root tag")
    name = _wide_text(reader)
    driver = _wide_text(reader)
    if name != "设备1" or driver != "模拟设备":
        raise ValueError("Unrecognized Pro OEM simulator identity")
    reader.take(PRO_SIMULATOR_PATH_OFFSET - reader.pos)
    path = _wide_text(reader)
    filesystem_path = PureWindowsPath(path)
    if not filesystem_path.is_absolute() or filesystem_path.name.casefold() != "monidevdrv.ui":
        raise ValueError("Unrecognized Pro OEM simulator path")
    return _device_node(name, driver, "CDevDll", driver_path=path)


def _device_document(archive: bytes, family: str):
    if family not in DOCUMENT_PREFIX:
        raise ValueError("Unsupported device archive family")
    reader = Reader(archive)
    _expect_bytes(reader, DOCUMENT_PREFIX[family], f"{family} device document header")
    if _wide_text(reader) != DOCUMENT_NAME:
        raise ValueError("Unrecognized device document name")
    return reader


def parse_wnd_device(archive: bytes, family: str):
    """Return only devices whose record boundaries and owning relationships were verified."""
    reader = _device_document(archive, family)
    if archive[reader.pos:] == EMPTY_LIST:
        return []
    if family == "Stu":
        if archive.startswith(SERIAL_PARENT_TAG, reader.pos):
            node, _ = _stu_serial_parent(reader)
            return [node]
        if archive.startswith(ETHERNET_PARENT_TAG, reader.pos):
            return [_stu_ethernet_parent(reader)]
    elif len(archive) == PRO_SIMULATOR_BYTES and hashlib.sha256(archive).hexdigest() in PRO_SIMULATOR_SHA256:
        return [_pro_oem_simulator(reader)]
    raise ValueError(f"Unrecognized {family} populated device archive")


def _canonical_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


@contextmanager
def new_device_output(output, suffix):
    """Reserve a new output directory and clear it only if it stays empty on failure."""
    output = Path(output).absolute()
    directory = output.parent
    if output.suffix.lower() != suffix or not directory.parent.is_dir():
        raise ValueError(f"A new {suffix} file in a new output directory with an existing parent is required")
    for ancestor in output.parents:
        try:
            entry = ancestor.lstat()
        except FileNotFoundError:
            if ancestor != directory:
                raise
            continue
        if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Linked device output paths are unsupported")
    if directory.exists():
        raise FileExistsError("Device output directory must be new")
    directory.mkdir()
    try:
        yield output
    except BaseException:
        try:
            directory.rmdir()
        except OSError:
            pass
        raise


def wnd_device_table_sha256(table):
    """Hash complete schema and rows, preserving row multiplicity and field order."""
    canonical = dict(table, rows=sorted(table["rows"], key=_canonical_json))
    if "indexes" in canonical:
        canonical["indexes"] = sorted(canonical["indexes"], key=_canonical_json)
    return hashlib.sha256(_canonical_json(canonical).encode("ascii")).hexdigest()


def _stu_serial_replacement(old_blob):
    plain = native.archive(old_blob)
    parent, baud_offset = _stu_serial_parent(_device_document(plain, "Stu"))
    next_rate, next_code = next((rate, code) for code, rate in SERIAL_BAUD_RATES.items()
                               if rate != parent["properties"]["baud_rate"])
    new_plain = plain[:baud_offset] + struct.pack("<I", next_code) + plain[baud_offset + 4:]
    new_blob = native.wrap_like(old_blob, new_plain)
    if native.archive(new_blob) != new_plain:
        raise ValueError("Stu serial baud archive wrapping did not roundtrip")
    return parent, next_rate, new_blob


def stage_stu_serial_baud_rate(data, operation, family):
    """Change only the one proved baud field in an in-memory candidate."""
    if family != "Stu":
        raise ValueError("Stu serial baud editing requires a Stu project")
    required = {"wnd_device_table_sha256", "window_id", "device_path", "before", "after"}
    if not isinstance(operation, dict) or operation.keys() != required:
        raise ValueError("Stu serial baud edit requires wnd_device_table_sha256, window_id, device_path, before and after")
    requested_sha = operation["wnd_device_table_sha256"]
    rates = SERIAL_BAUD_RATES.values()
    before, after = operation["before"], operation["after"]
    if (not isinstance(requested_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", requested_sha)
            or type(operation["window_id"]) is not int or operation["window_id"] != 1
            or type(before) is not int or type(after) is not int or before not in rates or after not in rates or before == after):
        raise ValueError("Stu serial baud edit requires a table SHA-256, window ID 1 and a 9600/19200 change")
    table = data.get("WndDevice")
    if table is None or wnd_device_table_sha256(table) != requested_sha.lower():
        raise ValueError("WndDevice table SHA256 mismatch")
    rows = table["rows"]
    if len(rows) != 1 or rows[0]["iWndDevID"] != operation["window_id"] or rows[0]["iDeleteFlag"] not in (None, 0):
        raise ValueError("Stu serial baud edit requires the sole current native device window")
    for name in ("DDEConnection", "DDEConnectionPoint"):
        if name not in data or data[name]["rows"]:
            raise ValueError("Stu serial baud edit requires empty original DDE tables")
    row, = rows
    old_blob = row["lbObjects"]
    parent, next_rate, new_blob = _stu_serial_replacement(old_blob)
    if parent["path"] != operation["device_path"] or parent["properties"]["baud_rate"] != before or next_rate != after:
        raise ValueError("Stu serial parent path or baud preimage differs")
    row["lbObjects"] = new_blob
    return {
        "window_id": row["iWndDevID"],
        "window_name": row["strWndDevName"],
        "device_path": parent["path"],
        "before": before,
        "after": after,
        "before_table_sha256": requested_sha.lower(),
        "after_table_sha256": wnd_device_table_sha256(table),
        "before_blob_sha256": hashlib.sha256(native.binary(old_blob)).hexdigest(),
        "after_blob_sha256": hashlib.sha256(native.binary(new_blob)).hexdigest(),
    }


def _walk_devices(devices):
    for device in devices:
        yield device
        yield from _walk_devices(device["children"])


def inspect_devices(data, family):
    """Inventory live WndDevice rows. Unknown archives and channel data remain explicit."""
    windows = []
    unsupported_windows = []
    unsupported_channels = []
    table = data.get("WndDevice")
    for index, row in enumerate(table["rows"] if table is not None else []):
        window = {
            "row_index": index,
            "window_id": row.get("iWndDevID"),
            "window_name": row.get("strWndDevName"),
            "archive_sha256": None,
            "blob_sha256": None,
            "devices": [],
        }
        try:
            blob = native.binary(row.get("lbObjects"))
            window["blob_sha256"] = hashlib.sha256(blob).hexdigest()
            archive = native.archive(row["lbObjects"])
            window["archive_sha256"] = hashlib.sha256(archive).hexdigest()
            if row.get("iDeleteFlag") not in (None, 0):
                raise ValueError("Device window is marked deleted")
            window["devices"] = parse_wnd_device(archive, family)
        except (ValueError, TypeError, KeyError, struct.error) as error:
            window["status"] = "unsupported"
            unsupported_windows.append({"row_index": index, "window_id": window["window_id"], "reason": str(error)})
        else:
            unread_channels = [device["path"] for device in _walk_devices(window["devices"])
                               if device["channels_status"] == "unsupported"]
            unsupported_channels.extend({"row_index": index, "window_id": window["window_id"], "device_path": path}
                                        for path in unread_channels)
            window["status"] = "partial" if unread_channels else "recognized" if window["devices"] else "empty"
        windows.append(window)
    return {
        "table_present": table is not None,
        "wnd_device_table_sha256": wnd_device_table_sha256(table) if table is not None else None,
        "windows": windows,
        "unsupported_windows": unsupported_windows,
        "unsupported_channels": unsupported_channels,
        "complete": table is not None and not (unsupported_windows or unsupported_channels),
    }


def _csv_cell(value):
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n"))
                                  or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))):
        return "'" + value
    return value


def export_device_channels(report, output):
    """Write a new spreadsheet-safe CSV of recognized channels, with unknowns in the JSON report."""
    output = Path(output)
    rows = []
    for window in report["windows"]:
        for device in _walk_devices(window["devices"]):
            if device["channels_status"] != "recognized":
                continue
            for channel in device["channels"]:
                row = {field: channel[field] for field in ("channel_index", "variable_name", "address", "data_type")}
                row["channel_processing"] = channel.get("channel_processing")
                row.update({"window_id": window["window_id"],
                            "parent_path": json.dumps(device["parent_path"], ensure_ascii=False),
                            "device_path": json.dumps(device["path"], ensure_ascii=False),
                            "driver_key": device["driver_key"], "driver_path": device["driver_path"]})
                rows.append({name: _csv_cell(value) for name, value in row.items()})
    with TemporaryDirectory(prefix=".mcgs-device-export-", dir=output.parent) as directory:
        candidate = Path(directory) / output.name
        with candidate.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS, quoting=csv.QUOTE_ALL)
            writer.writeheader()
            writer.writerows(rows)
        if os.name == "nt":
            candidate.rename(output)
        else:
            os.link(candidate, output)
    return {"path": str(output), "channel_rows": len(rows), "complete": report["complete"]}


if __name__ == "__main__":
    # Private database worker handshake. Input BLOBs are sent over stdin.
    request = json.load(sys.stdin)
    _, _, expected = _stu_serial_replacement(request["before"])
    if native.binary(expected) != native.binary(request["after"]):
        raise ValueError("Stu serial database replacement is outside the verified baud field")
    print("verified-stu-serial-baud")
