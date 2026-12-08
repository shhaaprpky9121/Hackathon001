# -*- coding: utf-8 -*-
"""ambiguous → 缺证追问：把"判不了"变成"还差什么、补什么能解开"。

数据来源是引擎自己的判定轨迹（trace 的 S02/S03/S05 与 _debug.unknown），
不重新判、不改 label，也不碰 13 字段预测契约：追问是侧车，单独一份。

两类缺口要分开：
- 证据缺口：材料能补（补拍、补件、补申报字段）→ can_resolve=True
- 规则缺口：原文没定义、口径禁止自补 → can_resolve=False，追问也解不开
"""
import json
import re

# 关键词 → (中文短名, 补什么)。顺序即优先级，命中即停。
HINTS = [
    ("package_longest_edge_mm", "包装最长边", "在申报里填包装最长边的实测毫米数（不接受从照片反推）"),
    ("尺寸", "包装最长边", "在申报里填包装最长边的实测毫米数（不接受从照片反推）"),
    ("tag_connection", "附签固定关系", "拍一张附签与包装固定连接处的特写，能看出是一体的"),
    ("附签", "附签", "拍一张附签与包装固定连接处的特写，能看出是一体的"),
    ("carrier", "编号载体", "补一张能看清材料编号印在外包装还是附签的实拍"),
    ("载体", "编号载体", "补一张能看清材料编号印在外包装还是附签的实拍"),
    ("same_label", "同一标签", "把两个字段拍进同一张同框照，证明在同一张标签上"),
    ("同一标签", "同一标签", "把两个字段拍进同一张同框照，证明在同一张标签上"),
    ("main_view", "主视图", "补一张未裁切、四边完整可见的商品主面实拍"),
    ("主视图", "主视图", "补一张未裁切、四边完整可见的商品主面实拍"),
    ("四边", "四边完整性", "补一张未裁切、四边完整可见的商品主面实拍"),
    ("边界", "四边完整性", "补一张未裁切、四边完整可见的商品主面实拍"),
    ("包装型号", "包装型号", "补一张包装型号的清晰特写，并说明它印在哪张标签上"),
    ("型号", "包装型号", "补一张包装型号的清晰特写，并说明它印在哪张标签上"),
    ("material_id", "材料编号", "补一张材料编号的清晰特写，编号要能逐字读出"),
    ("编号", "材料编号", "补一张材料编号的清晰特写，编号要能逐字读出"),
    ("cert", "证明文件", "补交覆盖该型号、在有效期内的证明文件整页（四字段齐全）"),
    ("证明", "证明文件", "补交覆盖该型号、在有效期内的证明文件整页（四字段齐全）"),
    ("valid_", "证明有效期", "补交能看清证明起止日期的整页扫描"),
    ("有效期", "证明有效期", "补交能看清证明起止日期的整页扫描"),
    ("required_text", "指定文案", "补一张含指定文案的正面清晰照，文案需完整可读"),
    ("文案", "指定文案", "补一张含指定文案的正面清晰照，文案需完整可读"),
    ("voided", "作废状态", "补交一份未标注作废的有效证明"),
    ("作废", "作废状态", "补交一份未标注作废的有效证明"),
    ("单位", "计量单位", "补一张带单位标注的规格实拍，或在申报里补齐该数值的单位"),
    ("重量", "重量/规格", "补一张带单位标注的重量实拍，或补申报里的重量数值"),
    ("撤回", "撤回/签发日期", "补交能看清签发日与撤回日的证明文件整页"),
    ("签发", "签发日期", "补交能看清签发日期与有效期的证明文件整页"),
    ("日期", "文件日期", "补交能看清相关日期的证明文件整页"),
    ("冲突", "材料冲突", "说明两处冲突材料以哪一份为准，或撤回其中一份"),
    ("补图", "同一字段的无遮挡视图", "补一张同一目标字段、无遮挡的视图，且要能看出与主图是同一字段"),
    ("适用条件", "商品申报字段", "在申报里补齐缺失的商品字段（市场、类别、供电方式、型号等）"),
]

# 申报字段 → (中文短名, 怎么填)。适用性未知时，缺的通常就是这些 metadata。
FIELDS = {
    "market": ("市场", "在申报里填市场代码（如 US / EU）"),
    "category": ("商品类别", "在申报里填商品类别（如桌面灯 / 充电器）"),
    "power_mode": ("供电方式", "在申报里填供电方式（如可充电 / 插电）"),
    "declared_model": ("申报型号", "在申报里填型号原文"),
    "package_longest_edge_mm": ("包装最长边", "在申报里填包装最长边的实测毫米数"),
    "has_outer_package": ("外包装商品身份", "在申报里说明是否属于带外包装的商品"),
    "is_single_pack": ("单件包装", "在申报里说明是否单件包装"),
    "is_practice_box": ("练习盒身份", "在申报里说明是否属于练习盒"),
    "language_mode": ("语言模式", "在申报里填语言模式（单语 / 双语）"),
    "declared_quantity": ("申报数量", "在申报里填申报数量"),
    "expected_page_count": ("证明页数", "在申报里填证明文件页数"),
}


def _is_field_name(value):
    return bool(re.fullmatch(r"[a-z][a-z0-9_]*", value))


def _split_items(raw):
    """applicability 的未知字段常用逗号串起来，拆成一条一条。"""
    out = []
    for item in raw:
        parts = [p.strip() for p in item.split(",") if p.strip()]
        if parts and all(_is_field_name(p) for p in parts):
            out.extend(parts)
        else:
            out.append(item)
    return out


def _fields_in(expr, found):
    """从 applies_when 里取 $task / $facts 引用，把口径说明换回具体字段名。"""
    if isinstance(expr, dict):
        for value in expr.values():
            _fields_in(value, found)
    elif isinstance(expr, list):
        for value in expr:
            _fields_in(value, found)
    elif isinstance(expr, str) and expr.startswith("$"):
        path = expr[1:].split(".")
        if path[0] == "facts" and len(path) > 1:
            found.append(path[1])
        elif path[0] == "task":
            for part in path[::-1]:
                if _is_field_name(part):
                    found.append(part)
                    break
    return found


def _describe(item, policy):
    """返回 (中文短名, 补什么)。"""
    if _is_field_name(item) and item in FIELDS:
        return FIELDS[item]
    for key, label, supply in HINTS:
        if key in item:
            return label, supply
    if _is_field_name(item):
        return item, "在申报里补齐字段 " + item + " 的可核对值"
    return item[:24], "补一张能明确这一点的清晰实拍，或补一条可核对的申报信息"


def _rule_gap(policy):
    """R059/R060 这类原文语义缺口：追问也解不开，只能如实记 ambiguous。"""
    sop = policy.get("sop") or {}
    joined = " ".join(str(x) for x in (policy.get("source_quotes") or []))
    joined += " " + " ".join(str(x) for x in (sop.get("clarifications") or []))
    return bool(re.search(r"未定义|不得自补|语义缺口", joined))


def _missing_from_trace(trace):
    found = []
    for step, detail, _ in trace or []:
        if not isinstance(detail, str) or step not in ("S02", "S03", "S05"):
            continue
        body = detail.split("：", 1)[-1] if "：" in detail else detail
        for part in re.split(r"；", body):
            part = part.strip()
            if not part or part in ("unconditional", "no conflict"):
                continue
            if part.startswith("unknown: "):
                part = part[len("unknown: "):].strip()
            if part and part not in found:
                found.append(part)
    return found


def explain(task, policy, facts, result):
    """返回追问结构；结论明确（pass/reject）时不追问，返回 None。"""
    label = result.get("label")
    if result.get("execution_status") == "error":
        return {
            "kind": "cannot_observe",
            "rule": f"{task['rule_id']} v{task['rule_version']}",
            "can_resolve": True,
            "missing": [{"item": result.get("error_code") or "观察失败",
                         "label": "材料读取",
                         "raw": result.get("reason") or "",
                         "supply": "重传可读的材料（原图或单页 PDF），再跑一次"}],
            "question": "这份材料没能读出来，暂时给不出结论。重传可读版本即可继续。",
            "phrasing_source": "engine",
        }
    if label != "ambiguous":
        return None

    raw = _missing_from_trace(result.get("trace"))
    for item in (result.get("_debug") or {}).get("unknown") or []:
        if str(item) not in raw:
            raw.append(str(item))
    if not raw:
        reason = str(result.get("reason") or "")
        body = reason.split("：", 1)[-1] if "：" in reason else reason
        raw = [body.strip()] if body.strip() else ["适用条件"]
    raw = _split_items(raw)
    # 适用性未知在 fact_checks 里会给出整句 scope，换成它真正引用的字段
    params = policy.get("policy_params") or {}
    fixed = []
    for item in raw:
        if len(item) <= 30 and "applicable" not in item:
            fixed.append(item)
            continue
        source = params.get("applies_when")
        if not source:
            source = params.get("applicability_fields")
        fields = _fields_in(source, []) if source else []
        if not fields and isinstance(source, list) and all(
                isinstance(x, str) and _is_field_name(x) for x in source):
            fields = list(source)
        fixed.extend(fields or ["适用条件"])
    raw = _split_items(fixed)

    rule_gap = _rule_gap(policy)
    missing = []
    for item in raw[:5]:
        if rule_gap:
            missing.append({
                "item": item,
                "label": item if len(item) <= 30 else item[:28] + "…",
                "supply": "规则原文未定义这一情形，补材料也判不了；按口径如实记 ambiguous，"
                           "不自补阈值，等规则负责人给口径",
            })
            continue
        label_text, supply = _describe(item, policy)
        missing.append({"item": item, "label": label_text, "supply": supply})
    clause = ((policy.get("sop") or {}).get("label_conditions") or {}).get("ambiguous") or []
    rule_ref = f"{task['rule_id']} v{task['rule_version']}"
    first = missing[0]
    if rule_gap:
        question = (f"{rule_ref} 这条对「{first['label']}」没有定义，"
                    "按口径记 ambiguous，不自行补阈值；需要规则负责人给出判定口径。")
    else:
        question = (f"{rule_ref} 这条暂时判不了，还差「{first['label']}」：{first['supply']}。"
                    "补上就能出 pass/reject，否则维持 ambiguous。")
    return {
        "kind": "rule_gap" if rule_gap else "evidence_gap",
        "rule": rule_ref,
        "can_resolve": not rule_gap,
        "missing": missing,
        "rule_clause": clause[0] if clause else None,
        "question": question,
        "phrasing_source": "engine",
    }


TEMPLATE_PROMPT = """你在写一句给商品运营看的追问。只改写 question 与每条 supply 的措辞，
不许改 missing 的 item/label、不许改结论、不许新增缺失项、不许自己编阈值。
语气直接，一句话说清"还差什么、补什么能解开"，不超过 60 字，不要客套。
规则原文：%s
现有追问结构（只改措辞）：
%s
只输出 JSON：{"question":"...","supply":{"<item>":"..."}}
"""


def phrase_with_model(gap, policy, model, call=None):
    """可选：让模型把已经确定的缺口改写成更顺的追问（不重判）。"""
    if not gap or gap.get("kind") != "evidence_gap":
        return gap
    prompt = TEMPLATE_PROMPT % (
        "\n".join(str(q) for q in (policy.get("source_quotes") or [])),
        json.dumps({"missing": gap["missing"], "question": gap["question"]}, ensure_ascii=False))
    try:
        raw = (call or _default_call)(prompt, model)
        body = raw.strip()
        if body.startswith("```"):
            body = body.split("\n", 1)[1].rsplit("```", 1)[0]
        start, end = body.find("{"), body.rfind("}")
        rewritten = json.loads(body[start:end + 1])
    except (RuntimeError, ValueError, KeyError, OSError, TypeError):
        return gap
    question = rewritten.get("question")
    if not isinstance(question, str) or not question.strip():
        return gap
    supplies = rewritten.get("supply") or {}
    gap = dict(gap)
    gap["question"] = question.strip()[:120]
    gap["missing"] = [dict(m, supply=supplies[m["item"]])
                      if isinstance(supplies.get(m["item"]), str) else m
                      for m in gap["missing"]]
    gap["phrasing_source"] = "model"
    return gap


def _default_call(prompt, model, timeout=120):
    import model_api
    return model_api.call(prompt, model=model, timeout=timeout)
