"""把缺口翻译成商家能照着拍的“补拍卡”。

缺口账本（gaps）说的是“还差哪个事实”，商家听了不知道该怎么拍。
这里给每条缺口配一张卡：拍什么、怎么拍、拍了能解哪条、传上来只重跑哪条。
"""
from __future__ import annotations

import re

ACCEPT = "JPG / PNG，短边 ≥ 800px；一张只解决一件事，别拼图"

# 规则级拍摄指引：按缺口条目的关键词命中，命中不了就用兜底文案。
SHOTS = {
    "B001": [
        {
            "keys": ["附签", "连接"],
            "title": "拍附签与包装的连接处",
            "shot": "把附签和它所在的包装放进同一张画面：附签完整、连接处（贴合边 / 挂绳 / 胶带）不被手指、阴影或反光挡住。不要只拍一张附签。",
            "why": "规则只认“同框可见的连接关系”，单独的附签照片不算证据。",
        },
        {
            "keys": ["同一标签", "同标签", "型号", "材料编号"],
            "title": "近景拍包装标签",
            "shot": "正对标签拍近景，型号与材料编号要在同一张标签上、同时清晰可读；标签四角不要被裁掉，避开反光和折痕。",
            "why": "两个字段必须在同一标签上才能互相关联，分两张拍会被判成不同标签。",
        },
        {
            "keys": ["证明", "有效期", "起止", "覆盖"],
            "title": "证明文件整页平铺",
            "shot": "把证明文件整页平铺拍全：文件编号、覆盖型号、有效期起止日四要素都要在画面里，不要裁边、不要只拍局部。",
            "why": "这条要看四个字段是否齐全且互相自洽，缺一项就仍然读不出结论。",
        },
        {
            "keys": ["作废", "冲突"],
            "title": "多份材料一次拍全",
            "shot": "如果同型号有多份标签或证明，把它们放进同一张（或分别拍全并保留边缘），作废章 / 失效标记不要被遮挡。",
            "why": "有作废标记或两份都在有效期时，规则会优先判待定，必须让系统看见全部材料。",
        },
        {
            "keys": ["检查面", "正面", "侧面", "背面"],
            "title": "按面补拍",
            "shot": "正面、侧面、背面各拍一张，包装边角完整入画；每张只拍一个面，别用一张斜角图代替。",
            "why": "缺口是“覆盖全部指定检查面”，少一个面就解不开。",
        },
    ],
}

# 跨规则通用：同一类事实，拍法是共通的
GLOBAL_SHOTS = [
    {"keys": ["证明", "有效期", "起止", "覆盖型号"],
     "title": "证明文件整页平铺",
     "shot": "把证明文件整页平铺拍全：文件编号、覆盖型号、有效期起止日都要在画面里，不裁边、不拍局部、避开反光。",
     "why": "这条要看几个字段是否齐全且互相自洽，缺一项就仍然读不出结论。"},
    {"keys": ["附签", "连接"],
     "title": "拍附签与包装的连接处",
     "shot": "附签和它所在的包装放进同一张画面：附签完整、连接处不被手指或阴影挡住，不要只拍附签。",
     "why": "规则只认同框可见的连接关系，单独附签照不算证据。"},
    {"keys": ["同一标签", "同标签", "型号", "材料编号", "批次号"],
     "title": "近景拍标签",
     "shot": "正对标签拍近景，相关字段要在同一张标签上同时清晰可读；标签四角不裁掉，避开反光和折痕。",
     "why": "字段必须在同一载体上才能互相关联，分两张拍会被当成两份材料。"},
    {"keys": ["检查面", "正面", "侧面", "背面", "页码"],
     "title": "按面补拍",
     "shot": "正面、侧面、背面（或页码页）各拍一张，边角完整入画；一张只拍一个面，别用斜角图代替。",
     "why": "缺口是“覆盖全部指定面/页”，少一个就解不开。"},
    {"keys": ["作废", "冲突"],
     "title": "多份材料一次拍全",
     "shot": "同型号的多份标签或证明放进同一张（或分别拍全并保留边缘），作废章、失效标记不要被遮挡。",
     "why": "有作废标记或两份都在有效期时，规则会优先判待定，得先让它看见全部材料。"},
]

# 证明类缺口的默认材料角色
CERT_HINTS = ("证明", "文件", "证书", "报告", "发票")


def _role_for(item: str, rule_id: str) -> str:
    return "certificate" if any(k in item for k in CERT_HINTS) else "package_photos"


def _pick(rule_id: str, item: str):
    # 按命中的关键词数量而不是列表顺序选：证明文件里也常出现“型号”，
    # 不能因此被“拍标签”抢走，拍法要跟着缺的事实走。
    best, score = None, 0
    for spec in SHOTS.get(rule_id, []):
        hit = sum(len(k) for k in spec["keys"] if k in item)
        if hit > score:
            best, score = spec, hit
    if best:
        return best
    for spec in GLOBAL_SHOTS:
        hit = sum(len(k) for k in spec["keys"] if k in item)
        if hit > score:
            best, score = spec, hit
    return best


def card_for(gap: dict, missing: dict, index: int) -> dict:
    """一条 gap 里的一个 missing 条目 → 一张补拍卡。"""
    rule_id = str(gap.get("rule_id") or "")
    ver = str(gap.get("rule_version") or "")
    body = gap.get("gap") or {}
    item = str((missing or {}).get("item") or "")
    supply = str((missing or {}).get("supply") or "")
    can_resolve = bool(body.get("can_resolve"))
    spec = _pick(rule_id, item)
    if spec:
        title, shot, why = spec["title"], spec["shot"], spec["why"]
    else:
        title = item or body.get("kind") or "补一份材料"
        # 兜底也要说人话：把“缺的事实”翻成“拍什么”，而不是复述“补一张清晰实拍”
        shot = f"补一张能直接看到「{item}」的照片：这一项要完整、清楚地在画面里，" \
               "不裁切、不遮挡、不靠后期补画；看不清就重拍一张近景。"
        why = str(body.get("rule_clause") or "系统在这条规则上还读不到结论所需的事实。")[:160]
    recheck = item == "证据核验未通过"
    retry = str(item).startswith("observation_gateway") or str(body.get("kind")) == "cannot_observe"
    if recheck:
        title = "证据核验没过，重跑核验"
        shot = "图已经收到了，这次是证据核验环节没过；点重跑让核验再走一遍，不用重拍。"
        why = "核验失败不等于材料缺项，先重试一次比让商家重拍更省事。"
        can_resolve = True
    if retry:
        title = "这条识图没跑通"
        shot = "不用补材料：先点重跑，系统会换一条链路再识一次；连着两次都失败，再补一张更清楚的图。"
        why = "上次是观察服务失败，不是材料缺项，所以这里不该让你重拍。"
        can_resolve = True
    action = "wait" if not can_resolve else ("retry" if (retry or recheck) else "upload")
    return {
        "id": f"{rule_id}-{index}",
        "action": action,
        "rule_id": rule_id,
        "rule_version": ver,
        "rule_key": f"{rule_id}@{ver}" if rule_id else "",
        "kind": body.get("kind") or "evidence_gap",
        "can_resolve": can_resolve,
        "item": item,
        "supply": supply,
        "title": title,
        "shot": shot,
        "why": why,
        "accept": ACCEPT,
        "role": _role_for(item, rule_id),
        "question": str(body.get("question") or ""),
    }


def cards(case: dict) -> list[dict]:
    """整件的补拍清单：按规则分组，去重，规则缺口单独标出来。"""
    gaps = []
    for run in reversed((case.get("runs") or [])):
        if run.get("gaps"):
            gaps = run["gaps"]
            break
    if not gaps:
        gaps = case.get("gaps") or []
    out, seen = [], set()
    for gap in gaps:
        if not isinstance(gap, dict):
            continue
        body = gap.get("gap") or {}
        missing = body.get("missing") or [{}]
        for m in missing:
            item = str((m or {}).get("item") or "").strip()
            key = (str(gap.get("rule_id") or ""), item)
            if key in seen:
                continue
            seen.add(key)
            out.append(card_for(gap, m or {}, len(out)))
    # 能补的排前面：先给商家能动手的
    return sorted(out, key=lambda c: (not c["can_resolve"], c["rule_id"], c["item"]))


if __name__ == "__main__":
    demo = {"rule_id": "B001", "rule_version": "3.1",
            "gap": {"kind": "evidence_gap", "can_resolve": True,
                    "missing": [{"item": "附签与包装的连接关系", "supply": "补拍连接处"}]}}
    print(card_for(demo, {"item": "附签与包装的连接关系"}, 0))
