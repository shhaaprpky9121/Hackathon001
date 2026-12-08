#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看板数据：只读真实产物，不生成任何结论。

数据源（缺一个就在 payload 里标 missing，页面显示空态，不假造）：
    output/runs/公开集64单元_deepseek-flash_预测.jsonl   64 单元实测预测（13 字段）
    O2_AI商品审核官_资料包/03_公开开发集/references/audit_gold.jsonl
    output/runs/公开集64单元_gaps.jsonl                  infer --gaps 侧车
    artifacts/engine/policy.json                        62 条规则标题

口径说明：
    - label 一致率是与参考答案逐条比对，不是业务准确率承诺；
    - 耗时来自实测 latency_ms，含识图调用；
    - gaps 侧车只覆盖 ambiguous/error，pass/reject 没有缺口记录。
"""
import json
import statistics
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRED = HERE / "output/runs/公开集64单元_deepseek-flash_预测.jsonl"
GOLD = HERE / "O2_AI商品审核官_资料包/03_公开开发集/references/audit_gold.jsonl"
GAPS = HERE / "output/runs/公开集64单元_gaps.jsonl"
POLICY = HERE / "artifacts/engine/policy.json"
RULES = HERE / "O2_AI商品审核官_资料包/04_最小对接样例/rules.jsonl"

_CACHE = {"key": None, "payload": None}


def _read_jsonl(path):
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _titles():
    """规则标题：优先 policy.json，缺 title 的条目回落到 rules.jsonl。"""
    exact, loose = {}, {}
    if POLICY.exists():
        try:
            data = json.loads(POLICY.read_text(encoding="utf-8"))
            for v in data.values():
                if not isinstance(v, dict):
                    continue
                rid, ver, title = v.get("rule_id"), str(v.get("rule_version")), v.get("title") or ""
                if title:
                    exact[(rid, ver)] = title
                    loose.setdefault(rid, title)
        except Exception:
            pass
    if RULES.exists():
        for row in _read_jsonl(RULES):
            rid, ver, title = row.get("rule_id"), str(row.get("version")), row.get("title") or ""
            if title and (rid, ver) not in exact:
                exact[(rid, ver)] = title
            if title:
                loose.setdefault(rid, title)
    return exact, loose


def _buckets(values):
    edges = [(0, 5000, "< 5s"), (5000, 10000, "5–10s"),
             (10000, 20000, "10–20s"), (20000, None, "≥ 20s")]
    out = []
    for lo, hi, label in edges:
        n = sum(1 for x in values if x >= lo and (hi is None or x < hi))
        out.append({"label": label, "count": n})
    return out


def _gap_items(rows):
    grouped = {}
    for row in rows:
        gap = row.get("gap") or {}
        for miss in gap.get("missing") or []:
            rule = (gap.get("rule") or "").split(" v")[0]  # 同一规则的不同版本合并计数
            key = (rule, miss.get("label") or miss.get("item") or "")
            slot = grouped.setdefault(key, {
                "rule": key[0], "item": key[1],
                "supply": miss.get("supply", ""),
                "can_resolve": bool(gap.get("can_resolve")),
                "kind": gap.get("kind", ""),
                "count": 0,
            })
            slot["count"] += 1
    return sorted(grouped.values(), key=lambda x: (-x["count"], x["rule"]))


def metrics():
    """返回一份可缓存的看板数据；文件没变就不重算。"""
    stamps = tuple((p.stat().st_mtime, p.stat().st_size) if p.exists() else None
                   for p in (PRED, GOLD, GAPS, POLICY))
    cache_key = (stamps, PRED.exists())
    if _CACHE["key"] == cache_key and _CACHE["payload"]:
        return _CACHE["payload"]

    rows = _read_jsonl(PRED)
    gold = {r["audit_unit_id"]: r for r in _read_jsonl(GOLD)}
    gaps = _read_jsonl(GAPS)
    titles, loose_titles = _titles()

    labels = Counter(str(r.get("label")) for r in rows)
    apps = Counter(str(r.get("applicability")) for r in rows)
    lat = [float(r["latency_ms"]) for r in rows if r.get("latency_ms")]

    compared = [r for r in rows if r["audit_unit_id"] in gold]
    label_hit = sum(1 for r in compared if r.get("label") == gold[r["audit_unit_id"]].get("label"))
    app_hit = sum(1 for r in compared
                  if r.get("applicability") == gold[r["audit_unit_id"]].get("applicability"))

    rules = Counter()
    per_rule = {}
    for r in rows:
        rid = str(r.get("rule_id") or "?")
        rules[rid] += 1
        slot = per_rule.setdefault(rid, {"rule_id": rid, "title": titles.get(
            (rid, str(r.get("rule_version"))), "") or loose_titles.get(rid, ""),
            "total": 0, "reject": 0, "pass": 0, "ambiguous": 0})
        slot["total"] += 1
        key = str(r.get("label"))
        if key in ("reject", "pass", "ambiguous"):
            slot[key] += 1

    gaps_by_unit = {r.get("audit_unit_id"): r for r in gaps}
    units = []
    for r in rows:
        uid = r.get("audit_unit_id")
        g = gaps_by_unit.get(uid) or {}
        miss = [{"item": m.get("label") or m.get("item"), "supply": m.get("supply")}
                for m in (g.get("gap") or {}).get("missing") or []]
        units.append({
            "id": uid,
            "label": r.get("label"),
            "applicability": r.get("applicability"),
            "rule": r.get("rule_id"),
            "rule_version": r.get("rule_version"),
            "reason_code": r.get("reason_code"),
            "reason": r.get("reason"),
            "gold_label": (gold.get(uid) or {}).get("label"),
            "gaps": miss,
        })

    errors = sum(1 for r in rows if r.get("execution_status") != "completed")
    source = {
        "predictions": str(PRED.relative_to(HERE)) if PRED.exists() else None,
        "gold": "audit_gold.jsonl" if gold else None,
        "gaps": str(GAPS.relative_to(HERE)) if GAPS.exists() else None,
        "model": "deepseek-flash",
        "measured_at": (time.strftime("%Y-%m-%d %H:%M", time.localtime(PRED.stat().st_mtime))
                        if PRED.exists() else None),
        "units": len(rows),
        "demo_batch": True,
    }

    payload = {
        "ok": bool(rows),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "total": len(rows),
        "labels": {k: labels.get(k, 0) for k in ("pass", "reject", "ambiguous", "null")},
        "applicability": {k: apps.get(k, 0) for k in ("applicable", "not_applicable", "unknown", "null")},
        "accuracy": {"n": len(compared), "label": label_hit, "applicability": app_hit},
        "errors": errors,
        "latency": {
            "n": len(lat),
            "p50": round(statistics.median(lat)) if lat else None,
            "p90": round(sorted(lat)[min(len(lat) - 1, int(len(lat) * 0.9))]) if lat else None,
            "max": round(max(lat)) if lat else None,
            "buckets": _buckets(lat),
        },
        "units": sorted(units, key=lambda u: (str(u.get("rule")), str(u.get("label")))),
        "reasons": [{"code": code, "count": n} for code, n in
                    Counter(str(r.get("reason_code")) for r in rows).most_common()],
        "rules": sorted(per_rule.values(), key=lambda x: (-x["total"], x["rule_id"])),
        "gaps": {
            "evidence": sum(1 for r in gaps if (r.get("gap") or {}).get("kind") == "evidence_gap"),
            "rule": sum(1 for r in gaps if (r.get("gap") or {}).get("kind") == "rule_gap"),
            "records": len(gaps),
            "items": _gap_items(gaps),
        },
    }
    _CACHE["key"], _CACHE["payload"] = cache_key, payload
    return payload


if __name__ == "__main__":
    print(json.dumps(metrics(), ensure_ascii=False, indent=2)[:2000])
