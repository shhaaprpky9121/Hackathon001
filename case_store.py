# -*- coding: utf-8 -*-
"""审核件（Case）：一次商家提交流程的持久业务对象。

    POST /api/cases            建件（申报信息 + 材料），材料落盘，不随进程消失
    POST /api/cases/<id>/audit 跑一次审核（可指定规则，也可按申报条件路由全部适用规则）
    POST /api/cases/<id>/rerun 补证后只重跑受影响的规则
    GET  /api/cases            列表与过滤
    GET  /api/cases/<id>       详情：每次 run 的结论、缺口、用量、材料指纹
    GET  /api/cases/stats      看板用的实时聚合

设计约束（与评测协议不冲突）：
- case.json 只存业务过程与结论快照，不参与五命令算分；
- 每次 run 另存 prediction 行，事后可复核“当时用的是哪版产物”；
- 材料按 sha256 记指纹，重传同图能识别出来，也能证明“这条结论基于这几张图”。
"""
import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CASES = Path(os.environ.get("O2_CASES_DIR") or (ROOT / "cases"))

STATUS = ("submitted", "audited", "needs_evidence", "closed")
OPEN_STATUS = ("submitted", "audited", "needs_evidence")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _atomic_write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _next_id():
    """C-YYYYMMDD-NNNN：便于人读、排序，也便于按日聚合。"""
    day = time.strftime("%Y%m%d")
    seq = 0
    CASES.mkdir(parents=True, exist_ok=True)
    for _ in range(200):
        seq += 1
        candidate = f"C-{day}-{seq:04d}"
        if not (CASES / candidate).exists():
            return candidate
    return f"C-{day}-{uuid.uuid4().hex[:6]}"


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def new_case(declaration=None, review_date=None, materials=None, source="merchant",
             owner="", channel=None):
    """建件：材料写进 assets/，返回 case 对象与目录。

    materials_meta: [{material_id, role, page_index, media_type, bytes(base64)}]
    """
    import base64

    materials = materials or []
    if not materials:
        raise ValueError("没有材料")
    case_id = _next_id()
    home = CASES / case_id
    (home / "assets").mkdir(parents=True)
    (home / "runs").mkdir(parents=True)
    saved = []
    for i, m in enumerate(materials, 1):
        data = base64.b64decode(m.get("bytes") or "")
        if not data:
            raise ValueError("材料缺少字节内容")
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(
            (m.get("media_type") or "image/png").split(";")[0], ".png")
        mid = m.get("id") or f"m{i}"
        name = f"{mid}{ext}"
        (home / "assets" / name).write_bytes(data)
        saved.append({"material_id": mid, "role": m.get("role") or "package_photos",
                      "page_index": int(m.get("page_index") or 1),
                      "media_type": (m.get("media_type") or "image/png").split(";")[0],
                      "file": f"assets/{name}", "sha256": _sha(data), "bytes": len(data)})
    case = {
        "case_id": case_id,
        "created_at": _now(),
        "updated_at": _now(),
        "source": source,
        # channel: merchant（商家真提交）/ platform（平台抽检）/ test（演示与回归数据）
        "channel": channel or ("test" if source in ("test", "demo", "public") else "merchant"),
        "owner": owner or "",
        "status": "submitted",
        "declaration": declaration or {},
        "review_date": review_date,
        "materials": saved,
        "runs": [],
        "latest": None,
        "gaps": [],
        "cost": {"calls": 0, "tokens": 0, "ms": 0},
        "history": [{"at": _now(), "event": "created", "detail": f"材料 {len(saved)} 份"}],
    }
    _atomic_write(home / "case.json", case)
    return case


def append_materials(case_id, materials):
    """补证：只传新图也能挂到同一张审核件上，不必再抄一遍全套材料。"""
    import base64

    case, home = load(case_id)
    known = {m["sha256"] for m in case["materials"]}
    added = []
    for i, m in enumerate(materials, 1):
        data = base64.b64decode(m.get("bytes") or "")
        if not data:
            continue
        digest = _sha(data)
        if digest in known:
            continue
        mid = m.get("id") or f"m{len(case['materials']) + i}"
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(
            (m.get("media_type") or "image/png").split(";")[0], ".png")
        name = f"{mid}{ext}"
        (home / "assets" / name).write_bytes(data)
        meta = {"material_id": mid, "role": m.get("role") or "package_photos",
                "page_index": int(m.get("page_index") or 1),
                "media_type": (m.get("media_type") or "image/png").split(";")[0],
                "file": f"assets/{name}", "sha256": digest, "bytes": len(data)}
        case["materials"].append(meta)
        known.add(digest)
        added.append(meta)
    if added:
        case.setdefault("history", []).append(
            {"at": _now(), "event": "materials_added", "detail": f"补传 {len(added)} 份材料"})
        save(case, home)
    return added


def load(case_id):
    home = CASES / case_id
    path = home / "case.json"
    if not path.is_file():
        raise KeyError(f"没有该审核件：{case_id}")
    return json.loads(path.read_text(encoding="utf-8")), home


def save(case, home):
    case["updated_at"] = _now()
    _atomic_write(home / "case.json", case)


def add_run(case_id, run_id, rows, per_rule, gaps, observe_mode, ms, usage=None):
    """记一次审核：结论快照 + 缺口 + 用量，并推导 case 状态。"""
    case, home = load(case_id)
    run_dir = home / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "prediction.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    if gaps:
        (run_dir / "gaps.jsonl").write_text(
            "".join(json.dumps(g, ensure_ascii=False) + "\n" for g in gaps), encoding="utf-8")
    verdicts = {}
    for key, row in per_rule.items():
        verdicts[key] = {k: row.get(k) for k in
                         ("label", "applicability", "reason_code", "reason",
                          "evidence", "artifact_version", "trace_id", "latency_ms")}
    run = {"run_id": run_id, "at": _now(), "rules": sorted(per_rule),
           "verdicts": verdicts, "gaps": gaps or [],
           "observe_mode": observe_mode, "ms": ms,
           "usage": usage or {}, "artifact_version": rows[0].get("artifact_version") if rows else None}
    case["runs"].append(run)
    case["latest"] = run
    case["gaps"] = gaps or []
    case["status"] = "needs_evidence" if gaps else (
        "closed" if verdicts and all(v.get("label") in ("pass", "reject") for v in verdicts.values())
        else "audited")
    calls = int((usage or {}).get("calls") or 0)
    tokens = int((usage or {}).get("tokens") or 0)
    case["cost"]["calls"] += calls
    case["cost"]["tokens"] += tokens
    case["cost"]["ms"] += int(ms or 0)
    case.setdefault("history", []).append(
        {"at": _now(), "event": "audited", "detail": f"{len(per_rule)} 条规则 · "
                                                     f"{sum(1 for v in verdicts.values() if v.get('label') == 'pass')} pass / "
                                                     f"{sum(1 for v in verdicts.values() if v.get('label') == 'reject')} reject / "
                                                     f"{sum(1 for v in verdicts.values() if v.get('label') == 'ambiguous')} ambiguous"})
    save(case, home)
    return case


def list_cases(status=None, rule=None, day=None, limit=200, owner=None, channel=None,
               include_test=True):
    """按归属与渠道过滤：商家只看自己的件，平台看全量，测试件可单独开关。"""
    items = []
    if not CASES.is_dir():
        return []
    for d in sorted(CASES.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        try:
            case = json.loads((d / "case.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if status and case.get("status") != status:
            continue
        if rule and rule not in (case.get("latest") or {}).get("rules", []):
            continue
        if day and not str(case.get("created_at", "")).startswith(day):
            continue
        case_channel = case.get("channel") or ("test" if case.get("source") in
                                               ("test", "demo", "public") else "merchant")
        if owner and case.get("owner") != owner:
            continue
        if channel and case_channel != channel:
            continue
        if not include_test and case_channel == "test":
            continue
        latest = case.get("latest") or {}
        items.append({
            "case_id": case["case_id"], "created_at": case.get("created_at"),
            "updated_at": case.get("updated_at"), "status": case.get("status"),
            "declaration": case.get("declaration") or {},
            "materials": len(case.get("materials") or []),
            "rules": latest.get("rules") or [],
            "verdicts": {k: v.get("label") for k, v in (latest.get("verdicts") or {}).items()},
            "gaps": len(case.get("gaps") or []),
            "cost": case.get("cost") or {},
            "owner": case.get("owner") or "",
            "channel": case_channel,
            "source": case.get("source") or "",
        })
        if len(items) >= limit:
            break
    return items


def flat_rows():
    """把每张审核件的“最近一次判定”摊平成看板能吃的行，口径与公开集复盘一致。"""
    rows = []
    for summary in list_cases(limit=2000):
        try:
            case, _home = load(summary["case_id"])
        except KeyError:
            continue
        run = case.get("latest") or {}
        gap_by_key = {}
        for gap in case.get("gaps") or []:
            key = "%s@%s" % (gap.get("rule_id"), gap.get("rule_version"))
            gap_by_key[key] = gap.get("gap")
        for key, verdict in (run.get("verdicts") or {}).items():
            rule_id, _, version = key.partition("@")
            rows.append({
                "case_id": case["case_id"],
                "rule_id": rule_id,
                "rule_version": version,
                "label": verdict.get("label"),
                "applicability": verdict.get("applicability"),
                "reason_code": verdict.get("reason_code"),
                "reason": verdict.get("reason"),
                "latency_ms": verdict.get("latency_ms") or run.get("ms") or 0,
                "ts": run.get("at"),
                "gap": gap_by_key.get(key),
                "kind": "case",
            })
    return rows


def stats(today=None):
    """看板用的实时聚合：流水、判定分布、缺口热点、按规则的花费。"""
    from collections import Counter, defaultdict

    today = today or time.strftime("%Y-%m-%d")
    cases = list_cases(limit=2000)
    by_status = Counter(c.get("status") for c in cases)
    verdicts = Counter()
    per_rule = defaultdict(lambda: {"runs": 0, "pass": 0, "reject": 0, "ambiguous": 0,
                                    "gap": 0, "ms": 0, "tokens": 0})
    gap_items = []
    today_cases = [c for c in cases if str(c.get("created_at", "")).startswith(today)]
    for c in cases:
        for key, label in (c.get("verdicts") or {}).items():
            verdicts[label or "error"] += 1
            r = per_rule[key]
            r["runs"] += 1
            r[label or "error"] = r.get(label or "error", 0) + 1
        try:
            case, _home = load(c["case_id"])
        except KeyError:
            continue
        for g in case.get("gaps") or []:
            rid = g.get("rule_id") or g.get("rule")
            gap_items.append({"case_id": case["case_id"], "rule": rid,
                              "kind": g.get("kind"), "missing": g.get("missing") or []})
            if rid:
                per_rule[rid]["gap"] += 1
    return {
        "date": today,
        "cases": len(cases), "today_cases": len(today_cases),
        "by_status": dict(by_status),
        "verdicts": dict(verdicts),
        "gaps": {"total": len(gap_items), "top": Counter(
            g["rule"] for g in gap_items if g.get("rule")).most_common(6), "items": gap_items[-12:]},
        "per_rule": {k: v for k, v in sorted(per_rule.items(),
                                             key=lambda kv: -kv[1]["runs"])[:12]},
        "cost": {"calls": sum(c["cost"].get("calls") or 0 for c in cases),
                 "tokens": sum(c["cost"].get("tokens") or 0 for c in cases),
                 "ms": sum(c["cost"].get("ms") or 0 for c in cases)},
    }


def detail(case_id):
    case, home = load(case_id)
    materials = []
    for m in case.get("materials") or []:
        materials.append({**m, "exists": (home / m["file"]).is_file()})
    return {**case, "materials": materials}


def run_dir(case_id, run_id):
    home = CASES / case_id
    d = home / "runs" / run_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def link_assets(case_id, workdir):
    """把持久材料挂进本次运行目录，infer 用相对路径读。

    优先硬链接（同盘、零拷贝），不支持就复制；都不行才报错。
    """
    case, home = load(case_id)
    dst = Path(workdir) / "assets"
    dst.mkdir(parents=True, exist_ok=True)
    for m in case["materials"]:
        src = home / m["file"]
        target = dst / Path(m["file"]).name
        if target.exists():
            continue
        try:
            os.link(src, target)
        except OSError:
            shutil.copy2(src, target)
    return case


def close_case(case_id, note=None):
    """商家点结案：状态落库，不是只在页面上灰掉。"""
    case, home = load(case_id)
    case["status"] = "closed"
    case["closed_at"] = _now()
    case.setdefault("history", []).append(
        {"at": case["closed_at"], "event": "closed", "detail": note or "商家结案"})
    save(case, home)
    return case


def reopen_case(case_id, note=None):
    """重新打开：按手上还有没有未解缺口，回到 needs_evidence / audited。"""
    case, home = load(case_id)
    case["status"] = "needs_evidence" if case.get("gaps") else "audited"
    case.pop("closed_at", None)
    case.setdefault("history", []).append(
        {"at": _now(), "event": "reopened", "detail": note or "商家重新打开"})
    save(case, home)
    return case
