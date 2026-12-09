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


def _model_label(pred):
    """把跑测文件名翻成人话：看板上「模型」那一栏不该是文件名。"""
    stem = pred.stem
    if "deepseek" in stem:
        return "deepseek-flash"
    if "重建" in stem:
        return "网关跑测（重建）"
    if "回放" in stem:
        return "观察缓存回放"
    return stem.replace("公开集64单元_", "").strip("_") or "未知"


def resolve_pred():
    """公开集基线取 output/runs 里最新的一轮，别钉死在 12-07 那份旧跑测。

    钉死的后果是看板一直显示上一代的模型和日期（deepseek-flash · 12-07），
    与仓库里 12-08 重建后的 64/64 对不上，看板数字没法说服人。
    """
    candidates = [p for p in HERE.glob("output/runs/公开集64单元*.jsonl")
                  if p.is_file() and sum(1 for line in p.read_text(encoding="utf-8").splitlines()
                                         if line.strip()) >= 60]
    if not candidates:
        return PRED
    return max(candidates, key=lambda p: p.stat().st_mtime)

_CACHE = {"key": None, "payload": None}

try:
    import case_store as _case_store     # 实时件；单独跑 dashboard 时缺了也不影响基线
except Exception:                        # noqa: BLE001
    _case_store = None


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


def _cases_stamp():
    """实时件有变化就重算：目录数 + 最新 case.json 的 mtime，够用且不扫内容。"""
    if _case_store is None:
        return None
    home = getattr(_case_store, "CASES", None)
    if home is None or not home.is_dir():
        return (0, 0)
    dirs = [d for d in home.iterdir() if d.is_dir()]
    newest = max((d.stat().st_mtime for d in dirs), default=0)
    return (len(dirs), newest)


def _live_rows(limit=200):
    """把每件的最新一次 run 拆成"每条规则一行"，与基线同形，才能复用同一套图。"""
    if _case_store is None:
        return []
    rows = []
    for item in _case_store.list_cases(limit=limit):
        try:
            case, _home = _case_store.load(item["case_id"])
        except KeyError:
            continue
        run = case.get("latest") or {}
        verdicts = run.get("verdicts") or {}
        gaps_by_rule = {}
        for gap in case.get("gaps") or []:
            rid = gap.get("rule_id") or str(gap.get("rule") or "").split("@")[0]
            gaps_by_rule.setdefault(rid, []).append(gap)
        per_ms = (run.get("ms") or 0) / max(1, len(verdicts))
        tokens_est = ((run.get("usage") or {}).get("tokens") or 0) / max(1, len(verdicts))
        for key, verdict in verdicts.items():
            rid, _, version = key.partition("@")
            pack = gaps_by_rule.get(rid) or []
            missing, kind, can_resolve = [], None, False
            for record in pack:
                inner = record.get("gap") or record
                missing.extend(inner.get("missing") or [])
                kind = inner.get("kind") or kind
                can_resolve = can_resolve or bool(inner.get("can_resolve"))
            rows.append({
                "case_id": case["case_id"], "rule_id": rid, "rule_version": version,
                "label": verdict.get("label"), "applicability": verdict.get("applicability"),
                "reason_code": verdict.get("reason_code"), "reason": verdict.get("reason"),
                "latency_ms": per_ms, "tokens_est": round(tokens_est), "ts": run.get("at"),
                "gap": ({"kind": kind, "missing": missing, "can_resolve": can_resolve}
                        if missing else None),
                "gaps": [{"item": m.get("label") or m.get("item"), "supply": m.get("supply")}
                         for m in missing],
                "kind": "single",
            })
    return rows


def _live_payload(rows):
    """实时段：口径与基线同形，但不含参考答案，所以 accuracy 恒为空。"""
    labels = Counter(str(r.get("label")) for r in rows)
    apps = Counter(str(r.get("applicability")) for r in rows)
    lat = [float(r.get("latency_ms") or r.get("server_ms") or 0) for r in rows]
    lat = [x for x in lat if x > 0]

    per_rule, reasons = {}, Counter()
    for r in rows:
        rid = str(r.get("rule_id") or "?")
        slot = per_rule.setdefault(rid, {"rule_id": rid, "title": r.get("title") or "",
                                         "total": 0, "reject": 0, "pass": 0, "ambiguous": 0,
                                         "tokens_est": 0})
        slot["total"] += 1
        key = str(r.get("label"))
        if key in ("reject", "pass", "ambiguous"):
            slot[key] += 1
        slot["tokens_est"] += int(r.get("tokens_est") or 0)
        reasons[str(r.get("reason_code") or "?")] += 1

    gap_rows = [r for r in rows if (r.get("gap") or {}).get("missing")]
    units = [{
        "id": r.get("case_id"), "label": r.get("label"),
        "applicability": r.get("applicability"), "rule": r.get("rule_id"),
        "rule_version": r.get("rule_version"), "reason_code": r.get("reason_code"),
        "reason": r.get("reason"), "gold_label": None,
        "gaps": [{"item": m.get("label") or m.get("item"), "supply": m.get("supply")}
                 for m in ((r.get("gap") or {}).get("missing") or [])],
        "ts": r.get("ts"), "kind": r.get("kind") or "single",
    } for r in rows]

    # rows 是「规则×件」的扁平行，一件几十条；件数要按 case_id 去重，
    # 否则页面上会出现「263 条判定 · 263 件」这种把规则条数当成件数的读数。
    cases = len({str(r.get("case_id") or r.get("audit_unit_id") or "") for r in rows})
    return {
        "ok": bool(rows),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": {
            "live": True, "cases": cases,
            "measured_at": (rows[0].get("ts") if rows else None),
            "model": "本机审核（缓存/在线混合）",
            "units": cases, "demo_batch": False, "usage_estimated": True,
        },
        "cases": cases,
        "total": len(rows),
        "labels": {k: labels.get(k, 0) for k in ("pass", "reject", "ambiguous", "null")},
        "applicability": {k: apps.get(k, 0) for k in ("applicable", "not_applicable", "unknown", "null")},
        "accuracy": {"n": 0, "label": 0, "applicability": 0, "no_gold": True},
        "errors": sum(1 for r in rows if r.get("label") in (None, "null")),
        "latency": {
            "n": len(lat),
            "p50": round(statistics.median(lat)) if lat else None,
            "p90": round(sorted(lat)[min(len(lat) - 1, int(len(lat) * 0.9))]) if lat else None,
            "max": round(max(lat)) if lat else None,
            "buckets": _buckets(lat),
        },
        "units": sorted(units, key=lambda u: str(u.get("ts") or ""), reverse=True),
        "reasons": [{"code": c, "count": n} for c, n in reasons.most_common()],
        "rules": sorted(per_rule.values(), key=lambda x: (-x["total"], x["rule_id"])),
        "gaps": {
            "evidence": sum(1 for r in gap_rows if (r.get("gap") or {}).get("kind") == "evidence_gap"),
            "rule": sum(1 for r in gap_rows if (r.get("gap") or {}).get("kind") == "rule_gap"),
            "records": len(gap_rows), "items": _gap_items(gap_rows),
        },
    }


def metrics():
    """返回一份可缓存的看板数据；文件没变就不重算。"""
    pred = resolve_pred()
    stamps = tuple((p.stat().st_mtime, p.stat().st_size) if p.exists() else None
                   for p in (pred, GOLD, GAPS, POLICY))
    live_stamp = _cases_stamp()
    cache_key = (stamps, pred.exists(), live_stamp)
    if _CACHE["key"] == cache_key and _CACHE["payload"]:
        return _CACHE["payload"]

    rows = _read_jsonl(pred)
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
    # 模型名从文件名取，不再硬写 deepseek-flash：换了网关或换成回放重建，
    # 看板要跟着变，否则评委看到的永远是上一代跑测。
    source = {
        "predictions": str(pred.relative_to(HERE)) if pred.exists() else None,
        "gold": "audit_gold.jsonl" if gold else None,
        "gaps": str(GAPS.relative_to(HERE)) if GAPS.exists() else None,
        "model": _model_label(pred),
        "measured_at": (time.strftime("%Y-%m-%d %H:%M", time.localtime(pred.stat().st_mtime))
                        if pred.exists() else None),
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
    if _case_store is not None:
        try:
            live_rows = _live_rows()
            payload["live"] = _live_payload(live_rows)
            payload["live"]["cases"] = len({r.get("case_id") for r in live_rows})
            if _case_store is not None:
                try:
                    payload["live"]["case_stats"] = _case_store.stats()
                except Exception:
                    pass
        except Exception as error:       # 实时段坏了不能拖垮基线看板
            payload["live"] = {"ok": False, "error": str(error)[:200]}

    _CACHE["key"], _CACHE["payload"] = cache_key, payload
    return payload


if __name__ == "__main__":
    print(json.dumps(metrics(), ensure_ascii=False, indent=2)[:2000])
