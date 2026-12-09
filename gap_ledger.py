#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缺口账本：把散在各件 case 里的 gap 聚成"平台看规则、商家看待补"的两张表。

只做聚合与导出，不改任何判定：
- 平台侧：按规则排"最难判"（unknown/ambiguous/规则缺口加权），用来决定先补哪条口径；
- 商家侧：按件列出补什么、补了能不能解开（can_resolve）；
- 导出：生成 iterate 的输入草稿，阈值与措辞一律留空，等人确认。
"""
import json
import time
from pathlib import Path

import case_store

ROOT = Path(__file__).resolve().parent


def _case_gaps(case):
    """一次 run 的 gap 可能是按规则给的，也可能挂在 case.gaps 上，统一成 {rule: [miss]}。"""
    groups = {}
    for record in case.get("gaps") or []:
        inner = record.get("gap") or record
        rid = (record.get("rule_id")
               or str(inner.get("rule") or "").split(" v")[0].split("@")[0])
        if not rid:
            continue
        slot = groups.setdefault(rid, {"label": record.get("label"), "gaps": []})
        slot["gaps"].append(inner)
    return groups


def aggregate(role="platform", limit=2000, owner=None, channel=None, include_test=True):
    # 商家侧只统计自己的件：owner 精确匹配 + 排掉测试件
    if role == "merchant" and not channel:
        channel = "merchant"
    cases = case_store.list_cases(limit=limit, owner=owner, channel=channel,
                                  include_test=include_test)
    rules, merchant, total_gap = {}, [], 0
    for item in cases:
        try:
            case, _home = case_store.load(item["case_id"])
        except KeyError:
            continue
        latest = case.get("latest") or {}
        verdicts = latest.get("verdicts") or {}
        groups = _case_gaps(case)
        if not groups:
            continue
        total_gap += 1
        flat = []
        for rid, pack in groups.items():
            gaps = pack["gaps"]
            slot = rules.setdefault(rid, {
                "rule_id": rid, "title": "", "cases": 0, "ambiguous": 0, "unknown": 0,
                "evidence_gap": 0, "rule_gap": 0, "cannot_observe": 0, "items": {},
            })
            slot["cases"] += 1
            verdict = verdicts.get(next((k for k in verdicts if k.split("@")[0] == rid), ""), {})
            if pack.get("label") == "ambiguous" or verdict.get("label") == "ambiguous":
                slot["ambiguous"] += 1
            if verdict.get("applicability") == "unknown":
                slot["unknown"] += 1
            for gap in gaps:
                kind = gap.get("kind") or ""
                if kind in ("evidence_gap", "rule_gap"):
                    slot[kind] += 1
                elif kind == "cannot_observe":
                    # 识图没跑通（额度/超时）不是商家要补的材料：单列计数，不进待补清单
                    slot["cannot_observe"] += 1
                    continue
                for miss in gap.get("missing") or []:
                    name = miss.get("label") or miss.get("item") or ""
                    entry = slot["items"].setdefault(name, {
                        "item": name, "supply": miss.get("supply") or "",
                        "count": 0, "kind": kind,
                        "can_resolve": bool(gap.get("can_resolve")),
                    })
                    entry["count"] += 1
                    flat.append({"item": name, "supply": miss.get("supply") or "",
                                 "kind": kind, "can_resolve": bool(gap.get("can_resolve"))})
        merchant.append({
            "case_id": case["case_id"], "created_at": case.get("created_at"),
            "status": case.get("status"), "declaration": case.get("declaration") or {},
            "items": flat,
            "resolvable": sum(1 for x in flat if x["can_resolve"]),
            "blocked": sum(1 for x in flat if not x["can_resolve"]),
        })

    hardest = []
    for slot in rules.values():
        items = sorted(slot.pop("items").values(), key=lambda x: -x["count"])
        slot["items"] = items[:6]
        slot["hard_score"] = slot["unknown"] + slot["ambiguous"] + slot["rule_gap"]
        hardest.append(slot)
    hardest.sort(key=lambda x: (-x["hard_score"], -x["cases"], x["rule_id"]))

    return {
        "ok": True,
        "role": role,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cases": len(cases),
        "cases_with_gap": total_gap,
        "summary": {
            "evidence": sum(x["evidence_gap"] for x in hardest),
            "rule": sum(x["rule_gap"] for x in hardest),
            "cannot_observe": sum(x["cannot_observe"] for x in hardest),
        },
        "hardest": hardest[:10],
        "merchant": sorted(merchant, key=lambda x: str(x.get("created_at")), reverse=True)[:60],
    }


def export_feedback():
    """iterate 输入草稿：只写现象与方向，不给阈值、不改规则原文。"""
    ledger = aggregate("platform")
    items = []
    for rule in ledger["hardest"]:
        for miss in rule["items"]:
            items.append({
                "rule_id": rule["rule_id"],
                "rule_version": None,
                "kind": "rule_gap" if miss.get("kind") == "rule_gap" else "evidence_gap",
                "missing_item": miss["item"],
                "seen_in_cases": miss["count"],
                "supply_hint": miss.get("supply") or "",
                "suggested_action": "",
                "threshold": None,
                "note": "阈值与措辞留空：由规则负责人确认后写入，不让模型自补。",
            })
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "source": "cases/ 本机实时件",
        "cases": ledger["cases"],
        "items": items,
    }
    out_dir = ROOT / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / ("iterate_feedback_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path, len(items)
