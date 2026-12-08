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
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import loader  # noqa: E402
import runner  # noqa: E402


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


# ---------------- 版本比较（L-FUNC-16） ----------------
def _quality_metric():
    """复用结论质量插件的指标口径，保证「修复/新增错误」的判定与打分完全一致。

    o2.quality 被移除时返回 None：比较能力随之消失，但其他插件照常工作。
    """
    qdir = os.path.join(HERE, "o2.quality")
    if not os.path.isfile(os.path.join(qdir, "metric_core.py")):
        return None
    if qdir not in sys.path:
        sys.path.insert(0, qdir)
    try:
        import metric_core  # type: ignore
        return metric_core
    except Exception:
        return None


def _states(metric_core, inputs, outputs, references):
    m = metric_core.metric(references, outputs, inputs)
    correct = set(m["correct_ids"])
    return {uid: ("correct" if uid in correct else m["outcomes"][uid])
            for uid in m["outcomes"]}, m


def compare(baseline_rows, inputs, outputs, references):
    """按 audit_unit_id + 规则版本比两版输出；规则版本不混算。"""
    mc = _quality_metric()
    if mc is None:
        return {"available": False,
                "reason": "结论质量插件（o2.quality）不在，无法按同一口径判定对错"}

    base_state, base_m = _states(mc, inputs, baseline_rows, references)
    cur_state, _ = _states(mc, inputs, outputs, references)

    ref_by_id = {r["audit_unit_id"]: r for r in references}
    counts = {"fixed": 0, "new_error": 0, "unchanged": 0,
              "changed_still_wrong": 0, "missing_in_baseline": 0}
    groups, details = {}, []
    for uid, r in ref_by_id.items():
        key = "%s@%s" % (r["rule_id"], r["rule_version"])
        before = base_state.get(uid, "missing")
        after = cur_state.get(uid, "missing")
        if before == "missing" and after == "missing":
            change = "unchanged"
        elif before == "missing":
            # 基线没给出答案，不能算「修复」——单列为基线缺失
            change = "missing_in_baseline"
        elif before == "correct" and after == "correct":
            change = "unchanged"
        elif before != "correct" and after == "correct":
            change = "fixed"
        elif before == "correct" and after != "correct":
            change = "new_error"
        elif before == after:
            change = "unchanged"
        else:
            change = "changed_still_wrong"
        counts[change] += 1
        g = groups.setdefault(key, {"fixed": 0, "new_error": 0,
                                    "unchanged": 0, "changed_still_wrong": 0,
                                    "missing_in_baseline": 0})
        g[change] = g.get(change, 0) + 1
        if change != "unchanged":
            details.append({"audit_unit_id": uid, "rule_id": r["rule_id"],
                            "rule_version": r["rule_version"],
                            "before": before, "after": after, "change": change})

    return {
        "available": True,
        "baseline_counts": {k: base_m[k] for k in
                            ("all", "correct", "invalid", "missing", "error", "extraneous")},
        "counts": counts,
        "groups": groups,
        "details": details,
    }


# ---------------- 主流程 ----------------
def main():
    ap = argparse.ArgumentParser(description="按官方契约运行评估插件")
    ap.add_argument("--plugin", help="插件 ID（逗号分隔可多个）；all = 全部")
    ap.add_argument("--inputs")
    ap.add_argument("--outputs")
    ap.add_argument("--references")
    ap.add_argument("--out")
    ap.add_argument("--ocr-cache", default="", help="图片文字层目录（默认 policy/.ocr_cache）")
    ap.add_argument("--assets-root", help="materials.relative_path 的根目录")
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

    # 短名兼容：五命令入口 policy/app.py 传的是 quality / evidence
    alias = {"quality": "o2.quality", "evidence": "o2.evidence"}

    def norm(pid):
        return alias.get(pid, pid)

    wanted = list(found) if args.plugin == "all" else \
        [norm(s.strip()) for s in args.plugin.split(",") if s.strip()]
    disabled = {norm(s.strip()) for s in args.disable.split(",") if s.strip()}
    unknown = [p for p in wanted if p not in found]
    if unknown:
        raise SystemExit("未知插件：%s，可选：%s" % (unknown, list(found)))

    paths = {"inputs": args.inputs, "outputs": args.outputs, "references": args.references}
    before = {k: sha256_file(v) for k, v in paths.items()}

    inputs = read_jsonl(args.inputs)
    outputs = read_jsonl(args.outputs)
    references = read_jsonl(args.references)

    context = {"schema_version": "1.3.1", "purpose": "offline_evaluation"}
    if args.assets_root:
        context["assets_root"] = os.path.abspath(args.assets_root)
    # 图片文字层（可选）：给了就让证据插件按文字层核验内容，没给就只能 unverifiable
    ocr = getattr(args, "ocr_cache", "") or os.environ.get("O2_OCR_CACHE")
    if ocr:
        context["ocr_root"] = os.path.abspath(ocr)

    reports, skipped = {}, {}
    t0 = time.monotonic()
    for pid in wanted:
        if pid in disabled:
            # 禁用即零调用：不加载、不执行，也不产出报告
            skipped[pid] = {"invocations": 0, "reason": "disabled_by_caller"}
            continue
        item = found[pid]
        timeout = args.timeout if args.timeout is not None else item["timeout"]
        rep, meta = runner.run_plugin(item["entry"], inputs, outputs, references, context,
                                      timeout=timeout, plugin_dir=item["dir"])
        man = item["manifest"]
        rep.setdefault("plugin_id", man["plugin_id"])
        rep.setdefault("plugin_version", man["plugin_version"])
        rep.setdefault("input_schema_version", man["input_schema_version"])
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
        if not os.path.isfile(args.compare):
            raise SystemExit("--compare 指向的文件不存在：%s" % args.compare)
        baseline = read_jsonl(args.compare)
        out["comparison"] = compare(baseline, inputs, outputs, references)
        out["comparison"]["baseline_file"] = os.path.basename(args.compare)
        out["comparison"]["baseline_sha256"] = sha256_file(args.compare)

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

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
    sys.exit(main())
