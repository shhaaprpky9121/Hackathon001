# -*- coding: utf-8 -*-
"""
插件一：结论质量（L-FUNC-01 ~ 09）

只做事后算分，不参与审核。输入是「任务 + 预测 + 参考」，输出是报告。
九种边界情况全部按协议处理：重复输出整单元 invalid、error 仍占分母、
非法标签计 invalid、错版本 invalid、额外单元不进分母、空集合返回 null。
"""
from collections import defaultdict

from metric_core import metric

PLUGIN_ID = "o2.quality"
PLUGIN_VERSION = "1.2.0"
SCHEMA_VERSION = "1.3.1"


def score_metrics(score):
    keys = ("accuracy", "machine_review_rate", "machine_accuracy",
            "applicability_accuracy", "label_only_accuracy", "quality",
            "correct_decisive_coverage")
    counts = ("all", "correct", "invalid", "missing", "error", "extraneous",
              "binary_truth", "binary_correct", "unidentified_invalid_records")
    return {**{key: score[key] for key in keys},
            "counts": {key: score[key] for key in counts}}


def evaluate(inputs, outputs, references, context):
    ctx = context or {}
    versions = ctx.get("artifact_versions")
    m = metric(references, outputs, inputs, versions)
    tasks = {task["audit_unit_id"]: task for task in inputs}
    predictions = defaultdict(list)
    for row in outputs:
        if isinstance(row, dict) and isinstance(row.get("audit_unit_id"), str):
            predictions[row["audit_unit_id"]].append(row)

    by_rule = defaultdict(list)
    correct = set(m["correct_ids"])
    diagnostics = []
    for ref in references:
        uid = ref["audit_unit_id"]
        rule = (ref["rule_id"], ref["rule_version"])
        by_rule[rule].append(ref)
        rows = predictions[uid]
        row = rows[0] if len(rows) == 1 else {}
        outcome = m["outcomes"][uid]
        issues = list(m["issues"].get(uid, []))
        if outcome in ("pass", "reject", "ambiguous"):
            if row.get("label") != ref["label"]:
                issues.append("label_mismatch")
            if row.get("applicability") != ref["applicability"]:
                issues.append("applicability_mismatch")
        diagnostics.append({
            "audit_unit_id": uid, "rule_id": rule[0], "rule_version": rule[1],
            "outcome": outcome, "correct": uid in correct, "issues": issues,
            "expected": {key: ref[key] for key in ("label", "applicability")},
            "actual": {key: row.get(key) for key in (
                "label", "applicability", "reason_code", "reason", "execution_status")},
            "prediction_count": len(rows),
        })

    rule_versions = []
    for (rule_id, rule_version), group in sorted(by_rule.items()):
        ids = [ref["audit_unit_id"] for ref in group]
        result = metric(group, [row for uid in ids for row in predictions[uid]],
                        [tasks[uid] for uid in ids], versions)
        rule_versions.append({"rule_id": rule_id, "rule_version": rule_version,
                              "metrics": score_metrics(result)})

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
        "metrics": score_metrics(m),
        "rule_versions": rule_versions,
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
