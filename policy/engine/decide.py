# -*- coding: utf-8 -*-
"""
B001 确定性判定引擎：只读 policy_params 和从材料提取的事实，输出 label/applicability。

关键设计（对应 SOP 6 步）：
- 模型/OCR 只负责把材料文字抽成 facts，绝不直接给结论
- 阈值、枚举、判定顺序全部来自 policy_params —— 换版本只换参数，代码不改
- 步骤顺序固定：适用性 -> 冲突 -> 已证实不满足 -> 影响结论的未知 -> 全部满足

facts 契约（由上游 OCR/多模态模型产出，这里只消费）：
{
  "material_ok": true,              # 材料能否打开（false = error）
  "package": {
     "model": "...", "material_id": "...", "same_label": true/false/null,
     "carrier": "outer"/"tag"/null, "tag_connected": true/false/null
  },
  "cert": {
     "material_id": "...", "covered_models": ["..."],
     "valid_from": "YYYY-MM-DD", "valid_to": "YYYY-MM-DD",
     "fields_complete": true/false/null
  },
  "conflict": {
     "different_active_label_ids": true/false,
     "same_id_different_period": true/false
  },
  "unreadable": ["package.model", ...]   # 哪些关键项读不清
}
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from normalize import norm_model, model_equal, material_id_ok, date_in_window


DECISION_ORDER = [
    "S01 material availability",
    "S02 applicability",
    "S03 conflict check (item 5)",
    "S04 confirmed not-met -> reject",
    "S05 influence-knowledge unknown -> ambiguous",
    "S06 all met -> pass",
]


def decide(task, facts, policy):
    """返回 dict: label / applicability / reason_code / reason / trace(步骤记录)。"""
    params = policy["policy_params"]
    trace = []
    md = task.get("metadata", {})
    sc = md.get("scenario") or {}
    flat = dict(md)
    flat["scenario.is_single_pack"] = sc.get("is_single_pack")

    # ---- S01 运行状态（不是业务结论）----
    if not facts.get("material_ok", True):
        trace.append(("S01", "material unavailable", "error"))
        return {
            "label": None, "applicability": None,
            "reason_code": "material_unavailable", "reason": "材料无法读取或解析",
            "execution_status": "error", "error_code": "material_download_failed",
            "trace": trace,
        }
    trace.append(("S01", "materials ok", None))

    # ---- S02 适用性 ----
    app_fields = params["applicability_fields"]
    app_values = params["applicability_values"]
    unknown, false_hit = [], False
    for k in app_fields:
        got = flat.get(k)
        want = app_values[k]
        if got is None:
            unknown.append(k)
        elif norm_model(got) != norm_model(want) and got != want:
            false_hit = True
    if false_hit:
        trace.append(("S02", "a required applicability condition is false", "not_applicable"))
        return {
            "label": "pass", "applicability": "not_applicable",
            "reason_code": "rule_not_applicable", "reason": "适用条件至少一项明确不满足：非本规则约束商品",
            "execution_status": "completed", "trace": trace,
        }
    if unknown:
        trace.append(("S02", "unknown: " + ",".join(unknown), "unknown"))
        return {
            "label": "ambiguous", "applicability": "unknown",
            "reason_code": "applicability_unknown", "reason": "适用条件未知：" + ",".join(unknown),
            "execution_status": "completed", "trace": trace,
        }
    trace.append(("S02", "applicable", "applicable"))

    pkg = facts.get("package") or {}
    cert = facts.get("cert") or {}
    conf = facts.get("conflict") or {}
    unreadable = set(facts.get("unreadable") or [])

    # ---- S03 冲突优先（原文第 5 项）----
    if conf.get("different_active_label_ids") or conf.get("same_id_different_period"):
        trace.append(("S03", "item-5 conflict detected", "ambiguous"))
        return {
            "label": "ambiguous", "applicability": "applicable",
            "reason_code": "material_conflict", "reason": "第 5 项：有效材料存在冲突，优先判 ambiguous，不任选其一",
            "execution_status": "completed", "trace": trace,
        }
    trace.append(("S03", "no conflict", None))

    # ---- 收集已证实不满足 & 影响结论的未知 ----
    confirmed = []   # 明确不满足（完整清晰范围内）
    unknown_items = []  # 读不清或缺失但非"明确不存在"

    # 包装实拍（原文：应提交包装实拍图）。source_type 由任务上下文提供，
    # 设计稿/渲染稿不是实拍证据；只有全部包装图都不是 photo 才算已证实不满足。
    if params.get("require_photo_for_package"):
        ctx = md.get("material_context") or {}
        ctx = ctx if isinstance(ctx, dict) else {}
        sources = []
        for m in task.get("materials", []):
            if m.get("role") not in ("package_photos", "package"):
                continue
            info = ctx.get(m["material_id"])
            sources.append(info.get("source_type") if isinstance(info, dict) else None)
        if sources:
            if any(s == "photo" for s in sources):
                pass
            elif all(s in ("design", "render") for s in sources):
                confirmed.append("package image is design/render, not a live photo")
            else:
                unknown_items.append("package source_type")

    # 作废文件不作为有效证据（原文第 5 项），也不能单独用于满足要求
    if params.get("void_document_excluded") and cert.get("voided") is True:
        confirmed.append("certificate marked void, cannot satisfy the requirement")

    # 尺寸：只读申报值，禁像素反推
    size = md.get("package_longest_edge_mm")
    if size is None:
        unknown_items.append("package_longest_edge_mm")
    else:
        size = float(size)

    # 包装型号 / 材料编号
    pmodel = pkg.get("model")
    pmid = pkg.get("material_id")
    if pkg.get("model_absent_confirmed") is True:
        confirmed.append("package model absent in complete clear scope")
    elif "package.model" in unreadable:
        unknown_items.append("package.model")
    elif pmodel is None:
        unknown_items.append("package.model")
    elif md.get("declared_model") is None:
        unknown_items.append("declared_model")
    elif not model_equal(pmodel, md.get("declared_model")):
        confirmed.append("package model mismatch")
    if pkg.get("material_id_absent_confirmed") is True:
        confirmed.append("package material_id absent in complete clear scope")
    elif "package.material_id" in unreadable or pmid is None:
        unknown_items.append("package.material_id")
    elif not material_id_ok(pmid, params["required_material_id_pattern"]):
        confirmed.append("package material_id format invalid")

    # 同一标签
    same_label = pkg.get("same_label")
    if same_label is None or "same_label" in unreadable:
        unknown_items.append("same_label")
    elif same_label is False:
        confirmed.append("two fields on different labels")

    # 载体：阈值来自 policy，严格小于才可用附签，等号归外包装
    carrier = pkg.get("carrier")
    threshold = params["size_threshold_mm"]
    if size is not None and params["threshold_op"] == "lt_allows_tag":
        allowed = ("outer",) if size >= threshold else ("outer", "tag")
        if carrier is None or "carrier" in unreadable:
            unknown_items.append("carrier")
        elif carrier not in allowed:
            confirmed.append("carrier violates size threshold")
        if carrier == "tag" and carrier in allowed:
            conn = pkg.get("tag_connected")
            if conn is None or "tag_connected" in unreadable:
                unknown_items.append("tag_connection")
            elif conn is False:
                confirmed.append("tag connection not shown")

    # 证明文件四字段
    if cert.get("fields_complete") is False:
        confirmed.append("certificate missing required field")
    elif cert.get("fields_complete") is None:
        unknown_items.append("certificate fields")
    cmid = cert.get("material_id")
    if cmid is None or "cert.material_id" in unreadable:
        unknown_items.append("cert.material_id")
    elif pmid is not None and norm_model(cmid) != norm_model(pmid):
        confirmed.append("certificate id differs from package")
    covered = cert.get("covered_models")
    declared_model = md.get("declared_model")
    if cert.get("covered_models_absent_confirmed") is True:
        confirmed.append("certificate covers no model")
    elif "cert.covered_models" in unreadable or covered is None:
        unknown_items.append("cert.covered_models")
    elif not covered:
        confirmed.append("certificate covers no model")
    elif declared_model is not None and not any(model_equal(x, declared_model) for x in covered):
        if None in covered:
            unknown_items.append("cert.covered_models")
        else:
            confirmed.append("certificate does not cover declared model")

    # 日期：review_date 来自任务，不用系统时间
    w = date_in_window(cert.get("valid_from"), cert.get("valid_to"),
                       task.get("review_date"), params["date_inclusive"])
    if w is None:
        # 区分"明确非法/超期"与"读不清"
        if "cert.valid_from" in unreadable or "cert.valid_to" in unreadable:
            unknown_items.append("certificate date unreadable")
        else:
            confirmed.append("illegal or out-of-period date")
    elif w is False:
        confirmed.append("review_date outside validity")

    # ---- S04 已证实不满足优先于未知 ----
    if confirmed:
        trace.append(("S04", "confirmed not-met: " + "; ".join(confirmed), "reject"))
        return {
            "label": "reject", "applicability": "applicable",
            "reason_code": "requirement_not_met", "reason": "完整清晰范围确认不满足：" + "；".join(confirmed),
            "execution_status": "completed", "trace": trace,
            "_debug": {"confirmed": confirmed, "unknown": unknown_items},
        }
    # ---- S05 未知降级 ----
    if unknown_items:
        trace.append(("S05", "unknown: " + "; ".join(unknown_items), "ambiguous"))
        return {
            "label": "ambiguous", "applicability": "applicable",
            "reason_code": "insufficient_evidence", "reason": "证据不足：" + "；".join(unknown_items),
            "execution_status": "completed", "trace": trace,
            "_debug": {"confirmed": confirmed, "unknown": unknown_items},
        }
    # ---- S06 全满足 ----
    trace.append(("S06", "all requirements met", "pass"))
    return {
        "label": "pass", "applicability": "applicable",
        "reason_code": "all_requirements_met", "reason": "全部适用要求满足。",
        "execution_status": "completed", "trace": trace,
        "_debug": {"confirmed": confirmed, "unknown": unknown_items,
                   "threshold_mm": threshold, "carrier_allowed": allowed},
    }
