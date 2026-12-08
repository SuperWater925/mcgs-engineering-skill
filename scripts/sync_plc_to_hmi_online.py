#!/usr/bin/env python3
"""McgsStu 在线原生自动导入端到端客户端（技能内置集成版）。

串联能力：
1. plc_export_tags.py（支持纯离线 --plc-project / --inoapp / --plcopen、实时 --ifa-addr 或直接 --xml）
2. 既有热挂载连接（run.ps1 turnkey prepare-online --family stu 生成的 connection.json）
3. 原生在线命令链：capabilities -> device-catalog -> device-freetag-import -> compile(F4) -> project-save -> 全量回读核验
4. 可选 activate-engine 子命令，支持在隔离桥接会话中通过 select_engine.py 原子切换自定义候选引擎。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid


SKILL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLC_EXPORT_SCRIPT = SKILL_ROOT / "scripts" / "plc_export_tags.py"
DEFAULT_LOCATE_PY = SKILL_ROOT / "assets" / "stu-native" / "profile" / "locate.py"

ENGINE_FAMILY = "McgsStu"
PORTABLE_CONTRACT = "mcgs-portable-engine/v1"
BINDING_SCHEMA = "mcgs-portable-engine-binding/v1"

READ_OPS = {"inspect", "capabilities", "page-catalog", "data-catalog", "device-catalog"}
WRITE_OPS = {"data-create-batch", "device-freetag-import", "project-save"}
SUPPORTED_OPS = READ_OPS | WRITE_OPS | {"compile"}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def encode_json(data: object) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def read_json(path: Path) -> dict:
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return obj


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_json(data))


def run_subprocess_json(cmd: list[str], cwd: Path | None = None) -> dict:
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, encoding="utf-8", errors="replace")
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed (exit={proc.returncode}): {' '.join(cmd)}\nSTDOUT: {stdout}\nSTDERR: {stderr}")
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Non-JSON output from {' '.join(cmd)}: {stdout}\nSTDERR: {stderr}") from exc


def locate_profile_for_editor(editor_exe: Path, out_profile: Path, locate_py: Path = DEFAULT_LOCATE_PY) -> Path:
    """Run dynamic RTTI + control-flow locator against the live editor executable."""
    out_profile.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(locate_py), "--editor", str(editor_exe), "--out", str(out_profile), "--overwrite"]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"locate.py failed (exit={proc.returncode}): {proc.stderr or proc.stdout}")
    return out_profile


def activate_candidate_engine(
    connection_path: Path,
    stage_dir: Path,
    out_connection_path: Path,
    engine_dll: Path,
    profile_json: Path | None = None,
    locate_live: bool = False,
    skill_root: Path = SKILL_ROOT,
) -> dict:
    """Stage & atomically hot-swap ONLY this bridge's active-engine.json to a custom candidate DLL."""
    conn = read_json(connection_path)
    if conn.get("status") != "connected":
        raise ValueError(f"Connection file is not connected: {connection_path}")

    scope_cfg_path = Path(conn["scope_config"]).resolve()
    orig_scope = read_json(scope_cfg_path)
    task_root = Path(orig_scope["task_root"]).resolve()
    runtime_root = Path(orig_scope["runtime_root"]).resolve()
    install_root = Path(orig_scope["install_root"]).resolve()
    editor_exe = Path(orig_scope.get("editor_executable", conn["target"]["editor"])).resolve()

    active_asm = Path(conn["active_engine"]["assembly"]).resolve()
    bootstrap_root = active_asm.parent.parent
    select_py = skill_root / "assets" / "pro-native-bridge" / "bootstrap" / "select_engine.py"
    if not select_py.is_file():
        raise FileNotFoundError(f"select_engine.py not found: {select_py}")

    status_info = run_subprocess_json([sys.executable, str(select_py), "--bootstrap-root", str(bootstrap_root), "--status"])
    manifest_sha = status_info["manifest_sha256"]

    stage_dir = stage_dir.resolve()
    if stage_dir.is_relative_to(runtime_root) or runtime_root.is_relative_to(stage_dir):
        raise ValueError(f"Stage directory {stage_dir} must be disjoint from runtime_root {runtime_root}")
    stage_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir = stage_dir / "task-evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)

    staged_profile = evidence_dir / "stu-roles.json"
    if locate_live or profile_json is None or not profile_json.is_file():
        locate_profile_for_editor(editor_exe, staged_profile, skill_root / "assets/stu-native/profile/locate.py")
    else:
        shutil.copy2(profile_json, staged_profile)

    profile_bytes = staged_profile.read_bytes()
    profile_sha = sha256_bytes(profile_bytes)
    profile_obj = json.loads(profile_bytes.decode("utf-8-sig"))
    for cap in ("device-catalog", "data-create-batch", "device-freetag-import", "project-save"):
        state = profile_obj.get("capabilities", {}).get(cap, {}).get("state")
        if state != "verified":
            raise RuntimeError(f"Candidate role profile capability '{cap}' is not verified (state={state})")

    binding_path = stage_dir / "stu-binding.json"
    binding_obj = {
        "schema": BINDING_SCHEMA,
        "engine_contract": PORTABLE_CONTRACT,
        "family": "stu",
        "editor_executable": str(editor_exe),
        "profile_index_file": str(staged_profile),
        "profile_index_sha256": profile_sha,
    }
    binding_raw = encode_json(binding_obj)
    binding_path.write_bytes(binding_raw)
    binding_sha = sha256_bytes(binding_raw)

    nonce = uuid.uuid4().hex[:12]
    staged_dll = stage_dir / f"McgsStuCandidate.{nonce}.dll"
    staged_scope = stage_dir / f"McgsStuCandidate.{nonce}.scope.json"
    shutil.copy2(engine_dll, staged_dll)
    dll_sha = sha256_file(staged_dll)

    scope_obj = {
        "schema": 1,
        "task_root": str(task_root),
        "engineering_root": str(stage_dir),
        "runtime_root": str(runtime_root),
        "install_root": str(install_root),
        "editor_executable": str(editor_exe),
        "transport_client_file": orig_scope["transport_client_file"],
        "transport_client_sha256": orig_scope["transport_client_sha256"],
        "portable_engine_contract": PORTABLE_CONTRACT,
        "portable_binding_file": str(binding_path),
        "portable_binding_sha256": binding_sha,
    }
    scope_raw = encode_json(scope_obj)
    staged_scope.write_bytes(scope_raw)
    scope_sha = sha256_bytes(scope_raw)

    sel_result = run_subprocess_json([
        sys.executable, str(select_py),
        "--bootstrap-root", str(bootstrap_root),
        "--engine-file", str(staged_dll),
        "--engine-scope-file", str(staged_scope),
        "--engine-sha256", dll_sha,
        "--engine-scope-sha256", scope_sha,
        "--manifest-sha256", manifest_sha,
    ])

    new_active = sel_result.get("planned_selection") or sel_result.get("selection")
    deployed_dll = Path(new_active["assembly"]).resolve()
    deployed_scope = deployed_dll.with_suffix(".scope.json")

    updated_conn = dict(conn)
    updated_conn["scope_config"] = str(deployed_scope)
    updated_conn["scope_sha256"] = scope_sha
    updated_conn["active_engine"] = new_active
    updated_conn["candidate_engine_activated"] = True
    updated_conn["candidate_engine_source_dll"] = str(engine_dll.resolve())
    updated_conn["candidate_profile_sha256"] = profile_sha
    write_json(out_connection_path, updated_conn)

    return {
        "ok": True,
        "status": sel_result.get("status", "engine_selected_file_only"),
        "connection_file": str(out_connection_path.resolve()),
        "deployed_dll": str(deployed_dll),
        "deployed_scope": str(deployed_scope),
        "engine_sha256": dll_sha,
        "scope_sha256": scope_sha,
        "profile_sha256": profile_sha,
        "bootstrap_root": str(bootstrap_root),
    }


class OnlineStuBridge:
    """Thin verified transport wrapper using the skill's native_delivery_config + edit_batch_client."""

    def __init__(self, connection_path: Path, skill_root: Path = SKILL_ROOT) -> None:
        self.connection_path = connection_path.resolve()
        self.conn = read_json(self.connection_path)
        if self.conn.get("status") != "connected":
            raise ValueError(f"Connection receipt is not connected: {self.connection_path}")
        target = self.conn["target"]
        active = self.conn["active_engine"]
        self.editor = Path(target["editor"]).resolve()
        self.scope_file = Path(self.conn["scope_config"]).resolve()
        self.scope_sha = self.conn["scope_sha256"]
        self.engine_sha = active["sha256"]
        self.bootstrap_sha = active["bootstrap_scope_sha256"]
        self.process_id = int(target["pid"])
        self.thread_id = int(target["ui_thread"])
        self.creation_filetime = int(target["creation_filetime"])

        client_dir = skill_root / "assets" / "pro-native-bridge" / "client"
        if str(client_dir) not in sys.path:
            sys.path.insert(0, str(client_dir))

        for mod_name in ("edit_batch_client", "native_delivery_config"):
            if mod_name in sys.modules:
                del sys.modules[mod_name]

        import native_delivery_config  # type: ignore
        self.layout = native_delivery_config.configure(str(self.scope_file), self.scope_sha)
        if self.layout.editor_executable != self.editor:
            raise ValueError("Delivery scope editor differs from connection editor")
        import edit_batch_client  # type: ignore
        self.queue = edit_batch_client
        self.transport = edit_batch_client.load_client()

    def call(self, op: str, project: Path, options: dict | None = None, timeout: float = 120.0, request_id: str | None = None) -> dict:
        if op not in SUPPORTED_OPS:
            raise ValueError(f"Unsupported Stu online op: {op}")
        project_abs = project.expanduser().resolve(strict=True)
        req: dict = {
            "op": op,
            "expected_project": str(project_abs),
            "expected_engine_family": ENGINE_FAMILY,
            "expected_process_id": self.process_id,
            "expected_ui_thread_id": self.thread_id,
            "expected_creation_filetime": self.creation_filetime,
        }
        if options is not None:
            req["options"] = options
        rid = request_id or f"stu-{op}-{uuid.uuid4().hex[:16]}"
        try:
            raw = self.queue.submit(req, rid, timeout)
        except (self.transport.SubmissionError, self.transport.QueueTimeout) as exc:
            return {
                "ok": False,
                "op": op,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "transport_state": getattr(exc, "state", None),
                "automatic_retry": False,
            }
        return self._verify_receipt(raw, op, project_abs)

    def _verify_receipt(self, receipt: dict, op: str, project: Path) -> dict:
        if receipt.get("ok") is not True:
            return receipt
        expected = {
            "op": op,
            "engine_family": ENGINE_FAMILY,
            "process_id": self.process_id,
            "thread_id": self.thread_id,
            "creation_filetime": self.creation_filetime,
            "engineering_delivery_scope_sha256": self.scope_sha,
            "bridge_bootstrap_scope_sha256": self.bootstrap_sha,
            "engine_sha256": self.engine_sha,
        }
        if op in READ_OPS:
            expected["read_only"] = True
        mismatches = [k for k, v in expected.items() if type(receipt.get(k)) is not type(v) or receipt.get(k) != v]
        for pkey in ("project_path", "application_project_path"):
            val = receipt.get(pkey)
            if not isinstance(val, str) or Path(val).resolve() != project:
                mismatches.append(pkey)
        if mismatches:
            return {
                "ok": False,
                "status": "native_receipt_identity_mismatch",
                "mismatches": mismatches,
                "native_receipt": receipt,
                "automatic_retry": False,
            }
        return receipt


def run_plc_export(args: argparse.Namespace, work_dir: Path) -> tuple[Path, Path | None, dict]:
    """Run scripts/plc_export_tags.py if requested, returning (xml_path, manifest_path, meta)."""
    if args.xml:
        xml_path = Path(args.xml).resolve(strict=True)
        manifest_path = Path(args.tags_manifest).resolve(strict=True) if args.tags_manifest else None
        return xml_path, manifest_path, {"source": "direct_xml", "xml_path": str(xml_path)}

    export_dir = work_dir / "01_plc_export"
    export_dir.mkdir(parents=True, exist_ok=True)
    xml_out = export_dir / "plc_symbols.xml"
    manifest_out = export_dir / "plc_tags_manifest.json"

    cmd = [sys.executable, "-B", "-X", "utf8", str(args.plc_export_script)]
    if args.ifa_addr:
        cmd += ["--addr", args.ifa_addr]
        if args.ifa_tool:
            cmd += ["--ifa-tool", args.ifa_tool]
        if args.device_id:
            cmd += ["--device-id", args.device_id]
        if args.no_inoapp:
            cmd += ["--no-inoapp"]
    elif args.plc_project:
        cmd += ["--project", str(Path(args.plc_project).resolve(strict=True))]
    elif args.inoapp:
        cmd += ["--inoapp", str(Path(args.inoapp).resolve(strict=True))]
    elif args.plcopen:
        cmd += ["--plcopen", str(Path(args.plcopen).resolve(strict=True))]
    else:
        raise ValueError("Specify one of --xml, --ifa-addr, --plc-project, --inoapp, or --plcopen")

    cmd += [
        "--xml-out", str(xml_out),
        "--manifest-out", str(manifest_out),
        "--device-prefix", args.var_prefix.rstrip("_") if args.var_prefix else args.device,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not xml_out.is_file():
        raise RuntimeError(f"plc-export-tags failed (exit={proc.returncode}):\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    return xml_out, (manifest_out if manifest_out.is_file() else None), {
        "source": "plc_export_tags",
        "command": cmd,
        "xml_path": str(xml_out),
        "manifest_path": str(manifest_out) if manifest_out.is_file() else None,
    }


def load_tag_specs(args: argparse.Namespace, manifest_path: Path | None) -> list | None:
    if args.tags:
        return [t.strip() for t in args.tags.split(",") if t.strip()]
    if args.tags_file:
        raw = json.loads(Path(args.tags_file).read_text(encoding="utf-8-sig"))
        if isinstance(raw, list):
            return raw
        if isinstance(raw, dict) and isinstance(raw.get("tags"), list):
            specs = []
            for row in raw["tags"]:
                if isinstance(row, str):
                    specs.append(row)
                elif isinstance(row, dict):
                    tag = row.get("tag") or row.get("plc_tag")
                    if not tag:
                        continue
                    spec: dict = {"tag": tag}
                    if row.get("var_name") or row.get("hmi_name"):
                        spec["var_name"] = row.get("var_name") or row.get("hmi_name")
                    if isinstance(row.get("native_type"), int):
                        spec["native_type"] = row["native_type"]
                    elif isinstance(row.get("mcgs_kind"), int):
                        spec["native_type"] = row["mcgs_kind"]
                    if row.get("comment") is not None:
                        spec["comment"] = row["comment"]
                    if row.get("unit") is not None:
                        spec["unit"] = row["unit"]
                    specs.append(spec)
            return specs
        raise ValueError(f"Unsupported tags JSON format in {args.tags_file}")
    if args.tags_manifest and not args.import_all:
        explicit_manifest = Path(args.tags_manifest).resolve(strict=True)
        raw = read_json(explicit_manifest)
        tags = raw.get("tags", [])
        specs = []
        for row in tags:
            if isinstance(row, str):
                specs.append(row)
            elif isinstance(row, dict) and (row.get("plc_tag") or row.get("tag")):
                spec = {"tag": row.get("plc_tag") or row.get("tag")}
                if row.get("hmi_name") or row.get("var_name"):
                    spec["var_name"] = row.get("hmi_name") or row.get("var_name")
                if isinstance(row.get("mcgs_kind"), int):
                    spec["native_type"] = row["mcgs_kind"]
                specs.append(spec)
        return specs
    return None


def cmd_activate_engine(args: argparse.Namespace) -> int:
    res = activate_candidate_engine(
        connection_path=Path(args.connection),
        stage_dir=Path(args.stage_dir),
        out_connection_path=Path(args.out_connection),
        engine_dll=Path(args.engine_dll),
        profile_json=None if (args.locate_live or not args.profile_json) else Path(args.profile_json),
        locate_live=args.locate_live,
        skill_root=Path(args.skill_root),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_call(args: argparse.Namespace) -> int:
    options = None
    if args.options_file:
        options = read_json(Path(args.options_file))
    elif args.options_json:
        options = json.loads(args.options_json)
    bridge = OnlineStuBridge(Path(args.connection), Path(args.skill_root))
    res = bridge.call(args.op, Path(args.project), options=options, timeout=args.timeout, request_id=args.id)
    if args.out:
        write_json(Path(args.out), res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") is True else 1


def cmd_sync(args: argparse.Namespace) -> int:
    work_dir = Path(args.out_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "ok": False,
        "device": args.device,
        "project": str(Path(args.project).resolve()),
        "stages": {},
        "errors": [],
    }

    try:
        xml_path, manifest_path, export_meta = run_plc_export(args, work_dir)
        report["stages"]["plc_export"] = export_meta

        conn_path = Path(args.connection).resolve()
        if args.activate_candidate:
            if not args.engine_dll:
                raise ValueError("--activate-candidate requires --engine-dll")
            cand_conn = work_dir / "candidate_connection.json"
            act = activate_candidate_engine(
                connection_path=conn_path,
                stage_dir=work_dir / "candidate_engine_stage",
                out_connection_path=cand_conn,
                engine_dll=Path(args.engine_dll),
                profile_json=None if (args.locate_live or not args.profile_json) else Path(args.profile_json),
                locate_live=args.locate_live,
                skill_root=Path(args.skill_root),
            )
            report["stages"]["activate_candidate_engine"] = act
            conn_path = cand_conn

        bridge = OnlineStuBridge(conn_path, Path(args.skill_root))
        project = Path(args.project).resolve(strict=True)

        caps = bridge.call("capabilities", project, timeout=args.timeout)
        write_json(work_dir / "02_capabilities.json", caps)
        report["stages"]["capabilities"] = {
            "ok": caps.get("ok"),
            "new_features": {
                k: caps.get("features", {}).get(k, {}).get("state")
                for k in ("device-catalog", "data-create-batch", "device-freetag-import", "project-save")
            },
        }
        if caps.get("ok") is not True:
            raise RuntimeError(f"capabilities failed: {caps.get('error')}")
        for k, st in report["stages"]["capabilities"]["new_features"].items():
            if st != "located":
                raise RuntimeError(f"Required online capability '{k}' is not located (state={st})")

        before_dev = bridge.call("device-catalog", project, options={"device": args.device, "include_channels": True}, timeout=args.timeout)
        write_json(work_dir / "03_device_catalog_before.json", before_dev)
        if before_dev.get("ok") is not True:
            raise RuntimeError(f"Pre-import device-catalog failed: {before_dev.get('error')}")
        before_channels = before_dev["devices"][0].get("channels", [])
        before_bindings = {c["tag_name"]: c["var_name"] for c in before_channels if c.get("var_name")}
        report["stages"]["before_device_catalog"] = {
            "channel_count": len(before_channels),
            "bound_channel_count": len(before_bindings),
            "cold_loaded": before_dev["devices"][0].get("cold_loaded"),
        }

        tag_specs = load_tag_specs(args, manifest_path)
        import_opts: dict = {
            "device": args.device,
            "xml_path": str(xml_path),
            "var_prefix": args.var_prefix if args.var_prefix is not None else f"{args.device}_",
            "auto_create_variables": not args.no_auto_create_variables,
            "bind_variables": not args.no_bind_variables,
            "preserve_existing_bindings": not args.no_preserve_existing_bindings,
            "skip_existing_channels": args.skip_existing_channels,
            "save": not args.no_save,
            "compile": False,
            "allow_dirty": args.allow_dirty,
        }
        if tag_specs is not None:
            import_opts["tags"] = tag_specs
            import_opts["import_all"] = False
        else:
            import_opts["import_all"] = True

        imp = bridge.call("device-freetag-import", project, options=import_opts, timeout=args.timeout)
        write_json(work_dir / "04_device_freetag_import.json", imp)
        report["stages"]["device_freetag_import"] = imp
        if imp.get("ok") is not True:
            raise RuntimeError(f"device-freetag-import failed at phase={imp.get('operation_phase')}: {imp.get('error')}")

        if not args.no_compile:
            comp = bridge.call("compile", project, timeout=args.timeout)
            write_json(work_dir / "05_compile.json", comp)
            report["stages"]["compile"] = {
                "ok": comp.get("ok"),
                "native_compile_verified": comp.get("native_compile_verified"),
                "errors": comp.get("errors"),
                "warnings": comp.get("warnings"),
                "first_error_object": comp.get("first_error_object"),
                "first_error_message": comp.get("first_error_message"),
            }
            if comp.get("ok") is not True or comp.get("native_compile_verified") is not True or comp.get("errors") != 0:
                raise RuntimeError(f"F4 compile failed: errors={comp.get('errors')}, msg={comp.get('first_error_message') or comp.get('error')}")

        if not args.no_save:
            # F4 compile resolves newly added channels' (obj_id, bound_flag=-1) in memory without always marking m_bModified;
            # persist WndDevice after compile so the saved .MCS has zero cold-reopen drift.
            save_opts = {"save_device": True} if not args.no_compile else {"force": False}
            psave = bridge.call("project-save", project, options=save_opts, timeout=args.timeout)
            write_json(work_dir / "06_project_save.json", psave)
            report["stages"]["project_save"] = psave
            if psave.get("ok") is not True:
                raise RuntimeError(f"project-save failed: {psave.get('error')}")

        after_dev = bridge.call("device-catalog", project, options={"device": args.device, "include_channels": True}, timeout=args.timeout)
        write_json(work_dir / "07_device_catalog_after.json", after_dev)
        if after_dev.get("ok") is not True:
            raise RuntimeError(f"Post-import device-catalog failed: {after_dev.get('error')}")
        after_channels = after_dev["devices"][0].get("channels", [])
        after_by_tag = {c["tag_name"]: c for c in after_channels}

        all_vars: dict[str, dict] = {}
        offset = 0
        while True:
            page = bridge.call("data-catalog", project, options={"offset": offset, "limit": 2048}, timeout=args.timeout)
            if page.get("ok") is not True:
                raise RuntimeError(f"Post-import data-catalog failed: {page.get('error')}")
            for rec in page.get("records", []):
                all_vars[rec["name"].casefold()] = rec
            nxt = page.get("next_offset")
            if nxt is None:
                break
            offset = int(nxt)

        missing_tags = []
        unbound_tags = []
        missing_vars = []
        broken_old_bindings = []

        if tag_specs is not None:
            for item in tag_specs:
                tname = item if isinstance(item, str) else item["tag"]
                ch = after_by_tag.get(tname)
                if ch is None:
                    missing_tags.append(tname)
                elif not args.no_bind_variables:
                    vname = ch.get("var_name", "")
                    if not vname:
                        unbound_tags.append(tname)
                    elif vname.casefold() not in all_vars:
                        missing_vars.append({"tag": tname, "var_name": vname})

        if not args.no_preserve_existing_bindings:
            for old_tag, old_var in before_bindings.items():
                ch = after_by_tag.get(old_tag)
                if ch is None or ch.get("var_name") != old_var:
                    broken_old_bindings.append({
                        "tag": old_tag,
                        "expected_var": old_var,
                        "actual_var": ch.get("var_name") if ch else None,
                    })

        readback = {
            "channels_before": len(before_channels),
            "channels_after": len(after_channels),
            "bound_channels_after": sum(1 for c in after_channels if c.get("var_name")),
            "total_variables_after": len(all_vars),
            "missing_requested_tags": missing_tags,
            "unbound_requested_tags": unbound_tags,
            "missing_bound_variables": missing_vars,
            "broken_old_bindings": broken_old_bindings,
            "readback_ok": not (missing_tags or unbound_tags or missing_vars or broken_old_bindings),
        }
        report["stages"]["readback_verify"] = readback
        if not readback["readback_ok"]:
            raise RuntimeError(f"Post-import readback verification failed: {json.dumps(readback, ensure_ascii=False)}")

        report["ok"] = True
    except Exception as exc:
        report["errors"].append(str(exc))

    report_path = work_dir / "online_sync_report.json"
    write_json(report_path, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="McgsStu 在线原生自动导入端到端客户端")
    parser.add_argument("--skill-root", default=str(SKILL_ROOT), help="mcgs-engineering 技能根目录")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_act = sub.add_parser("activate-engine", help="在隔离桥接会话中热切换至自定义候选 McgsStuBusinessEngine.dll")
    p_act.add_argument("--connection", required=True, help="prepare-online 生成的连接 JSON")
    p_act.add_argument("--stage-dir", required=True, help="隔离的候选引擎 staging 目录（需与 runtime_root 互不包含）")
    p_act.add_argument("--out-connection", required=True, help="输出更新后的候选连接 JSON")
    p_act.add_argument("--engine-dll", required=True, help="候选 McgsStuBusinessEngine.dll 路径")
    p_act.add_argument("--profile-json", help="可选预生成的 located_profile.json")
    p_act.add_argument("--locate-live", action="store_true", help="对目标 McgsSetStu.exe 现场运行 locate.py")
    p_act.set_defaults(func=cmd_activate_engine)

    p_call = sub.add_parser("call", help="调用单条 Stu 原生在线命令")
    p_call.add_argument("--connection", required=True, help="连接 JSON")
    p_call.add_argument("--project", required=True, help="目标 .MCS 工程绝对路径")
    p_call.add_argument("--op", required=True, choices=sorted(SUPPORTED_OPS), help="原生命令名")
    p_call.add_argument("--options-json", help="内联 JSON 参数对象")
    p_call.add_argument("--options-file", help="参数 JSON 文件路径")
    p_call.add_argument("--timeout", type=float, default=120.0, help="命令超时（秒）")
    p_call.add_argument("--id", help="可选请求 ID")
    p_call.add_argument("--out", help="可选结果保存路径")
    p_call.set_defaults(func=cmd_call)

    p_sync = sub.add_parser("sync", help="端到端自动导出/导入/保存/F4编译/回读核验")
    p_sync.add_argument("--connection", required=True, help="连接 JSON")
    p_sync.add_argument("--project", required=True, help="目标 .MCS 工程绝对路径")
    p_sync.add_argument("--device", default="设备0", help="目标 FreeTag 设备名（默认 设备0）")
    p_sync.add_argument("--out-dir", required=True, help="运行证据输出目录")
    p_sync.add_argument("--xml", help="直接指定 FreeTag XML 路径（跳过 PLC 导出）")
    p_sync.add_argument("--ifa-addr", help="连接运行中的汇川 iFA OpenApi 导出 XML")
    p_sync.add_argument("--ifa-tool", default=os.environ.get("MCGS_IFA_TOOL", ""), help="iFA接口工具.exe 路径（仅 --ifa-addr）")
    p_sync.add_argument("--device-id", help="指定 PLC 设备 GUID（仅 --ifa-addr）")
    p_sync.add_argument("--no-inoapp", action="store_true", help="实时 --ifa-addr 模式禁用本地 .inoapp 补全")
    p_sync.add_argument("--plc-project", help="解析本地 iFA 工程目录或 .fasln 导出 XML（纯离线 .inoapp）")
    p_sync.add_argument("--inoapp", help="解析本地 .inoapp 导出 XML")
    p_sync.add_argument("--plcopen", help="解析本地 PLCopen XML 导出 XML")
    p_sync.add_argument("--plc-export-script", default=str(DEFAULT_PLC_EXPORT_SCRIPT), help="plc_export_tags.py 路径")
    p_sync.add_argument("--tags", help="逗号分隔的 PLC 标签名列表（增量导入）")
    p_sync.add_argument("--tags-file", help="标签列表 JSON（数组或 {tags:[...]}）")
    p_sync.add_argument("--tags-manifest", help="plc_tags_manifest.json 路径")
    p_sync.add_argument("--import-all", action="store_true", help="将 XML 全部叶子标签加入通道")
    p_sync.add_argument("--var-prefix", help="新建变量名前缀（默认 <device>_）")
    p_sync.add_argument("--skip-existing-channels", action="store_true", help="保留已有通道不被重建")
    p_sync.add_argument("--no-auto-create-variables", action="store_true", help="禁用自动创建缺失标量变量")
    p_sync.add_argument("--no-bind-variables", action="store_true", help="禁用自动变量绑定")
    p_sync.add_argument("--no-preserve-existing-bindings", action="store_true", help="不自动保留旧通道变量绑定")
    p_sync.add_argument("--no-save", action="store_true", help="导入后不自动落盘保存")
    p_sync.add_argument("--no-compile", action="store_true", help="跳过 F4 原厂编译校验")
    p_sync.add_argument("--allow-dirty", action="store_true", help="允许在脏工程状态下导入")
    p_sync.add_argument("--activate-candidate", action="store_true", help="热切换当前桥接会话至自定义候选 DLL")
    p_sync.add_argument("--engine-dll", help="自定义候选 McgsStuBusinessEngine.dll 路径")
    p_sync.add_argument("--profile-json", help="自定义候选 located_profile.json 路径")
    p_sync.add_argument("--locate-live", action="store_true", help="热切换时现场运行 locate.py")
    p_sync.add_argument("--timeout", type=float, default=180.0, help="单条原生命令超时（秒）")
    p_sync.set_defaults(func=cmd_sync)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
