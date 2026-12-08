"""Bind independently read fields to supported policy checks."""
import re
import sys
from collections import defaultdict
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[2] / "policy" / "engine"
sys.path.insert(0, str(ENGINE))
from checks import calendar, evaluate as evaluate_expression, is_valid, number
from normalize import material_id_ok, model_equal, norm_model

MODEL = r"([A-Za-z0-9][A-Za-z0-9_-]*(?: [A-Za-z0-9][A-Za-z0-9_-]*)*)"
FIELD = {
    "primary_model": rf"主型号\s*:\s*{MODEL}",
    "batch": r"批次号\s*:\s*([0-9]+-[0-9]+)",
    "package_model": rf"型号\s*:\s*{MODEL}",
    "material_number": r"材料编号\s*:\s*([A-Za-z0-9_-]+)",
    "coverage_model": rf"覆盖型号\s*:\s*{MODEL}",
    "issued_date": r"(?:签发日|签发日期)\s*:\s*(\d{4}-\d{2}-\d{2})",
    "valid_from": r"有效起始日\s*:\s*(\d{4}-\d{2}-\d{2})",
    "valid_to": r"有效截止日\s*:\s*(\d{4}-\d{2}-\d{2})",
}
WEIGHT = r"标称重量\s*:\s*([+-]?[0-9]+(?:\.[0-9]+)?)\s*([A-Za-z]+)"
CERTIFICATE = "certificate_pages"


def read_fields(task, pages):
    candidates = defaultdict(list)
    rule = task["rule_id"]
    contexts = task.get("metadata", {}).get("material_context", {})
    for material, lines, method in pages:
        role, mid = material.get("role"), material["material_id"]
        face = contexts.get(mid, {}).get("face_id")
        patterns = {}
        if role == "package_photos":
            patterns = {"R010": {"primary_model": FIELD["primary_model"]},
                        "R014": {"batch": FIELD["batch"]},
                        "B001": {"package_model": FIELD["package_model"],
                                 "package_number": FIELD["material_number"]}}.get(rule, {})
            if rule == "R041" and face in {"front", "back"}:
                patterns = {f"{face}_weight": WEIGHT}
        if role == CERTIFICATE:
            names = {"B001": ("coverage_model", "valid_from", "valid_to"),
                     "R048": ("issued_date", "valid_from", "valid_to")}.get(rule, ())
            patterns = {name: FIELD[name] for name in names}
            if rule == "B001":
                patterns["certificate_number"] = FIELD["material_number"]
        for line, box in lines:
            for key, pattern in patterns.items():
                match = re.fullmatch(pattern, line)
                if match:
                    value = match[1] if len(match.groups()) == 1 else list(match.groups())
                    candidates[key].append({
                        "field": key, "value": value, "text": line, "bbox": box, "method": method,
                        "material_id": mid, "page_index": material["page_index"], "face_id": face,
                    })
    # A unique value can have several independent sources. Conflicting values
    # stay visible but cannot be substituted into a rule check.
    values = {}
    details = []
    for key, entries in candidates.items():
        first = entries[0]["value"]
        conflicting = any(row["value"] != first for row in entries)
        if not conflicting:
            values[key] = first
        for row in entries:
            details.append({**row, "conflicting": conflicting})
    return values, details


def references(expression):
    if isinstance(expression, str):
        return [expression[1:]] if expression.startswith(("$facts.", "$task.")) else []
    if isinstance(expression, dict):
        return references(list(expression.values())) if "literal" not in expression else []
    if isinstance(expression, list):
        return list(dict.fromkeys(key for item in expression for key in references(item)))
    return []


def findings(task, policy, facts, rows):
    params = policy.get("policy_params", {})
    data = {"task": task, "facts": facts}
    result = []
    if task["rule_id"] == "B001" and params.get("applicability_fields"):
        metadata = task.get("metadata", {})
        gates = []
        for key in params["applicability_fields"]:
            value = evaluate_expression("$task.metadata." + key, data)
            expected = params["applicability_values"][key]
            gates.append(norm_model(value) == norm_model(expected) if value is not None else None)
            result.append(check(f"适用条件 · {key}", gates[-1], {"metadata." + key: value}))
        applicability = False if False in gates else None if None in gates else True
        if applicability is True:
            edge = metadata.get("package_longest_edge_mm")
            threshold = params["size_threshold_mm"]
            if is_valid(number, edge):
                result.append(check("申报尺寸达到外包装标示阈值", number(edge) >= threshold,
                                    {"metadata.package_longest_edge_mm": edge, "threshold_mm": threshold},
                                    "metadata_check"))
            result.extend(b001_checks(facts, rows, metadata, task["review_date"], params))
        return result, applicability
    if params.get("decision_type") != "fact_checks":
        return result, None
    gate = params["applies_when"]
    applicability = evaluate_expression(gate, data)
    if references(gate) or applicability is not True:
        result.append(check("适用条件", applicability, inputs_for(gate, data)))
    if applicability is True:
        for priority in params.get("priority", []):
            expr = priority["when"]
            if evaluate_expression(expr, data) is True:
                result.append(check(priority["reason"], True, inputs_for(expr, data), "priority"))
                return result, applicability
        for item in params.get("checks", []):
            expr = item["test"]
            result.append(check(item["name"], evaluate_expression(expr, data), inputs_for(expr, data),
                                "requirement"))
    return result, applicability


def inputs_for(expression, data):
    return {key[5:]: value for key in references(expression) if key.startswith("task.")
            and (value := evaluate_expression("$" + key, data)) is not None} | {
                key: data["facts"].get(key[6:]) for key in references(expression) if key.startswith("facts.")}


def check(name, value, inputs, kind="applicability"):
    return {"name": name, "status": "met" if value is True else "not_met" if value is False else "unknown",
            "inputs": inputs, "kind": kind}


def b001_checks(facts, rows, metadata, review, params):
    result = []
    package_model, declared = facts.get("package_model"), metadata.get("declared_model")
    if package_model is not None and isinstance(declared, str):
        result.append(check("包装型号与申报型号一致", model_equal(package_model, declared),
                            {"facts.package_model": package_model, "metadata.declared_model": declared},
                            "material_check"))
    number = facts.get("package_number")
    if number is not None:
        result.append(check("可见包装材料编号符合 QLAB 格式", material_id_ok(number, params["required_material_id_pattern"]),
                            {"facts.package_number": number}, "material_check"))
    start, end = facts.get("valid_from"), facts.get("valid_to")
    ids = {row["material_id"] for row in rows if row["field"] in ("valid_from", "valid_to")}
    if start and end and len(ids) == 1 and is_valid(calendar, review):
        inside = (is_valid(calendar, start) and is_valid(calendar, end)
                  and (calendar(start) <= calendar(review) <= calendar(end) if params["date_inclusive"]
                       else calendar(start) < calendar(review) < calendar(end)))
        result.append(check("所引证明页显示的有效期包含审核日", inside,
                            {"facts.valid_from": start, "facts.valid_to": end, "review_date": review},
                            "material_check"))
    return result
