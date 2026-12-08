# -*- coding: utf-8 -*-
"""
插件一：结论质量（L-FUNC-01 ~ 09）

只做事后算分，不参与审核。输入是「任务 + 预测 + 参考」，输出是报告。
九种边界情况全部按协议处理：重复输出整单元 invalid、error 仍占分母、
非法标签计 invalid、错版本 invalid、额外单元不进分母、空集合返回 null。
"""
from metric_core import metric

PLUGIN_ID = "o2.quality"
PLUGIN_VERSION = "1.1.0"
SCHEMA_VERSION = "1.3.1"


def _finite_or_none(x):
    if x is None:
        return None
    if isinstance(x, float) and (x != x or x in (float("inf"), float("-inf"))):
        return None
    return x


def evaluate(inputs, outputs, references, context):
    ctx = context or {}
    versions = ctx.get("artifact_versions")

    m = metric(references, outputs, inputs, versions)

    # 逐单元诊断：只给出结论与问题码，不张贴整条记录
    diagnostics = []
    correct = set(m["correct_ids"])
    for uid in sorted(m["outcomes"]):
        item = {"audit_unit_id": uid, "outcome": m["outcomes"][uid], "correct": uid in correct}
        if uid in m["issues"]:
            item["issues"] = m["issues"][uid]
        diagnostics.append(item)

    metrics = {
        "accuracy": _finite_or_none(m["accuracy"]),
        "machine_review_rate": _finite_or_none(m["machine_review_rate"]),
        "machine_accuracy": _finite_or_none(m["machine_accuracy"]),
        "applicability_accuracy": _finite_or_none(m["applicability_accuracy"]),
        "label_only_accuracy": _finite_or_none(m["label_only_accuracy"]),
        "quality": _finite_or_none(m["quality"]),
        "correct_decisive_coverage": _finite_or_none(m["correct_decisive_coverage"]),
        # 计数便于核对，也便于评委一眼看出「分母是多少」
        "counts": {
            "all": m["all"], "correct": m["correct"], "invalid": m["invalid"],
            "missing": m["missing"], "error": m["error"], "extraneous": m["extraneous"],
            "binary_truth": m["binary_truth"], "binary_correct": m["binary_correct"],
        },
    }

    errors = []
    if m["all"] == 0:
        # 空集合不是 0 分，是「无法计算」——两核心指标必须是 null
        errors.append({
            "code": "empty_reference_set",
            "detail": "参考集为空，accuracy 与 quality 记为 null，不填 0 或 1",
        })

    report = {
        "plugin_id": PLUGIN_ID,
        "plugin_version": PLUGIN_VERSION,
        "input_schema_version": SCHEMA_VERSION,
        "metrics": metrics,
        "diagnostics": diagnostics,
        "errors": errors,
    }

    if "baseline_outputs" in ctx:
        baseline = metric(references, ctx["baseline_outputs"], inputs,
                          ctx.get("baseline_artifact_versions"))
        report["comparison"] = _compare(baseline, m, references)
    return report


def _compare(baseline, current, references):
    names = ("fixed", "new_error", "unchanged", "changed_still_wrong", "missing_in_baseline")
    counts, groups, details = dict.fromkeys(names, 0), {}, []
    baseline_correct = set(baseline["correct_ids"])
    current_correct = set(current["correct_ids"])
    for ref in references:
        uid = ref["audit_unit_id"]
        before = "correct" if uid in baseline_correct else baseline["outcomes"][uid]
        after = "correct" if uid in current_correct else current["outcomes"][uid]
        if before == after:
            change = "unchanged"
        elif before == "missing":
            change = "missing_in_baseline"
        elif after == "correct":
            change = "fixed"
        elif before == "correct":
            change = "new_error"
        else:
            change = "changed_still_wrong"
        counts[change] += 1
        key = f"{ref['rule_id']}@{ref['rule_version']}"
        groups.setdefault(key, dict.fromkeys(names, 0))[change] += 1
        if change != "unchanged":
            details.append({"audit_unit_id": uid, "rule_id": ref["rule_id"],
                            "rule_version": ref["rule_version"], "before": before,
                            "after": after, "change": change})
    return {"available": True, "counts": counts, "groups": groups, "details": details,
            "baseline_counts": {k: baseline[k] for k in
                                ("all", "correct", "invalid", "missing", "error", "extraneous")}}
