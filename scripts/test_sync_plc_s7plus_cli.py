"""Synthetic regression coverage for the Siemens offline command and legacy dispatch."""
from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import sync_plc_to_hmi_offline as cli


def value(command: list[str], option: str) -> str:
    return command[command.index(option) + 1]


class OfflineCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.hmi = self.directory / "来源.MCS"
        self.hmi.write_bytes(b"source fixture")
        self.output = self.directory / "新副本.MCS"
        self.tia = self.directory / "加热炉.ap21"
        self.tia.write_bytes(b"TIA source fixture")
        self.receipt = self.directory / "AGLINK receipt.json"
        self.receipt.write_text("{}", encoding="utf-8")
        self.cache = self.directory / "symbols.aglink"
        self.cache.write_bytes(b"AGLINK")
        self.manifest = self.directory / "PLC 标签.json"
        self.manifest.write_text('{"schema":"mcgs-plc-tags/v1"}', encoding="utf-8")
        self.recovery = self.directory / "work"
        self.xml = self.directory / "raw.xml"
        self.xml.write_text("<Symbolconfiguration/>", encoding="utf-8")
        self.selected = self.directory / "selected.json"
        self.selected.write_text('["PLC.Tags.表.开关"]', encoding="utf-8")
        self.commands: list[tuple[str, list[str]]] = []
        self.changes = []
        self.options: dict[str, object] = {}
        self.source_sha = cli.sha256_file(self.hmi)
        self.pwsh_mock = patch.object(cli, "resolve_pwsh", return_value="pwsh")
        self.command_mock = patch.object(cli, "run_json", side_effect=self.stage)
        self.pwsh_mock.start()
        self.command_mock.start()
        self.addCleanup(self.pwsh_mock.stop)
        self.addCleanup(self.command_mock.stop)

    def common(self):
        return ["--hmi", str(self.hmi), "--work-dir", str(self.recovery)]

    def siemens(self, *extra: str, source=None):
        if source is None:
            source = ["--tia-project", str(self.tia)]
        return [*self.common(), "--driver", "siemens-s7plus", *source, *extra]

    def stage(self, command, step):
        self.commands.append((step, command))
        if step == "baseline":
            return {
                "export_directory": str(self.recovery / "01_baseline" / "export"),
                "snapshot": str(self.recovery / "01_baseline" / "snapshot.MCS"),
                "sha256": self.options.get("baseline_sha", self.source_sha), "table_count": 12,
            }, 0.01
        if step == "sync-tags-offline":
            if self.options.get("patch_error"):
                raise self.options["patch_error"]
            patch_dir = Path(value(command, "--out"))
            patch_dir.mkdir()
            with_siemens = "--driver" in command
            device_row = value(command, "--device-row")
            manifest = patch_dir / "manifest.json"
            operations = []
            if not self.options.get("no_changes"):
                for table, key, field in (
                    ("WndDevice", device_row, "lbObjects"), ("System", "ObjData", "lbContext"),
                ):
                    label = f"{table}-{key}.bin"
                    blob = patch_dir / label
                    blob.write_bytes(f"{table} after".encode())
                    before = "binary:0:" + "0" * 64
                    after_sha = cli.sha256_file(blob)
                    operations.append({
                        "action": "update", "table": table, "key": key,
                        "before": {field: before},
                        "values": {field: {"blob": label, "sha256": after_sha}},
                    })
                    self.changes.append({
                        "action": "field_changed", "table": table, "key": key, "field": field,
                        "before": before, "after": f"binary:{blob.stat().st_size}:{after_sha}",
                    })
            if self.options.get("foreign_patch"):
                operations[0]["table"] = "WndUser"
            cli.write_receipt(manifest, {
                "input_sha256": self.options.get("manifest_sha", self.source_sha),
                "operations": operations,
            })
            report = {"changed": bool(operations), "manifest": str(manifest)}
            if with_siemens:
                report.update(
                    driver_family="siemens-s7plus", device_row=self.options.get("patch_row", int(device_row)),
                    operation_count=len(operations),
                )
            return report, 0.01
        if step == "apply":
            self.assertEqual(
                value(command, "-Project"), str(self.recovery / "01_baseline" / "snapshot.MCS")
            )
            commit = "-Commit" in command
            receipt = {"preflight_passed": True, "committed": commit}
            if commit:
                self.output.write_bytes(b"fake committed output")
                receipt.update(
                    input_sha256=self.source_sha, output_sha256=cli.sha256_file(self.output),
                    all_unlisted_fields_unchanged=True, all_original_rows_preserved=True,
                    all_written_values_reread_equal=True,
                )
            if self.options.get("apply_unconfirmed"):
                receipt["preflight_passed"] = False
            return receipt, 0.01
        if step == "audit":
            checked = [{"row_key": "1", "channel_count": 49, "roundtrip_equal": True}]
            mode = self.options.get("audit_mode")
            if mode == "wrong-row":
                checked[0]["row_key"] = "90"
            if mode == "duplicate":
                checked.append(checked[0].copy())
            if mode == "roundtrip-failed":
                checked[0]["roundtrip_equal"] = False
            return {
                "supported_archives_roundtrip": True, "freetag_devices_checked": [],
                "s7plus_devices_checked": checked,
                "input_sha256": cli.sha256_file(self.output),
            }, 0.01
        if step == "compare":
            if self.options.get("wrong_delta"):
                self.changes[0]["after"] = "binary:10:" + "0" * 64
            if self.options.get("source_drift"):
                self.hmi.write_bytes(b"changed on disk")
            return {
                "count": len(self.changes), "changes": self.changes,
                "left_sha256": self.source_sha, "right_sha256": cli.sha256_file(self.output),
            }, 0.01
        self.fail(f"Unexpected stage: {step}")

    def invoke(self, arguments):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(cli.main(arguments), 0)
        return json.loads(output.getvalue())

    def invalid(self, arguments, text):
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
            cli.main(arguments)
        self.assertEqual(error.exception.code, 2)
        self.assertIn(text, stderr.getvalue())
        self.assertEqual(self.commands, [])

    def test_default_legacy_direct_xml_command_preserves_modes_and_receipt(self):
        report = self.invoke([*self.common(), "--xml", str(self.xml), "--out", str(self.output), "--dry-run"])
        patch_cmd = self.commands[1][1]
        self.assertNotIn("--driver", patch_cmd)
        self.assertEqual(value(patch_cmd, "--xml"), str(self.xml))
        self.assertEqual(value(patch_cmd, "--xml-mode"), "auto")
        self.assertEqual(value(patch_cmd, "--bind-mode"), "native-import")
        self.assertEqual(value(patch_cmd, "--rw-mode"), "native-rw")
        self.assertNotIn("driver_family", report)
        self.assertEqual(report["stages"]["plc_export"]["mode"], "direct_xml")

    def test_legacy_live_source_forwards_ifa_options_and_filters(self):
        def export(command, **kwargs):
            self.assertEqual(value(command, "--addr"), "http://localhost:9010")
            self.assertEqual(value(command, "--device-id"), "guid")
            self.assertEqual(value(command, "--ifa-tool"), "I/O helper.exe")
            self.assertIn("--no-inoapp", command)
            Path(value(command, "--xml-out")).write_text("<Symbolconfiguration/>")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(cli.subprocess, "run", side_effect=export) as exporter:
            self.invoke([
                *self.common(), "--ifa-addr", "http://localhost:9010", "--device-id", "guid",
                "--ifa-tool", "I/O helper.exe", "--no-inoapp", "--gvl", "Tags", "--tag-prefix", "W",
                "--out", str(self.output), "--dry-run",
            ])
        self.assertEqual(exporter.call_count, 1)
        patch_cmd = self.commands[1][1]
        self.assertEqual(value(patch_cmd, "--gvl"), "Tags")
        self.assertEqual(value(patch_cmd, "--tag-prefix"), "W")

    def test_siemens_commit_routes_bounded_stages_and_keeps_receipts(self):
        report = self.invoke(self.siemens(
            "--import-all", "--include-udts", "--tia-plc", "PLC_1", "--native-timeout", "30",
            "--aglink-cache", str(self.cache), "--out", str(self.output)
        ))
        self.assertEqual([stage for stage, _ in self.commands], [
            "baseline", "sync-tags-offline", "apply", "audit", "compare",
        ])
        patch_cmd = self.commands[1][1]
        self.assertEqual(value(patch_cmd, "--tia-project"), str(self.tia))
        self.assertEqual(value(patch_cmd, "--aglink-cache"), str(self.cache))
        self.assertEqual(value(patch_cmd, "--tia-plc"), "PLC_1")
        self.assertEqual(value(patch_cmd, "--native-timeout"), "30")
        self.assertIn("--import-all", patch_cmd)
        self.assertIn("--include-udts", patch_cmd)
        self.assertNotIn("--xml", patch_cmd)
        self.assertNotIn("--bind-mode", patch_cmd)
        self.assertIn("-Commit", self.commands[2][1])
        self.assertEqual(report["status"], "committed_and_verified")
        self.assertEqual(report["stages"]["compare"]["count"], 2)
        self.assertEqual(report["stages"]["audit"]["s7plus_devices_checked"][0]["channel_count"], 49)
        for filename in ("05_audit.json", "06_compare.json", "report.json"):
            self.assertTrue((self.recovery / filename).is_file())
        self.assertEqual(cli.sha256_file(self.hmi), self.source_sha)
        self.assertFalse(report["native_compile_verified"])

    def test_detached_manifest_and_cache_receipt_are_staged_without_live_export(self):
        copied = {"schema": "mcgs-plc-tags/v1", "driver_family": "siemens-s7plus"}
        load = Mock(return_value=copied)
        write = Mock(side_effect=cli.write_receipt)
        with patch.dict(sys.modules, {"plc_export_tia_tags": SimpleNamespace(load_manifest=load, write_manifest=write)}):
            report = self.invoke(self.siemens(
                "--dry-run", "--cache-receipt", str(self.receipt), "--tia-plc", "PLC_1",
                "--tags-file", str(self.selected), source=["--tia-tags-manifest", str(self.manifest)],
            ))
        load.assert_called_once_with(self.manifest, tia_plc="PLC_1")
        write.assert_called_once_with(self.recovery / "02_tia_tags_manifest.json", copied)
        patch_cmd = self.commands[1][1]
        self.assertEqual(value(patch_cmd, "--cache-receipt"), str(self.receipt))
        self.assertEqual(value(patch_cmd, "--tags-file"), str(self.selected))
        self.assertEqual(value(patch_cmd, "--tags-manifest"), str(self.recovery / "02_tia_tags_manifest.json"))
        self.assertNotIn("--tia-project", patch_cmd)
        self.assertNotIn("--include-udts", patch_cmd)
        self.assertEqual(report["stages"]["plc_export"]["mode"], "detached_tia_manifest")

    def test_native_direction_policy_is_forwarded_only_for_siemens(self):
        self.invoke(self.siemens("--dry-run", "--s7plus-direction-policy", "native"))
        self.assertEqual(value(self.commands[1][1], "--s7plus-direction-policy"), "native")

    def test_free_tag_rejects_s7plus_direction_policy(self):
        self.invalid([*self.common(), "--xml", str(self.xml), "--out", str(self.output),
                      "--s7plus-direction-policy", "native"], "require --driver")

    def test_siemens_dry_run_does_not_require_or_generate_output(self):
        report = self.invoke(self.siemens("--dry-run"))
        self.assertEqual([stage for stage, _ in self.commands], ["baseline", "sync-tags-offline", "apply"])
        self.assertNotIn("-Commit", self.commands[-1][1])
        self.assertNotIn("-ExportAfter", self.commands[-1][1])
        self.assertIsNone(report["hmi_output"])
        self.assertEqual(report["status"], "preflight_only")
        self.assertFalse(Path(value(self.commands[-1][1], "-Out")).exists())

    def test_no_changes_does_not_apply_or_create_output(self):
        self.options["no_changes"] = True
        report = self.invoke(self.siemens("--out", str(self.output)))
        self.assertEqual(report["status"], "no_changes")
        self.assertFalse(self.output.exists())
        self.assertEqual([stage for stage, _ in self.commands], ["baseline", "sync-tags-offline"])

    def test_existing_output_rejected_before_any_stage(self):
        self.output.write_bytes(b"prior project")
        with self.assertRaises(FileExistsError):
            cli.main(self.siemens("--out", str(self.output)))
        self.assertEqual(self.output.read_bytes(), b"prior project")
        self.assertEqual(self.commands, [])

    def test_stale_evidence_directory_does_not_commit(self):
        self.recovery.mkdir()
        (self.recovery / "report.json").write_text("{}")
        with self.assertRaisesRegex(FileExistsError, "stage data"):
            cli.main(self.siemens("--out", str(self.output)))
        self.assertFalse(self.output.exists())
        self.assertEqual(self.commands, [])

    def test_siemens_commit_requires_output(self):
        self.invalid(self.siemens(), "--out is required")

    def test_sources_are_mutually_exclusive(self):
        self.invalid(self.siemens("--dry-run", "--tia-tags-manifest", str(self.manifest)), "not allowed")

    def test_cache_options_are_mutually_exclusive(self):
        self.invalid(self.siemens(
            "--dry-run", "--aglink-cache", str(self.cache), "--cache-receipt", str(self.receipt)
        ), "not allowed")

    def test_import_all_and_explicit_selection_are_mutually_exclusive(self):
        self.invalid(self.siemens("--dry-run", "--import-all", "--tags-file", str(self.selected)), "cannot be combined")

    def test_foreign_source_is_rejected_by_driver(self):
        self.invalid(self.siemens("--dry-run", source=["--xml", str(self.xml)]), "requires --tia-project")
        self.invalid([*self.common(), "--tia-project", str(self.tia), "--out", str(self.output)], "require --driver")

    def test_legacy_flags_cannot_change_siemens_semantics(self):
        self.invalid(self.siemens("--dry-run", "--bind-mode=native-import"), "invalid with --driver")

    def test_invalid_device_row_rejected_before_baseline(self):
        self.invalid(self.siemens("--dry-run", "--device-row", "abc"), "positive WndDevice")

    def test_wrong_tia_source_extension_rejected(self):
        self.invalid(self.siemens("--dry-run", source=["--tia-project", str(self.xml)]), "isolated .ap20")

    def test_mismatched_baseline_hash_stops_after_baseline(self):
        self.options["baseline_sha"] = "0" * 64
        with self.assertRaisesRegex(RuntimeError, "hash changed during baseline"):
            cli.main(self.siemens("--out", str(self.output)))
        self.assertEqual([stage for stage, _ in self.commands], ["baseline"])

    def test_mismatched_patch_hash_is_rejected_before_ace(self):
        self.options["manifest_sha"] = "0" * 64
        with self.assertRaisesRegex(RuntimeError, "different HMI snapshot"):
            cli.main(self.siemens("--out", str(self.output)))
        self.assertEqual([stage for stage, _ in self.commands], ["baseline", "sync-tags-offline"])
        self.assertFalse(self.output.exists())

    def test_foreign_patch_fields_rejected_before_ace(self):
        self.options["foreign_patch"] = True
        with self.assertRaisesRegex(RuntimeError, "Unexpected or duplicate"):
            cli.main(self.siemens("--out", str(self.output)))
        self.assertFalse(self.output.exists())

    def test_patch_receipt_with_wrong_row_rejected(self):
        self.options["patch_row"] = 9
        with self.assertRaisesRegex(RuntimeError, "source, target or manifest"):
            cli.main(self.siemens("--out", str(self.output)))
        self.assertFalse(self.output.exists())

    def test_patch_timeout_is_not_replayed(self):
        self.options["patch_error"] = subprocess.TimeoutExpired("native helper", 30)
        with self.assertRaises(subprocess.TimeoutExpired):
            cli.main(self.siemens("--out", str(self.output)))
        self.assertEqual([stage for stage, _ in self.commands], ["baseline", "sync-tags-offline"])
        self.assertFalse(self.output.exists())

    def test_unconfirmed_preflight_fails(self):
        self.options["apply_unconfirmed"] = True
        with self.assertRaisesRegex(RuntimeError, "ACE apply did not confirm"):
            cli.main(self.siemens("--dry-run"))

    def test_target_audit_requires_exact_row_roundtrip(self):
        self.options["audit_mode"] = "wrong-row"
        with self.assertRaisesRegex(RuntimeError, "did not independently round-trip"):
            cli.main(self.siemens("--out", str(self.output)))

    def test_target_audit_rejects_ambiguous_row(self):
        self.options["audit_mode"] = "duplicate"
        with self.assertRaisesRegex(RuntimeError, "did not independently round-trip"):
            cli.main(self.siemens("--out", str(self.output)))

    def test_target_audit_rejects_failed_roundtrip(self):
        self.options["audit_mode"] = "roundtrip-failed"
        with self.assertRaisesRegex(RuntimeError, "did not independently round-trip"):
            cli.main(self.siemens("--out", str(self.output)))

    def test_independent_compare_checks_actual_blob_fingerprints(self):
        self.options["wrong_delta"] = True
        with self.assertRaisesRegex(RuntimeError, "comparison does not match"):
            cli.main(self.siemens("--out", str(self.output)))

    def test_source_hash_rechecked_after_commit(self):
        self.options["source_drift"] = True
        with self.assertRaisesRegex(RuntimeError, "Source HMI file SHA-256 changed"):
            cli.main(self.siemens("--out", str(self.output)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
