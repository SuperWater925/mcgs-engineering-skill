#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PLC -> McgsStu HMI 一键离线自动导出导入 CLI 工具（技能原生集成版）。

严格复用技能内组件：
  1. run.ps1 baseline / compare / apply（受限 ACE 排他事务 + 12 表回读，不改源 .MCS）
  2. scripts/plc_export_tags.py（支持纯离线 --plc-project/.inoapp、实时 --ifa-addr 与 --xml）
  3. scripts/native_tool.py sync-tags-offline + audit（四重字节回环证明 + 原生归档审计）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SKILL_ROOT = Path(__file__).resolve().parents[1]
RUN_PS1 = SKILL_ROOT / "run.ps1"
PLC_EXPORT_PY = SKILL_ROOT / "scripts" / "plc_export_tags.py"
NATIVE_TOOL_PY = SKILL_ROOT / "scripts" / "native_tool.py"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_pwsh() -> str:
    env_pwsh = os.environ.get("MCGS_PWSH")
    if env_pwsh and Path(env_pwsh).is_file():
        return env_pwsh
    found = shutil.which("pwsh")
    if found:
        return found
    raise FileNotFoundError("pwsh (PowerShell 7) not found; run via run.ps1 or install PowerShell 7.")


def run_json(cmd: list[str], step: str) -> tuple[dict[str, Any], float]:
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    dt = round(time.perf_counter() - t0, 3)
    if proc.returncode != 0:
        raise RuntimeError(
            f"{step} failed (exit={proc.returncode}):\nSTDERR:\n{proc.stderr.strip()}\nSTDOUT:\n{proc.stdout.strip()}"
        )
    text = proc.stdout.strip()
    try:
        return json.loads(text), dt
    except json.JSONDecodeError as exc:
        fb, lb = text.find("{"), text.rfind("}")
        if fb >= 0 and lb > fb:
            return json.loads(text[fb : lb + 1]), dt
        raise RuntimeError(f"{step} returned non-JSON output: {text[:1200]}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PLC -> McgsStu HMI 一键离线自动同步（只读源工程，事务副本输出）")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--plc-project", help="汇川 iFA 工程目录或 .fasln（纯离线解析最新 .inoapp，免开 iFA）")
    src.add_argument("--inoapp", help="直接指定 .inoapp 文件（纯离线）")
    src.add_argument("--ifa-addr", help="运行中的 iFA OpenApi gRPC 地址（例如 http://localhost:9000）")
    src.add_argument("--xml", help="直接使用已有的标准 <Symbolconfiguration> XML 文件")

    parser.add_argument("--ifa-tool", default=os.environ.get("MCGS_IFA_TOOL", ""), help="iFA接口工具.exe 路径（仅 --ifa-addr 需要）")
    parser.add_argument("--device-id", help="指定 PLC 设备 GUID（仅 --ifa-addr）")
    parser.add_argument("--no-inoapp", action="store_true", help="实时 --ifa-addr 模式禁用本地 .inoapp 补全")
    parser.add_argument("--hmi", required=True, help="输入源 McgsStu .MCS 路径（严格只读）")
    parser.add_argument("--out", required=True, help="输出新 .MCS 副本路径（必须是全新路径）")
    parser.add_argument("--work-dir", help="可选中间工作目录（默认在系统临时目录创建并在成功后保留或指定输出）")
    parser.add_argument("--device-row", default="1", help="WndDevice 主键 iWndDevID（默认 1）")
    parser.add_argument("--gvl", action="append", default=[], help="按 GVL 名筛选（可重复）")
    parser.add_argument("--tag-prefix", action="append", default=[], help="按 PLC/HMI 前缀筛选（可重复）")
    parser.add_argument("--filter", action="append", default=[], help="按通配符筛选（可重复）")
    parser.add_argument("--regex", action="append", default=[], help="按正则筛选（可重复）")
    parser.add_argument("--tags-file", help="指定要导入的标签列表 JSON")
    parser.add_argument("--xml-mode", choices=["auto", "replace-tree", "incremental"], default="auto")
    parser.add_argument("--bind-mode", choices=["native-import", "prebound"], default="native-import")
    parser.add_argument("--rw-mode", choices=["native-rw", "from-xml"], default="native-rw")
    parser.add_argument("--reuse-existing-obj", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="仅预检并生成 manifest，不写入输出 .MCS")
    args = parser.parse_args(argv)

    t_total = time.perf_counter()
    hmi_src = Path(args.hmi).resolve(strict=True)
    hmi_out = Path(args.out).resolve()
    if hmi_out.exists():
        raise FileExistsError(f"输出 .MCS 已存在，拒绝覆盖: {hmi_out}")
    if hmi_out == hmi_src:
        raise ValueError("输出路径不可与输入源工程相同")

    pwsh = resolve_pwsh()
    py = sys.executable
    src_sha_before = sha256_file(hmi_src)

    temp_ctx = None
    if args.work_dir:
        work_dir = Path(args.work_dir).resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
    else:
        temp_ctx = tempfile.TemporaryDirectory(prefix="mcgs-sync-offline-")
        work_dir = Path(temp_ctx.name)

    try:
        report: dict[str, Any] = {
            "ok": False,
            "mode": "offline_plc_to_hmi_sync",
            "hmi_source": str(hmi_src),
            "hmi_source_sha256": src_sha_before,
            "hmi_output": str(hmi_out),
            "stages": {},
            "source_written": False,
            "native_compile_verified": False,
            "native_runtime_verified": False,
            "physically_tested": False,
        }

        # Stage 1: Baseline read-only snapshot & export
        base_dir = work_dir / "01_baseline"
        base_res, base_dt = run_json(
            [pwsh, "-NoProfile", "-File", str(RUN_PS1), "baseline", "-Project", str(hmi_src), "-Out", str(base_dir)],
            "baseline",
        )
        export_dir = Path(base_res["export_directory"])
        snapshot_mcs = Path(base_res["snapshot"])
        report["stages"]["baseline"] = {
            "elapsed_s": base_dt,
            "sha256": base_res["sha256"],
            "table_count": base_res["table_count"],
        }

        # Stage 2: PLC symbol export (or direct XML)
        if args.xml:
            xml_path = Path(args.xml).resolve(strict=True)
            report["stages"]["plc_export"] = {"mode": "direct_xml", "xml_path": str(xml_path), "elapsed_s": 0.0}
        else:
            plc_dir = work_dir / "02_plc_export"
            plc_dir.mkdir(parents=True, exist_ok=True)
            xml_path = plc_dir / "plc_symbols.xml"
            manifest_path = plc_dir / "plc_tags_manifest.json"
            plc_cmd = [py, "-B", "-X", "utf8", str(PLC_EXPORT_PY), "--xml-out", str(xml_path), "--manifest-out", str(manifest_path)]
            if args.plc_project:
                plc_cmd += ["--project", str(Path(args.plc_project).resolve(strict=True))]
            elif args.inoapp:
                plc_cmd += ["--inoapp", str(Path(args.inoapp).resolve(strict=True))]
            elif args.ifa_addr:
                plc_cmd += ["--addr", args.ifa_addr]
                if args.ifa_tool:
                    plc_cmd += ["--ifa-tool", args.ifa_tool]
                if args.device_id:
                    plc_cmd += ["--device-id", args.device_id]
                if args.no_inoapp:
                    plc_cmd += ["--no-inoapp"]
            t_plc = time.perf_counter()
            proc = subprocess.run(plc_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            dt_plc = round(time.perf_counter() - t_plc, 3)
            if proc.returncode != 0 or not xml_path.is_file():
                raise RuntimeError(f"plc-export-tags failed (rc={proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
            report["stages"]["plc_export"] = {
                "mode": "plc_export_tags",
                "xml_path": str(xml_path),
                "manifest_path": str(manifest_path),
                "elapsed_s": dt_plc,
            }

        # Stage 3: Pure-file bounded patch generation + 4-step proof
        patch_dir = work_dir / "03_patch"
        patch_cmd = [
            py, "-B", "-X", "utf8", str(NATIVE_TOOL_PY), "sync-tags-offline",
            "--export", str(export_dir),
            "--xml", str(xml_path),
            "--out", str(patch_dir),
            "--device-row", str(args.device_row),
            "--xml-mode", args.xml_mode,
            "--bind-mode", args.bind_mode,
            "--rw-mode", args.rw_mode,
        ]
        for g in args.gvl:
            patch_cmd += ["--gvl", g]
        for p in args.tag_prefix:
            patch_cmd += ["--tag-prefix", p]
        for f in args.filter:
            patch_cmd += ["--filter", f]
        for r in args.regex:
            patch_cmd += ["--regex", r]
        if args.tags_file:
            patch_cmd += ["--tags-file", str(Path(args.tags_file).resolve(strict=True))]
        if args.reuse_existing_obj:
            patch_cmd.append("--reuse-existing-obj")

        patch_res, patch_dt = run_json(patch_cmd, "sync-tags-offline")
        report["stages"]["patch"] = {"elapsed_s": patch_dt, **patch_res}

        if not patch_res.get("changed"):
            report["ok"] = True
            report["status"] = "no_changes"
            report["elapsed_s"] = round(time.perf_counter() - t_total, 3)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0

        # Stage 4: Bounded ACE transaction commit (or preflight)
        after_export_dir = work_dir / "04_after_export"
        apply_cmd = [
            pwsh, "-NoProfile", "-File", str(RUN_PS1), "apply",
            "-Project", str(snapshot_mcs),
            "-Manifest", str(patch_res["manifest"]),
            "-Out", str(hmi_out),
        ]
        if not args.dry_run:
            apply_cmd += ["-Commit", "-ExportAfter", str(after_export_dir)]
        apply_res, apply_dt = run_json(apply_cmd, "apply")
        report["stages"]["apply"] = {"elapsed_s": apply_dt, **apply_res}

        # Stage 5: Independent 12-table audit + compare + source SHA invariance check
        if not args.dry_run:
            audit_res, audit_dt = run_json(
                [py, "-B", "-X", "utf8", str(NATIVE_TOOL_PY), "audit", "--export", str(after_export_dir)],
                "audit",
            )
            cmp_res, cmp_dt = run_json(
                [
                    pwsh, "-NoProfile", "-File", str(RUN_PS1), "compare",
                    "-Left", str(export_dir / "fingerprints.json"),
                    "-Right", str(after_export_dir / "fingerprints.json"),
                ],
                "compare",
            )
            report["stages"]["audit"] = {
                "elapsed_s": audit_dt,
                "supported_archives_roundtrip": audit_res.get("supported_archives_roundtrip"),
                "freetag_devices_checked": audit_res.get("freetag_devices_checked"),
            }
            report["stages"]["compare"] = {"elapsed_s": cmp_dt, "count": cmp_res.get("count"), "changes": cmp_res.get("changes")}
            if audit_res.get("supported_archives_roundtrip") is not True:
                raise RuntimeError("Post-commit native_tool audit failed")
            if sha256_file(hmi_src) != src_sha_before:
                raise RuntimeError("Source HMI file SHA-256 changed unexpectedly")
            report["output_sha256"] = sha256_file(hmi_out)

        report["ok"] = True
        report["status"] = "preflight_only" if args.dry_run else "committed_and_verified"
        report["elapsed_s"] = round(time.perf_counter() - t_total, 3)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc), "source_written": False}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
