# -*- coding: utf-8 -*-
"""
通用判定引擎：同一套 6 步骨架，按 policy.decision_type 选择原子判定器。

这是从 B001 样板推广到 60 条的验证版。目前支持 3 种原子判定器：
- material_presence  : 材料齐备性（R001 主视图四边）
- size_carrier        : 尺寸阈值 + 载体分支（R022）
- required_text       : 条件触发 + 必需文案（R055）

骨架固定不变：
  S01 运行状态 -> S02 适用性 -> S03 冲突 -> S04 已证实不满足 -> S05 未知 -> S06 全满足
换规则只换 policy 文件，不动本文件。
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from normalize import norm_model
from checks import run as run_checks

STEPS = [
    "S01 material availability", "S02 applicability", "S03 conflict",
    "S04 confirmed not-met", "S05 unknown", "S06 all met",
]


def _gate(task, params):
    """S02 适用性门。返回 (verdict, detail)；verdict in applicable/not_applicable/unknown。"""
    md = task.get("metadata", {})
    sc = md.get("scenario") or {}
    req = params.get("applicability", {})
    fields = req.get("fields", [])
    values = req.get("values", {})
    if not fields:
        return "applicable", "unconditional"
    unknown, false_hit = [], False
    for k in fields:
        # 字段可能在 metadata 顶层或 scenario 下（字典 §3）
        got = md.get(k) if k in md else sc.get(k)
        want = values.get(k)
        if got is None:
            unknown.append(k)
        elif isinstance(want, bool) or isinstance(got, bool):
            if got != want:
                false_hit = True
        elif norm_model(got) != norm_model(want):
            false_hit = True
    if false_hit:
        return "not_applicable", "known false: " + ",".join(f for f in fields if md.get(f) is not None)
    if unknown:
        return "unknown", "unknown: " + ",".join(unknown)
    return "applicable", "all applicable conditions true"


def _result(label, app, code, reason, trace, **extra):
    d = {"label": label, "applicability": app, "reason_code": code,
         "reason": reason, "execution_status": "completed", "trace": trace}
    d.update(extra)
    return d


def decide(task, facts, policy):
    params = policy["policy_params"]
    dtype = params["decision_type"]
    trace = []

    # S01 运行状态
    if not facts.get("material_ok", True):
        trace.append(("S01", "material unavailable", "error"))
        return {"label": None, "applicability": None,
                "reason_code": "material_unavailable", "reason": "材料无法读取或解析",
                "execution_status": "error", "error_code": "material_download_failed",
                "trace": trace}
    trace.append(("S01", "materials ok", None))

    if dtype == "fact_checks":
        step, label, app, code, findings = run_checks(task, facts, params)
        prefix = {
            "S02": "适用性",
            "S03": "特别规则",
            "S04": "已证实不满足",
            "S05": "影响结论的事实未知",
            "S06": "全部满足",
        }[step]
        detail = prefix + "：" + "；".join(findings)
        trace.append((step, detail, label))
        return _result(label, app, code, detail, trace)

    # S02 适用性
    verdict, detail = _gate(task, params)
    trace.append(("S02", detail, verdict))
    if verdict == "not_applicable":
        return _result("pass", "not_applicable", "rule_not_applicable",
                       "适用条件明确不满足：" + detail, trace)
    if verdict == "unknown":
        return _result("ambiguous", "unknown", "applicability_unknown",
                       "适用条件未知：" + detail, trace)

    # S03 冲突（本三条原文无冲突条款，留钩子）
    trace.append(("S03", "no conflict", None))

    # S04 / S05 / S06 交给原子判定器
    if dtype == "material_presence":
        out = _material_presence(task, facts, params)
    elif dtype == "size_carrier":
        out = _size_carrier(task, facts, params)
    elif dtype == "required_text":
        out = _required_text(task, facts, params)
    else:
        raise ValueError("unknown decision_type: " + dtype)
    step, detail2, label, debug = out
    trace.append((step, detail2, label))
    code = {"reject": "requirement_not_met", "ambiguous": "insufficient_evidence",
            "pass": "all_requirements_met"}[label]
    return _result(label, "applicable", code, detail2, trace, _debug=debug)


def _material_presence(task, facts, params):
    """R001：提交一张可见包装主面四个边界的实拍图。"""
    f = facts.get("presence") or {}
    confirmed, unknown = [], []
    if f.get("main_view_submitted") is False:
        confirmed.append("未提交主视图")
    elif f.get("main_view_submitted") is None:
        unknown.append("主视图是否提交")
    if f.get("edges_cropped") is True:
        confirmed.append("明确裁去边界")
    # 遮挡是"影响结论的未知"，优先于"可见"结论
    if f.get("edges_obscured") is True:
        unknown.append("边界被遮挡无法确认")
    elif f.get("four_edges_visible") is not True and f.get("main_view_submitted") is not False:
        unknown.append("四边是否完整可见")
    if confirmed:
        return "S04", "；".join(confirmed), "reject", {"confirmed": confirmed, "unknown": unknown}
    if unknown:
        return "S05", "；".join(unknown), "ambiguous", {"confirmed": confirmed, "unknown": unknown}
    return "S06", "主视图四边完整可见", "pass", {"confirmed": [], "unknown": []}


def _size_carrier(task, facts, params):
    """R022：尺寸只读申报值；<80 可附签，>=80 必须外包装；尺寸缺失 ambiguous。"""
    size = task.get("metadata", {}).get("package_longest_edge_mm")
    th = params["size_threshold_mm"]
    dbg = {"threshold_mm": th, "size": size}
    if size is None:
        return "S05", "尺寸缺失（不从照片估计）", "ambiguous", dbg
    size = float(size)
    carrier = facts.get("carrier")
    if carrier is None:
        return "S05", "载体类型不可确认", "ambiguous", dbg
    if size >= th:
        if carrier != "outer":
            return "S04", "尺寸 %s≥%s 但编号不在外包装" % (size, th), "reject", dbg
        if facts.get("tag_connected") is False and carrier == "tag":
            return "S04", "附签连接关系不成立", "reject", dbg
        return "S06", "尺寸 %s≥%s，外包装合规" % (size, th), "pass", dbg
    # size < th：附签或外包装都可，附签须固定连接
    if carrier not in ("outer", "tag"):
        return "S04", "编号不在外包装或固定附签上", "reject", dbg
    if carrier == "tag" and facts.get("tag_connected") is False:
        return "S04", "小包装附签连接关系不成立", "reject", dbg
    if carrier == "tag" and facts.get("tag_connected") is None:
        return "S05", "附签连接关系不可确认", "ambiguous", dbg
    return "S06", "尺寸 %s<%s，载体合规" % (size, th), "pass", dbg


def _required_text(task, facts, params):
    """R055：适用时包装须含指定文案。"""
    p = facts.get("text") or {}
    need = params["required_text"]
    confirmed, unknown = [], []
    if p.get("present") is True:
        return "S06", "文案完整出现：" + need, "pass", {"confirmed": [], "unknown": []}
    if p.get("unreadable") is True:
        unknown.append("文案区域不可读")
    elif p.get("present") is False:
        confirmed.append("完整清晰范围内缺少文案：" + need)
    else:
        unknown.append("文案是否存在未确认")
    if confirmed:
        return "S04", "；".join(confirmed), "reject", {"confirmed": confirmed, "unknown": unknown}
    return "S05", "；".join(unknown), "ambiguous", {"confirmed": confirmed, "unknown": unknown}
