# -*- coding: utf-8 -*-
"""
指标核心：A / U / Q 与边界情况处理。

设计原则
--------
1. **自包含**：不 import 资料包里的 contracts.py / quality.py，交付物不依赖外部路径。
2. **语义对齐官方**：prediction_errors 是官方 contracts.py 的逐条移植，错误码保持一致；
   tests/check_parity.py 用随机畸形数据与官方 quality.py 对拍，不一致即失败。
3. **边界即定义**：重复输出、执行错误、非法标签、错版本、额外单元、缺失、空集合
   不是异常分支，而是指标定义的一部分。

指标定义（协议 1.3.1）
--------------------
- all     = 冻结的参考单元总数；error / invalid / missing **仍占分母**
- correct = 合法输出 **且** label 与 applicability 同时正确
- A       = correct / all
- U       = 真值 pass/reject 中判对的 ÷ 真值 pass+reject 总数（无此类真值时退化为 A）
- Q       = 0.7·A + 0.3·U
"""
import json
import math

LABELS = ("pass", "reject", "ambiguous")
APPLICABILITY = ("applicable", "not_applicable", "unknown")
EXECUTION_STATUS = ("completed", "error")

REQUIRED_FIELDS = {
    "audit_unit_id", "rule_id", "rule_version", "execution_status", "label",
    "applicability", "reason_code", "reason", "evidence", "artifact_version",
    "trace_id", "latency_ms", "cost_units",
}
OPTIONAL_FIELDS = {"error_code", "confidence"}


# ---------- 基础判定（与官方 contracts.py 同义） ----------
def nonempty(x, maxlen=16384):
    return isinstance(x, str) and bool(x.strip()) and len(x) <= maxlen


def integer(x, minimum=1):
    return type(x) is int and x >= minimum


def number(x):
    try:
        return type(x) in (int, float) and math.isfinite(x) and x >= 0
    except OverflowError:
        return False


def bbox_ok(b):
    return (isinstance(b, list) and len(b) == 4
            and all(number(x) and x <= 1 for x in b)
            and b[0] < b[2] and b[1] < b[3])


def visual_evidence_required(task, applicability):
    """
    官方公开的最小判定：哪些情况下「没有证据」仍可接受。
    它只回答「要不要视觉证据」，不判断证据内容真假。
    """
    if applicability in ("not_applicable", "unknown") or not task.get("materials"):
        return False
    rid = task.get("rule_id")
    meta = task.get("metadata") or {}
    ctx_all = meta.get("material_context", {})
    if not isinstance(ctx_all, dict):
        ctx_all = {}

    def contexts():
        return [ctx_all.get(m.get("material_id"), {}) for m in task.get("materials", [])]

    if rid == "R002" and isinstance(meta.get("required_faces"), list):
        faces = {c.get("face_id") for c in contexts()
                 if isinstance(c, dict) and isinstance(c.get("face_id"), str)}
        if any(f not in faces for f in meta["required_faces"]):
            return False
    if rid == "R006" and contexts() and all(
            isinstance(c, dict) and c.get("source_type") in ("design", "render", "unknown")
            for c in contexts()):
        return False
    if rid == "R019" and not any(
            isinstance(c, dict) and c.get("face_id") == "front" for c in contexts()):
        return False
    if rid == "R022" and meta.get("package_longest_edge_mm") is None:
        return False
    if rid in ("R024", "R030") and contexts() and all(
            isinstance(c, dict) and c.get("is_standard_front_view") is False for c in contexts()):
        return False
    if rid == "R059" and meta.get("declared_color_name") in ("蓝色", "蓝盒", "蓝色练习盒"):
        return False
    return True


def prediction_errors(row, task, expected_artifact_version=None):
    """
    返回问题代码列表；空列表 = 合法输出。
    与官方 contracts.prediction_errors 一致：**遇到第一个问题就返回**。
    """
    if not isinstance(row, dict):
        return ["prediction_not_object"]
    if not REQUIRED_FIELDS <= set(row) or set(row) - REQUIRED_FIELDS - OPTIONAL_FIELDS:
        return ["prediction_fields"]
    if any(not nonempty(row[k], 256)
           for k in ("audit_unit_id", "rule_id", "rule_version", "artifact_version", "trace_id")):
        return ["prediction_identifier"]
    if any(row[k] != task[k] for k in ("audit_unit_id", "rule_id", "rule_version")):
        return ["wrong_unit_rule_or_version"]
    if expected_artifact_version is not None and row["artifact_version"] != expected_artifact_version:
        return ["artifact_version_not_executed"]
    if not nonempty(row["reason"]) or not nonempty(row["reason_code"], 256):
        return ["blank_reason"]
    if not number(row["latency_ms"]) or (row["cost_units"] is not None
                                         and not number(row["cost_units"])):
        return ["invalid_resource_value"]
    if "confidence" in row and (not number(row["confidence"]) or row["confidence"] > 1):
        return ["invalid_confidence"]
    if "error_code" in row and not nonempty(row["error_code"], 256):
        return ["invalid_error_code"]

    status = row["execution_status"]
    if status == "completed":
        if not isinstance(row["label"], str) or row["label"] not in LABELS:
            return ["invalid_label"]
        if not isinstance(row["applicability"], str) or row["applicability"] not in APPLICABILITY:
            return ["invalid_applicability"]
        if row["applicability"] == "not_applicable" and (
                row["label"] != "pass" or row["reason_code"] != "rule_not_applicable"):
            return ["inconsistent_not_applicable"]
        if row["applicability"] == "unknown" and row["label"] != "ambiguous":
            return ["inconsistent_unknown"]
    elif status == "error":
        if row["label"] is not None or not nonempty(row.get("error_code"), 256):
            return ["invalid_execution_error"]
        if row["applicability"] is not None and (
                not isinstance(row["applicability"], str)
                or row["applicability"] not in APPLICABILITY):
            return ["invalid_error_applicability"]
    else:
        return ["invalid_execution_status"]

    ev = row["evidence"]
    if not isinstance(ev, list) or len(ev) > 1000:
        return ["invalid_evidence_array"]
    pages = {(m["material_id"], m["page_index"]) for m in task.get("materials", [])}
    seen = set()
    for e in ev:
        if (not isinstance(e, dict)
                or not {"material_id", "page_index", "fact"} <= set(e)
                or set(e) - {"material_id", "page_index", "fact", "bbox", "rule_quote"}):
            return ["invalid_evidence_fields"]
        if not nonempty(e["material_id"], 128) or not integer(e["page_index"]):
            return ["invalid_evidence_identifier_or_page"]
        if (e["material_id"], e["page_index"]) not in pages:
            return ["evidence_material_page_not_in_input"]
        if not nonempty(e["fact"]):
            return ["blank_evidence_fact"]
        if "rule_quote" in e and not nonempty(e["rule_quote"]):
            return ["blank_rule_quote"]
        if "bbox" in e and not bbox_ok(e["bbox"]):
            return ["invalid_bbox"]
        key = json.dumps(e, sort_keys=True, ensure_ascii=False)
        if key in seen:
            return ["duplicate_evidence"]
        seen.add(key)

    if (status == "completed"
            and visual_evidence_required(task, row["applicability"])
            and not row["evidence"]):
        return ["required_visual_evidence_missing"]
    return []


def index_inputs(tasks):
    """Validate the organizer input before joining predictions to references."""
    fields = {"audit_unit_id", "sample_id", "rule_id", "rule_version", "review_date",
              "metadata", "materials"}
    material_fields = {"material_id", "role", "page_index", "relative_path", "media_type"}
    indexed = {}
    for task in tasks:
        if not isinstance(task, dict) or task.keys() != fields:
            raise ValueError("审核任务字段无效")
        if not all(nonempty(task[k], 256) for k in fields - {"metadata", "materials"}):
            raise ValueError("审核任务标识无效")
        uid = task["audit_unit_id"]
        if uid in indexed:
            raise ValueError(f"重复的审核任务：{uid}")
        if not isinstance(task["metadata"], dict) or not isinstance(task["materials"], list):
            raise ValueError(f"审核任务结构无效：{uid}")
        mids = set()
        for material in task["materials"]:
            if not isinstance(material, dict) or material.keys() != material_fields:
                raise ValueError(f"材料字段无效：{uid}")
            mid, path = material["material_id"], material["relative_path"]
            if (not nonempty(mid, 128) or mid in mids or not nonempty(material["role"], 128)
                    or not nonempty(path, 4096) or any(c in path for c in ("\\", "\x00", ":"))
                    or any(part in ("", ".", "..") for part in path.split("/"))
                    or not integer(material["page_index"])
                    or material["media_type"] not in ("image/png", "image/jpeg", "application/pdf")):
                raise ValueError(f"材料信息无效：{uid}")
            mids.add(mid)
        indexed[uid] = task
    return indexed


def metric(references, outputs, tasks, artifact_versions=None):
    """计算 A / U / Q 与全部计数。references 为冻结的参考集。"""
    ins = index_inputs(tasks)

    ref_by_id = {}
    for r in references:
        if not isinstance(r, dict):
            raise ValueError("reference 不是对象")
        uid = r.get("audit_unit_id")
        if not nonempty(uid, 256):
            raise ValueError("reference 缺少 audit_unit_id")
        if r.get("label") not in LABELS or r.get("applicability") not in APPLICABILITY:
            raise ValueError("reference label / applicability 非法")
        if uid in ref_by_id or uid not in ins:
            raise ValueError("reference 与输入不匹配或重复")
        t = ins[uid]
        if r.get("rule_id") != t["rule_id"] or r.get("rule_version") != t["rule_version"]:
            raise ValueError("reference 规则/版本与输入不一致")
        ref_by_id[uid] = r

    groups = {uid: [] for uid in ref_by_id}
    extraneous = 0
    unidentified = 0
    for p in outputs:
        if not isinstance(p, dict) or not nonempty(p.get("audit_unit_id"), 256):
            unidentified += 1
            continue
        uid = p["audit_unit_id"]
        if uid not in ref_by_id:
            extraneous += 1  # 额外单元单列，不进分母
            continue
        groups[uid].append(p)

    c = {
        "all": len(references), "correct": 0, "label_only_correct": 0,
        "applicability_correct": 0, "binary_correct": 0,
        "binary_truth": sum(1 for r in references if r["label"] in ("pass", "reject")),
        "pass": 0, "reject": 0, "ambiguous": 0, "error": 0,
        "invalid": 0, "missing": 0,
        "extraneous": extraneous, "unidentified_invalid_records": unidentified,
    }

    outcomes, issues, correct_ids = {}, {}, []
    for uid, r in ref_by_id.items():
        rows = groups[uid]
        if not rows:
            out, errs = "missing", []
        elif len(rows) > 1:
            # 重复输出：整单元 invalid，**不挑最好的那条**
            out, errs = "invalid", ["duplicate_output"]
        else:
            expected = None
            errs = []
            if artifact_versions is not None:
                expected = artifact_versions.get(r["rule_id"] + "@" + r["rule_version"])
                if expected is None:
                    errs.append("rule_artifact_not_built")
            errs.extend(prediction_errors(rows[0], ins[uid], expected))
            if errs:
                out = "invalid"
            elif rows[0]["execution_status"] == "error":
                out = "error"  # 运行故障：不计正确，但仍占分母
            else:
                out = rows[0]["label"]

        outcomes[uid] = out
        if out in c:
            c[out] += 1
        if errs:
            issues[uid] = errs

        if out in LABELS:
            label_ok = out == r["label"]
            app_ok = rows[0]["applicability"] == r["applicability"]
            c["label_only_correct"] += int(label_ok)
            c["applicability_correct"] += int(app_ok)
            if label_ok and app_ok:
                c["correct"] += 1
                correct_ids.append(uid)
                if out in ("pass", "reject"):
                    c["binary_correct"] += 1

    n = c["all"]
    decided = c["pass"] + c["reject"]
    a = (c["correct"] / n) if n else None
    u = (c["binary_correct"] / c["binary_truth"]) if c["binary_truth"] else a

    c.update({
        "accuracy": a,
        "label_only_accuracy": (c["label_only_correct"] / n) if n else None,
        "applicability_accuracy": (c["applicability_correct"] / n) if n else None,
        "machine_review_rate": (decided / n) if n else None,
        "machine_accuracy": (c["binary_correct"] / decided) if decided else None,
        "correct_decisive_coverage": u,
        "quality": (0.7 * a + 0.3 * u) if n else None,
        "correct_ids": correct_ids,
        "outcomes": outcomes,
        "issues": issues,
        "protocol_version": "1.3.1",
    })
    return c
