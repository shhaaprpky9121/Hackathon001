#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评测入口：按官方 CLI 契约运行插件。

    python3 plugins/evaluate_cli.py \
        --plugin all \
        --inputs  <INPUT_JSONL> \
        --outputs <PREDICTIONS_JSONL> \
        --references <REFERENCES_JSONL> \
        --out report.json \
        [--assets-root 素材根目录] [--disable evidence] [--timeout 30] \
        [--compare baseline_predictions.jsonl] [--list]

插件通过 plugins/*/manifest.json 自动发现：放进来就能跑，移走就消失，
不需要改这个文件（对应 L-STRUCT-01「无需修改主流程」）。

报告同时记录三份输入文件运行前后的 sha256：两份一致，就证明插件没有改动
原始审核结果与真值（L-STRUCT-03）。被禁用的插件记 0 次调用，且不出现在结果里。
"""
import argparse
import hashlib
import json
import math
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import loader  # noqa: E402
import runner  # noqa: E402


def strict_json(text):
    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError(f"重复 JSON 键：{key}")
            obj[key] = value
        return obj

    def invalid(value):
        raise ValueError(f"非有限 JSON 常量：{value}")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid)


def read_jsonl(path):
    rows = []
    with open(path, "rb") as stream:
        if os.fstat(stream.fileno()).st_size > 64 * 1024 * 1024:
            raise ValueError(f"{Path(path).name} 超过 64 MiB")
        line_number = 0
        read_bytes = 0
        while line := stream.readline(512 * 1024 + 3):
            line_number += 1
            read_bytes += len(line)
            if read_bytes > 64 * 1024 * 1024:
                raise ValueError(f"{Path(path).name} 超过 64 MiB")
            content = line.removesuffix(b"\n").removesuffix(b"\r")
            if len(content) > 512 * 1024:
                raise ValueError(f"{Path(path).name} 单行超过 512 KiB")
            if not content.strip():
                continue
            try:
                rows.append(strict_json(content.decode("utf-8")))
            except (ValueError, RecursionError) as error:
                raise ValueError(f"{Path(path).name} 第 {line_number} 行：{error}") from error
            if len(rows) > 100000:
                raise ValueError(f"{Path(path).name} 超过 100000 条记录")
    return rows


def artifact_versions(path):
    data = strict_json(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError("产物清单缺少 entries")
    versions = {}
    for entry in data["entries"]:
        names = ("rule_id", "rule_version", "artifact_version")
        if not isinstance(entry, dict) or any(
                not isinstance(entry.get(k), str) or not entry[k].strip() for k in names):
            raise ValueError("产物清单含非法规则或版本")
        key = f"{entry['rule_id']}@{entry['rule_version']}"
        if key in versions:
            raise ValueError(f"产物清单重复规则版本：{key}")
        versions[key] = entry["artifact_version"]
    return versions


def sha256_file(path):
    source = Path(path)
    if source.is_symlink() or not stat.S_ISREG(source.stat().st_mode):
        raise ValueError(f"{source.name} 必须是常规文件")
    h = hashlib.sha256()
    with source.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def compare(baseline_rows, inputs, outputs, references):
    """Convenience entry point for isolated comparison outside the CLI."""
    item = loader.registry()["plugins"].get("o2.quality")
    if item is None:
        return {"available": False, "reason": "找不到结论质量插件"}
    context = {"schema_version": "1.3.1", "purpose": "offline_evaluation",
               "baseline_outputs": baseline_rows}
    report, meta = runner.run_plugin(item["entry"], inputs, outputs, references, context,
                                    timeout=item["timeout"], plugin_dir=item["dir"], manifest=item["manifest"])
    return report.get("comparison") or {
        "available": False, "reason": meta.get("error_code") or "比较报告不可用"}


def check_report_path(report_path, inputs):
    output = Path(report_path).resolve()
    for path in inputs:
        source = Path(path).resolve()
        if output == source or (output.exists() and source.exists() and output.samefile(source)):
            raise ValueError("评估报告不能覆盖评估输入")


def write_report(path, report):
    output = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                     suffix=".tmp", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(report, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.close()
            tmp.replace(output)
        finally:
            tmp.unlink(missing_ok=True)


# ---------------- 主流程 ----------------
def main():
    ap = argparse.ArgumentParser(description="按官方契约运行评估插件")
    ap.add_argument("--plugin", help="插件 ID（逗号分隔可多个）；all = 全部")
    ap.add_argument("--inputs")
    ap.add_argument("--outputs")
    ap.add_argument("--references")
    ap.add_argument("--out")
    ap.add_argument("--assets-root", help="materials.relative_path 的根目录")
    ap.add_argument("--artifact-manifest", help="当前预测运行所用的 artifact_manifest.json")
    ap.add_argument("--baseline-artifact-manifest", help="基线预测运行所用的 artifact_manifest.json")
    ap.add_argument("--policy-bundle", default=os.getenv("O2_EVIDENCE_POLICY_BUNDLE"),
                    help="构建时使用的 engine/policy.json，供证据插件逐项核验")
    ap.add_argument("--ocr", choices=("auto", "off", "vision", "tesseract"),
                    default=os.getenv("O2_EVIDENCE_OCR", "auto"))
    ap.add_argument("--ocr-lang", default=os.getenv("O2_EVIDENCE_OCR_LANG", "eng"))
    ap.add_argument("--disable", default="", help="禁用的插件 ID，逗号分隔")
    ap.add_argument("--timeout", type=float, default=None, help="覆盖单次调用时限（秒）")
    ap.add_argument("--compare", help="与基线输出逐单元比较（L-FUNC-16）")
    ap.add_argument("--list", action="store_true", help="只列出已发现的插件")
    args = ap.parse_args()

    reg = loader.registry()
    found = reg["plugins"]

    if args.list:
        for pid, item in found.items():
            m = item["manifest"]
            print("%-14s v%-8s %s" % (pid, m["plugin_version"], m.get("summary", "")))
        for b in reg["broken"]:
            print("损坏的 manifest：%s（%s）" % (b["path"], b["error"]), file=sys.stderr)
        return 0

    for k in ("plugin", "inputs", "outputs", "references", "out"):
        if not getattr(args, k):
            ap.error("缺少 --%s" % k)

    if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
        ap.error("--timeout 必须为有限正数")
    if args.baseline_artifact_manifest and not args.compare:
        ap.error("--baseline-artifact-manifest 需要 --compare")
    # 短名兼容：五命令入口 policy/app.py 传的是 quality / evidence
    alias = {"quality": "o2.quality", "evidence": "o2.evidence"}

    def norm(pid):
        return alias.get(pid, pid)

    wanted = list(found) if args.plugin == "all" else \
        [norm(s.strip()) for s in args.plugin.split(",") if s.strip()]
    wanted = list(dict.fromkeys(wanted))
    disabled = {norm(s.strip()) for s in args.disable.split(",") if s.strip()}
    unknown = [p for p in wanted if p not in found]
    if unknown:
        raise SystemExit("未知插件：%s，可选：%s" % (unknown, list(found)))

    uses_evidence = "o2.evidence" in wanted and "o2.evidence" not in disabled
    default_bundle = Path(HERE).parent / "artifacts" / "engine" / "policy.json"
    bundle = (args.policy_bundle or (str(default_bundle) if default_bundle.is_file() else None)) if uses_evidence else None
    paths = {"inputs": args.inputs, "outputs": args.outputs, "references": args.references}
    optional = {"baseline": args.compare, "artifact_manifest": args.artifact_manifest,
                "baseline_artifact_manifest": args.baseline_artifact_manifest,
                "policy_bundle": bundle}
    paths.update({key: value for key, value in optional.items() if value})
    check_report_path(args.out, paths.values())
    before = {k: sha256_file(v) for k, v in paths.items()}
    inputs, outputs, references = (read_jsonl(paths[k]) for k in ("inputs", "outputs", "references"))

    assets_root = Path(args.assets_root).resolve() if args.assets_root else Path(args.inputs).resolve().parent
    context = {"schema_version": "1.3.1", "purpose": "offline_evaluation",
               "assets_root": str(assets_root), "ocr": args.ocr, "ocr_lang": args.ocr_lang}
    run_comparison = args.compare and "o2.quality" in wanted and "o2.quality" not in disabled
    evidence_context = dict(context)
    if bundle:
        try:
            policies = strict_json(Path(bundle).read_text(encoding="utf-8"))
            if not isinstance(policies, dict):
                raise ValueError("policy bundle must be an object")
        except (ValueError, UnicodeError):
            evidence_context["policy_bundle_error"] = True
        else:
            evidence_context["rule_policies"] = {
                key: policies[key] for row in inputs if isinstance(row, dict)
                and isinstance(policies.get(key := f"{row.get('rule_id')}@{row.get('rule_version')}"), dict)
            }
    quality_context = dict(context)
    if args.artifact_manifest:
        quality_context["artifact_versions"] = artifact_versions(args.artifact_manifest)
    if run_comparison:
        quality_context["baseline_outputs"] = read_jsonl(args.compare)
        if args.baseline_artifact_manifest:
            quality_context["baseline_artifact_versions"] = artifact_versions(args.baseline_artifact_manifest)

    reports, skipped = {}, {}
    t0 = time.monotonic()
    for pid in wanted:
        if pid in disabled:
            # 禁用即零调用：不加载、不执行，也不产出报告
            skipped[pid] = {"invocations": 0, "reason": "disabled_by_caller"}
            continue
        item = found[pid]
        timeout = args.timeout if args.timeout is not None else item["timeout"]
        manifest = item["manifest"]
        plugin_context = {"o2.quality": quality_context, "o2.evidence": evidence_context}.get(pid, context)
        plugin_refs = references if "references" in manifest.get("reads", ["references"]) else []
        rep, meta = runner.run_plugin(item["entry"], inputs, outputs, plugin_refs, plugin_context,
                                      timeout=timeout, plugin_dir=item["dir"], manifest=manifest)
        reports[pid] = {"report": rep, "meta": meta}

    after = {k: sha256_file(v) for k, v in paths.items()}

    out = {
        "schema_version": "1.3.1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "duration_ms": round((time.monotonic() - t0) * 1000, 1),
        "registry": {
            "discovered": {pid: {"plugin_id": pid,
                                 "plugin_version": it["manifest"]["plugin_version"],
                                 "input_schema_version": it["manifest"]["input_schema_version"],
                                 "dir": os.path.relpath(it["dir"], HERE)}
                           for pid, it in found.items()},
            "broken": reg["broken"],
        },
        "inputs": {
            "files": {k: os.path.basename(v) for k, v in paths.items()},
            "sha256_before": before,
            "sha256_after": after,
            "readonly_ok": before == after,
            "counts": {"inputs": len(inputs), "outputs": len(outputs),
                       "references": len(references)},
        },
        "plugins": reports,
        "disabled": skipped,
        "summary": {
            pid: {"metrics": reports[pid]["report"].get("metrics", {}),
                  "errors": reports[pid]["report"].get("errors", [])}
            for pid in reports
        },
    }

    if args.compare:
        quality = reports.get("o2.quality")
        if quality:
            comparison = quality["report"].pop("comparison", None) or {
                "available": False, "reason": quality["meta"].get("error_code") or "比较报告不可用"}
        else:
            comparison = {"available": False, "reason": "结论质量插件缺席、未选择或已禁用"}
        comparison.update(baseline_file=os.path.basename(args.compare),
                          baseline_sha256=before["baseline"])
        out["comparison"] = comparison

    write_report(args.out, out)

    print(f"报告已写入 {args.out}")
    print(f"输入只读校验：{'通过' if out['inputs']['readonly_ok'] else '失败（输入被改动）'}")
    print(f"发现插件 {len(found)} 个：{', '.join(found) or '无'}")
    for pid, item in out["summary"].items():
        errs = [e.get("code") for e in item["errors"]]
        print(f"  {pid:<12} errors={errs or '无'}")
        for k, v in item["metrics"].items():
            if isinstance(v, (int, float)) or v is None:
                print(f"      {k} = {v}")
    if skipped:
        print(f"  已禁用（0 次调用）：{', '.join(skipped)}")
    cmp = out.get("comparison")
    if cmp:
        if cmp.get("available"):
            c = cmp["counts"]
            print(f"  版本比较：修复 {c['fixed']} · 新增错误 {c['new_error']} · "
                  f"未变化 {c['unchanged']} · 仍错但改变 {c['changed_still_wrong']}")
        else:
            print(f"  版本比较不可用：{cmp.get('reason')}")
    return 0 if out["inputs"]["readonly_ok"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RecursionError) as error:
        sys.exit(f"评估输入或报告无效：{error}")
