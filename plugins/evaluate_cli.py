#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
评测入口：按官方 CLI 契约运行插件。

    python3 plugins/evaluate_cli.py \
        --plugin quality \
        --inputs  <INPUT_JSONL> \
        --outputs <PREDICTIONS_JSONL> \
        --references <REFERENCES_JSONL> \
        --out report.json \
        [--assets-root 素材根目录] [--disable evidence] [--timeout 30]

报告同时记录三份输入文件运行前后的 sha256：两份一致，就证明插件没有改动
原始审核结果与真值（L-STRUCT-03）。被禁用的插件记 0 次调用，且不出现在结果里。
"""
import argparse
import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import runner  # noqa: E402

REGISTRY = {
    "quality": {
        "manifest": os.path.join(HERE, "manifest.quality.json"),
        "entry": "quality_plugin:evaluate",
    },
    "evidence": {
        "manifest": os.path.join(HERE, "manifest.evidence.json"),
        "entry": "evidence_plugin:evaluate",
    },
}


def read_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise SystemExit(f"{path} 第 {i} 行不是合法 JSON：{e}")
    return rows


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser(description="按官方契约运行评估插件")
    ap.add_argument("--plugin", required=True,
                    help="插件 ID（逗号分隔可多个）；all = 全部")
    ap.add_argument("--inputs", required=True)
    ap.add_argument("--outputs", required=True)
    ap.add_argument("--references", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--assets-root", help="materials.relative_path 的根目录")
    ap.add_argument("--disable", default="", help="禁用的插件 ID，逗号分隔")
    ap.add_argument("--timeout", type=float, default=None, help="单次调用时限（秒）")
    args = ap.parse_args()

    wanted = list(REGISTRY) if args.plugin == "all" else [s.strip() for s in args.plugin.split(",") if s.strip()]
    disabled = {s.strip() for s in args.disable.split(",") if s.strip()}
    unknown = [p for p in wanted if p not in REGISTRY]
    if unknown:
        raise SystemExit(f"未知插件：{unknown}，可选：{list(REGISTRY)}")

    paths = {"inputs": args.inputs, "outputs": args.outputs, "references": args.references}
    before = {k: sha256_file(v) for k, v in paths.items()}

    inputs = read_jsonl(args.inputs)
    outputs = read_jsonl(args.outputs)
    references = read_jsonl(args.references)

    context = {"schema_version": "1.3.1", "purpose": "offline_evaluation"}
    if args.assets_root:
        context["assets_root"] = os.path.abspath(args.assets_root)

    reports, skipped = {}, {}
    t0 = time.monotonic()
    for pid in wanted:
        if pid in disabled:
            # 禁用即零调用：不加载、不执行，也不产出报告
            skipped[pid] = {"invocations": 0, "reason": "disabled_by_caller"}
            continue
        entry = REGISTRY[pid]["entry"]
        rep, meta = runner.run_plugin(entry, inputs, outputs, references, context,
                                      timeout=args.timeout)
        man = load_manifest(REGISTRY[pid]["manifest"])
        rep.setdefault("plugin_id", man["plugin_id"])
        rep.setdefault("plugin_version", man["plugin_version"])
        rep.setdefault("input_schema_version", man["input_schema_version"])
        reports[pid] = {"report": rep, "meta": meta}

    after = {k: sha256_file(v) for k, v in paths.items()}

    out = {
        "schema_version": "1.3.1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "duration_ms": round((time.monotonic() - t0) * 1000, 1),
        "inputs": {
            "files": {k: os.path.basename(v) for k, v in paths.items()},
            "sha256_before": before,
            "sha256_after": after,
            "readonly_ok": before == after,
            "counts": {"inputs": len(inputs), "outputs": len(outputs), "references": len(references)},
        },
        "plugins": reports,
        "disabled": skipped,
        "summary": {
            pid: {
                "metrics": reports[pid]["report"].get("metrics", {}),
                "errors": reports[pid]["report"].get("errors", []),
            }
            for pid in reports
        },
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"报告已写入 {args.out}")
    print(f"输入只读校验：{'通过' if out['inputs']['readonly_ok'] else '失败（输入被改动）'}")
    for pid, item in out["summary"].items():
        errs = [e.get("code") for e in item["errors"]]
        print(f"  {pid:<10} errors={errs or '无'}")
        for k, v in item["metrics"].items():
            if isinstance(v, (int, float)) or v is None:
                print(f"      {k} = {v}")
    if skipped:
        print(f"  已禁用（0 次调用）：{', '.join(skipped)}")
    return 0 if out["inputs"]["readonly_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
