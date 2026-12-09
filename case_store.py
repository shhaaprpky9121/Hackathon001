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
             owner="", channel=None, shop_id="", shop_name="", group_id="", group_name=""):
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
        # 店铺 / 品类分组：件到底是谁、在哪个项目下交的，看板要按这个归集
        "shop_id": shop_id or "",
        "shop_name": shop_name or "",
        "group_id": group_id or "",
        "group_name": group_name or "",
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
    used_ids = {m["material_id"] for m in case["materials"]}
    added = []
    for i, m in enumerate(materials, 1):
        data = base64.b64decode(m.get("bytes") or "")
        if not data:
            continue
        digest = _sha(data)
        if digest in known:
            continue
        mid = m.get("id") or f"m{len(case['materials']) + i}"
        if mid in used_ids:
            mid = "m" + uuid.uuid4().hex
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
        used_ids.add(mid)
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


def add_run(case_id, run_id, rows, per_rule, gaps, observe_mode, ms, usage=None,
            *, coverage=None, routed=None, self_check=None):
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
                         ("label", "applicability", "execution_status", "error_code", "reason_code", "reason",
                          "evidence", "artifact_version", "trace_id", "latency_ms")}
    run = {"run_id": run_id, "at": _now(), "rules": sorted(per_rule),
           "verdicts": verdicts, "gaps": gaps or [],
           "observe_mode": observe_mode, "ms": ms,
           "usage": usage or {}, "artifact_version": rows[0].get("artifact_version") if rows else None,
           "coverage": coverage, "routed": routed or [], "self_check": self_check or {}}
    case["runs"].append(run)
    case["latest"] = run
    case["gaps"] = gaps or []
    case["status"] = "needs_evidence" if gaps else "audited"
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
        # 一次判定写到一半、或某条规则没有 verdict 时，这里拿到 None；
        # 直接 .get 会把整张件列表打成 500，看板首屏就变成「待补证 undefined」。
        verdict_map = reviewed_verdicts(case, latest)
        items.append({
            "case_id": case["case_id"], "created_at": case.get("created_at"),
            "updated_at": case.get("updated_at"), "status": case.get("status"),
            "declaration": case.get("declaration") or {},
            "shop_id": case.get("shop_id") or "",
            "shop_name": case.get("shop_name") or "",
            "group_id": case.get("group_id") or "",
            "group_name": case.get("group_name") or "",
            "materials": len(case.get("materials") or []),
            "rules": latest.get("rules") or [],
            "verdicts": {k: (v or {}).get("verdict", (v or {}).get("label")) if isinstance(v, dict) else v
                         for k, v in verdict_map.items()},
            # 逐条判定明细：看板要分开数「适用性审核」与「审核结论」，
            # 也要把 execution_status=error 的条目按执行错误计入
            "verdict_detail": {k: {f: (v or {}).get(f) for f in
                                   ("label", "applicability", "execution_status", "error_code",
                                    "reason_code", "reason")}
                               for k, v in (latest.get("verdicts") or {}).items()},
            "run_at": latest.get("at") or case.get("updated_at") or case.get("created_at"),
            "coverage": latest.get("coverage"),
            "review_count": len(reviews_for_run(case, latest)),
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


def _case_channel(case):
    return case.get("channel") or ("test" if case.get("source") in
                                   ("test", "demo", "public") else "merchant")


def _labelled_count(run):
    vv = (run or {}).get("verdicts") or {}
    return sum(1 for v in vv.values() if v.get("label") in ("pass", "reject", "ambiguous"))


def effective_run(case):
    """取最近一次真的给出过结论的 run。

    最新一轮整批失败（模型欠费、超时）时退回上一轮，别让人对着 12 条"无结论"复核。
    返回 (run, 是否为回退)。
    """
    latest = case.get("latest") or {}
    if _labelled_count(latest) > 0:
        return latest, False
    for run in reversed(case.get("runs") or []):
        if _labelled_count(run) > 0:
            return run, True
    return latest, False


def reviews_for_run(case, run):
    return {r["rule_key"]: r for r in case.get("reviews", [])
            if r.get("rule_key") in (run.get("verdicts") or {})
            and r.get("verdict") in ("pass", "reject", "ambiguous")
            and (r.get("run_id") == run.get("run_id") if r.get("run_id")
                 else r.get("at", "") >= run.get("at", ""))}


def reviewed_verdicts(case, run):
    reviews = reviews_for_run(case, run)
    return {key: {**value, **({"verdict": reviews[key]["verdict"]} if key in reviews else {})}
            for key, value in (run.get("verdicts") or {}).items()}


def add_review(case_id, payload):
    """记一条人工复核：改判值、理由、复核人与时间，全挂在件上。"""
    case, home = load(case_id)
    run, fallback = effective_run(case)
    rule_key = str(payload.get("rule_key") or "")[:80]
    model = (run.get("verdicts") or {}).get(rule_key)
    if payload.get("run_id") and payload["run_id"] != run.get("run_id"):
        raise ValueError("审核已更新，请重新打开这件再复核")
    if not model or model.get("label") is None:
        raise ValueError("该规则尚无可复核的结论")
    item = {
        "at": _now(),
        "reviewer": str(payload.get("reviewer") or "platform")[:40],
        "rule_key": rule_key,
        "run_id": run.get("run_id"),
        "model_label": model.get("label"),
        "verdict": payload.get("verdict"),
        "note": str(payload.get("note") or "")[:400],
    }
    if item["verdict"] not in ("pass", "reject", "ambiguous", "close", "reopen"):
        raise ValueError("verdict 只能是 pass / reject / ambiguous / close / reopen")
    case.setdefault("reviews", []).append(item)
    # 整件被人工看过一遍就标 reviewed；不足以覆盖时保持原状态
    model_keys = set(run.get("verdicts") or {})
    if not fallback and case.get("status") != "closed" and model_keys.issubset(reviews_for_run(case, run)):
        case["status"] = "reviewed"
    save(case, home)
    return case


def review_queue(owner=None, channel=None, include_test=True):
    """待复核队列：按风险排序，先看模型自己都不确定的件。"""
    items = []
    if not CASES.is_dir():
        return items
    for d in sorted(CASES.iterdir(), reverse=True):
        f = d / "case.json"
        if not f.is_file():
            continue
        try:
            case = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        ch = _case_channel(case)
        if owner and case.get("owner") != owner:
            continue
        if channel and ch != channel:
            continue
        if not include_test and ch == "test":
            continue
        latest, fallback = effective_run(case)
        verdicts = latest.get("verdicts") or {}
        if not verdicts:
            continue
        counts = {"pass": 0, "reject": 0, "ambiguous": 0, "none": 0}
        for v in verdicts.values():
            label = v.get("label")
            counts[label if label in counts else "none"] += 1
        self_check = latest.get("self_check") or {}
        unstable = int(self_check.get("unstable") or 0)
        reviews = case.get("reviews") or []
        reviewed_keys = reviews_for_run(case, latest)
        pending_keys = [k for k, v in verdicts.items() if v.get("label") and k not in reviewed_keys]
        gaps = len(case.get("gaps") or [])
        decl = case.get("declaration") or {}
        # 整批没结论（模型欠费/超时）不是靠人逐条看得出来的，单列“待重跑”，排到最后
        stalled = bool(verdicts) and counts["none"] == len(verdicts)
        risk = 0.5 if stalled else unstable * 3 + counts["ambiguous"] * 1.2 + counts["none"] * 2 + gaps * 0.2
        items.append({
            "case_id": case["case_id"],
            "at": latest.get("at") or case.get("created_at"),
            "status": case.get("status"),
            "channel": ch,
            "owner": case.get("owner") or "",
            "title": " ".join(x for x in [decl.get("category"), decl.get("declared_model")] if x) or case["case_id"],
            "counts": counts,
            "verdicts_total": len(verdicts),
            "pending": len(pending_keys),
            "unstable": unstable,
            "gaps": gaps,
            "reviews": len(reviews),
            "risk": round(risk, 2),
            "run_id": latest.get("run_id"),
            "fallback": fallback,
            "stalled": stalled,
            "last_review": (reviews[-1] or {}).get("at") if reviews else None,
        })
    items.sort(key=lambda x: (-x["risk"], x["at"] or ""))
    return items


def review_stats(owner=None, channel=None, include_test=True):
    """平台 KPI：复核覆盖率、人工改判率、模型放行被人打回的规则 Top。"""
    queue = review_queue(owner=owner, channel=channel, include_test=include_test)
    total = len(queue)
    reviewed = sum(1 for c in queue if c["reviews"])
    reviews = changed = filled = 0
    by_rule = {}
    for d in sorted(CASES.iterdir()):
        f = d / "case.json"
        if not f.is_file():
            continue
        try:
            case = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        ch = _case_channel(case)
        if owner and case.get("owner") != owner:
            continue
        if channel and ch != channel:
            continue
        if not include_test and ch == "test":
            continue
        for r in case.get("reviews") or []:
            if not r.get("rule_key"):
                continue
            reviews += 1
            model = r.get("model_label")
            flipped = bool(model) and bool(r.get("verdict")) and r["verdict"] != model
            if flipped:
                changed += 1
            if not model:
                filled += 1
            rid = str(r["rule_key"]).split("@")[0]
            slot = by_rule.setdefault(rid, {"rule_id": rid, "reviews": 0, "changed": 0, "filled": 0})
            slot["reviews"] += 1
            if flipped:
                slot["changed"] += 1
            if not model:
                slot["filled"] += 1
    top = sorted(by_rule.values(), key=lambda x: -x["changed"])[:5]
    return {
        "cases": total,
        "reviewed_cases": reviewed,
        "coverage": round(reviewed / total, 4) if total else 0.0,
        "reviews": reviews,
        "changed": changed,
        "filled": filled,
        "change_rate": round(changed / reviews, 4) if reviews else 0.0,
        "by_rule": top,
    }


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
    latest = case.get("latest") or {}
    review_run, _ = effective_run(case)
    return {**case, "materials": materials, "latest_reviews": reviews_for_run(case, latest),
            "review_run_id": review_run.get("run_id"), "review_run_reviews": reviews_for_run(case, review_run)}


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


# ---------------------------------------------------------------- 事件与运营口径
def log_event(case_id, kind, **fields):
    """一件一行事件流：补拍、重跑、重试成败都能按时间还原。

    与 case.json.history 的区别：history 给人看，events 给口径算。
    """
    try:
        case, home = load(case_id)
    except KeyError:
        return
    row = {"at": _now(), "case_id": case_id, "event": kind,
           "channel": case.get("channel"), "owner": case.get("owner"),
           "status": case.get("status"), **fields}
    path = home / "events.jsonl"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def events(case_id):
    home = CASES / case_id
    path = home / "events.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def ops_metrics(channel="merchant", include_test=False):
    """三个运营指标：首次齐全率、每件补交次数、补交后重跑成功率。

    全部从件库现算，不依赖埋点，历史件也能回填。
    """
    buckets = {"cases": 0, "first_clean": 0, "resubmits": 0,
               "needs_evidence": 0, "recovered": 0, "failed": 0}
    for d in sorted(CASES.iterdir()) if CASES.is_dir() else []:
        if not d.is_dir():
            continue
        try:
            case = json.loads((d / "case.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if channel and case.get("channel") != channel:
            continue
        if not include_test and case.get("channel") == "test":
            continue
        runs = case.get("runs") or []
        if not runs:
            continue
        buckets["cases"] += 1
        if not (runs[0].get("gaps") or []):
            buckets["first_clean"] += 1
        resub = sum(1 for ev in (case.get("history") or [])
                    if ev.get("event") == "materials_added")
        buckets["resubmits"] += resub
        if len(runs) > 1 or resub:
            buckets["needs_evidence"] += 1
            last = runs[-1]
            if not (last.get("gaps") or []):
                buckets["recovered"] += 1
        for r in runs:
            if any((v or {}).get("execution_status") == "error"
                   for v in (r.get("verdicts") or {}).values()):
                buckets["failed"] += 1
                break
    total = buckets["cases"] or 1
    attempted = buckets["needs_evidence"] or 1
    return {
        "ok": True,
        "channel": channel,
        "cases": buckets["cases"],
        "first_clean_rate": round(buckets["first_clean"] / total, 3),
        "resubmits_per_case": round(buckets["resubmits"] / total, 2),
        "recovery_rate": round(buckets["recovered"] / attempted, 3),
        "counts": buckets,
    }
