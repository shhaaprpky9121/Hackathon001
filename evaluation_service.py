"""运行公开集评估、批量审核和批次通知。"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

from audit_runtime import ARTIFACTS, CACHE_DIR, POLICY, ROOT, find_package, overlay_artifacts_dir, read_jsonl
from plugin_registry import EVALUATION_PLUGIN_IDS, evaluation_switches

try:
    from policy import infer as infer_mod
except Exception as error:
    infer_mod = None
    sys.stderr.write("批量审核不可用：%s\n" % error)


PACKAGE_DIR = find_package()
BATCHES = {}
if PACKAGE_DIR:
    PUB = PACKAGE_DIR / "03_公开开发集"
    BATCHES["public"] = {
        "label": "公开开发集 64 单元",
        "inputs": PUB / "inputs" / "audit_inputs.jsonl",
        "references": PUB / "references" / "audit_gold.jsonl",
        "assets_root": PUB / "inputs",
        "outputs_prefix": "公开集64单元_当前评估_",
    }

def handle_evaluate(body):
    """用当前产物跑一批预测，再把本轮结果交给评分插件。"""
    name = body.get("batch") or "public"
    spec = BATCHES.get(name)
    if not spec:
        return 400, {"ok": False, "error": "没有这个批次：%s" % name,
                     "batches": [{"id": k, "label": v["label"]} for k, v in BATCHES.items()]}
    try:
        disabled = [pid for pid, on in evaluation_switches(body).items() if not on]
    except ValueError as error:
        return 400, {"ok": False, "error": str(error)}

    runs_dir = ROOT / "output" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"{datetime.now():%Y%m%d_%H%M%S_%f}_{uuid.uuid4().hex[:12]}"
    outputs = runs_dir / f"{spec['outputs_prefix']}{run_id}.jsonl"
    out = runs_dir / f"插件评测_实时_{run_id}.json"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=runs_dir, prefix=".evaluate-") as tmp:
        work = Path(tmp)
        predictions = work / outputs.name
        report_path = work / out.name
        artifacts = overlay_artifacts_dir(work / "artifacts")
        env = os.environ.copy()
        env.setdefault("O2_OBSERVE_CACHE", str(CACHE_DIR))
        env.setdefault("O2_BBOX_CACHE", str(ARTIFACTS / ".bbox_cache"))
        env.setdefault("O2_OBSERVE_CONCURRENCY", "8")
        infer = [sys.executable, "-B", str(POLICY / "app.py"), "infer",
                 "--input", str(spec["inputs"]), "--artifacts", str(artifacts),
                 "--out", str(predictions)]
        proc = subprocess.run(infer, cwd=POLICY, env=env, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not predictions.is_file():
            return 500, {"ok": False, "error": "当前公开集重跑失败",
                         "stderr": (proc.stderr or proc.stdout).strip()[-800:]}

        cmd = [sys.executable, "-B", str(ROOT / "plugins" / "evaluate_cli.py"),
               "--plugin", "all", "--inputs", str(spec["inputs"]), "--outputs", str(predictions),
               "--references", str(spec["references"]), "--out", str(report_path),
               "--assets-root", str(spec["assets_root"]),
               "--artifact-manifest", str(artifacts / "artifact_manifest.json"),
               "--policy-bundle", str(artifacts / "engine" / "policy.json")]
        if disabled:
            cmd += ["--disable", ",".join(disabled)]
        proc = subprocess.run(cmd, cwd=ROOT / "plugins", capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not report_path.is_file():
            return 500, {"ok": False, "error": "当前公开集评分失败",
                         "stderr": (proc.stderr or proc.stdout).strip()[-800:]}
        report = json.loads(report_path.read_text(encoding="utf-8"))
        predictions.replace(outputs)
        report_path.replace(out)
    duration_ms = round((time.monotonic() - started) * 1000, 1)
    disabled_report = report.get("disabled") or {}
    runs = report.get("plugins") or {}
    invocations = {pid: 0 for pid in report.get("summary", {})}
    for pid, run in runs.items():
        invocations[pid] = int(((run.get("meta") or {}).get("invocations")) or 0)
    for pid, skip in disabled_report.items():
        invocations[pid] = int((skip or {}).get("invocations") or 0)
    warnings = [e.get("code") for item in (report.get("summary") or {}).values()
                for e in item.get("errors") or []]
    for run in runs.values():
        code = (run.get("meta") or {}).get("error_code")
        if code:
            warnings.append(code)
    return 200, {
        "ok": True,
        "batch": {"id": name, "label": spec["label"],
                  "inputs": spec["inputs"].name, "outputs": outputs.name,
                  "units": (report.get("inputs") or {}).get("counts", {}).get("inputs")},
        "duration_ms": duration_ms,
        "report_file": str(out.relative_to(ROOT)),
        "report": report,
        # 每个插件本轮被调了几次：禁用的记 0，不假装跑过
        "invocations": invocations,
        "disabled": {pid: (v or {}).get("reason") for pid, v in disabled_report.items()},
        "unavailable": [pid for pid in EVALUATION_PLUGIN_IDS if pid not in runs and pid not in disabled_report],
        "warnings": [w for w in warnings if w],
    }


PUSH_FILE = ROOT / "push.local.json"
_BATCH = {"status": "idle", "job": None}
_BATCH_LOCK = threading.Lock()

LABEL_CN = {"pass": "通过", "reject": "不通过", "ambiguous": "待补证", "error": "执行错误"}


def push_config():
    if not PUSH_FILE.is_file():
        return {"kind": "feishu", "configured": False, "url": "", "secret_set": False}
    try:
        raw = json.loads(PUSH_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"kind": "feishu", "configured": False, "url": "", "secret_set": False}
    url = str(raw.get("url") or "")
    return {"kind": raw.get("kind") or "feishu", "configured": bool(url),
            "url": (url[:38] + "…" + url[-6:]) if len(url) > 50 else url,
            "secret_set": bool(raw.get("secret"))}


def save_push_config(body):
    kind = str(body.get("kind") or "feishu").lower()
    if kind not in ("feishu", "wecom"):
        raise ValueError("只支持 feishu / wecom 两种机器人")
    url = str(body.get("url") or "").strip()
    if url and not url.startswith("https://"):
        raise ValueError("webhook 地址需要以 https:// 开头")
    cfg = {"kind": kind, "url": url, "secret": str(body.get("secret") or "").strip()}
    PUSH_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    return push_config()


def post_webhook(text, cfg=None):
    """推一条纯文本到飞书/企微群机器人。失败照实返回，不假装推成功。"""
    cfg = cfg or {}
    if not cfg.get("url"):
        raw = json.loads(PUSH_FILE.read_text(encoding="utf-8")) if PUSH_FILE.is_file() else {}
        cfg = raw
    url = str(cfg.get("url") or "")
    if not url:
        return {"ok": False, "error": "还没填 webhook 地址"}
    kind = (cfg.get("kind") or "feishu").lower()
    payload = {"msg_type": "text", "content": {"text": text}} if kind == "feishu" \
        else {"msgtype": "text", "text": {"content": text}}
    secret = str(cfg.get("secret") or "")
    if kind == "feishu" and secret:      # 飞书自定义机器人「加签」
        import hmac
        stamp = str(int(time.time()))
        sign = base64.b64encode(hmac.new(secret.encode(), (stamp + "\n" + secret).encode(),
                                         digestmod="sha256").digest()).decode()
        payload.update({"timestamp": stamp, "sign": sign})
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read().decode("utf-8", "ignore")
            return {"ok": True, "kind": kind, "status": response.status, "response": body[:200]}
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "kind": kind, "error": str(error)[:300]}


def batch_summary(rows, started, report_name):
    cnt = {"pass": 0, "reject": 0, "ambiguous": 0, "error": 0}
    review = []
    for row in rows:
        label = row.get("label") if row.get("label") in cnt else "error"
        status = str(row.get("execution_status") or "")
        if status in ("failed", "error") or not label:
            label = "error"
        cnt[label] += 1
        if label in ("ambiguous", "error"):
            review.append({"uid": row.get("audit_unit_id", "")[:10], "rule": row.get("rule_id"),
                           "version": row.get("rule_version"), "label": label,
                           "reason": (row.get("reason") or "")[:90]})
    return {"total": len(rows), "counts": cnt, "needs_review": review[:8],
            "review_total": len(review), "ms": round((time.time() - started) * 1000),
            "report": report_name}


def batch_text(summary, online):
    lines = ["【O2 批量审核完成】%d 个单元 · 用时 %.1f s · %s"
             % (summary["total"], summary["ms"] / 1000, "在线识图" if online else "观察缓存回放"),
             "通过 %d · 不通过 %d · 待补证 %d · 执行错误 %d"
             % (summary["counts"]["pass"], summary["counts"]["reject"],
                summary["counts"]["ambiguous"], summary["counts"]["error"])]
    if summary["review_total"]:
        lines.append("需要人工看 %d 条：" % summary["review_total"])
        for item in summary["needs_review"][:5]:
            lines.append("· %s %s v%s %s — %s" % (item["uid"], item["rule"], item["version"],
                                                   LABEL_CN.get(item["label"], item["label"]),
                                                   item["reason"]))
        if summary["review_total"] > 5:
            lines.append("· 其余 %d 条见报告" % (summary["review_total"] - 5))
    lines.append("报告：%s" % summary["report"])
    return "\n".join(lines)


def batch_worker(limit, online, push):
    started = time.time()
    try:
        subset = [row for row in read_jsonl(BATCHES["public"]["inputs"])][:limit]
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out_path = ROOT / "output" / "runs" / ("批量审核_%s.jsonl" % stamp)
        unit_in = BATCHES["public"]["inputs"].parent / ".batch_unit.jsonl"
        rows, errors = [], []
        old_cache = os.environ.get("O2_OBSERVE_CACHE")
        if online:
            os.environ["O2_OBSERVE_CACHE"] = "off"
        for index, unit in enumerate(subset, 1):
            unit_in.write_text(json.dumps(unit, ensure_ascii=False) + "\n", encoding="utf-8")
            tmp_out = ROOT / "output" / "runs" / ".batch_one.jsonl"
            try:
                infer_mod.run(ROOT / "artifacts", unit_in, None, tmp_out, None)
                row = json.loads(tmp_out.read_text(encoding="utf-8").strip().splitlines()[0])
            except Exception as error:  # noqa: BLE001
                errors.append({"audit_unit_id": unit.get("audit_unit_id"), "error": str(error)[:200]})
                continue
            rows.append(row)
            with open(out_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            _BATCH["done"] = index
            _BATCH["elapsed_ms"] = round((time.time() - started) * 1000)
        if old_cache is None:
            os.environ.pop("O2_OBSERVE_CACHE", None)
        else:
            os.environ["O2_OBSERVE_CACHE"] = old_cache
        for leftover in (unit_in, ROOT / "output" / "runs" / ".batch_one.jsonl"):
            if leftover.exists():
                leftover.unlink()
        summary = batch_summary(rows, started, out_path.name)
        summary["errors"] = errors[:5]
        (ROOT / "output" / "runs" / ("批量审核_%s.json" % stamp)).write_text(
            json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        _BATCH.update({"status": "done", "summary": summary})
        if push:
            _BATCH["push"] = post_webhook(batch_text(summary, online))
    except Exception as error:  # noqa: BLE001
        _BATCH.update({"status": "failed", "error": str(error)[:300]})


def handle_batch(body):
    with _BATCH_LOCK:
        if _BATCH.get("status") == "running":
            return 409, {"ok": False, "error": "上一批还在跑", "job": _BATCH.get("job")}
        total = len(read_jsonl(BATCHES["public"]["inputs"]))
        limit = int(body.get("limit") or total)
        limit = max(1, min(limit, total))
        online = bool(body.get("online"))
        push = bool(body.get("push"))
        stamp = time.strftime("%H%M%S")
        _BATCH.clear()
        _BATCH.update({"status": "running", "job": "B" + stamp, "total": limit,
                       "done": 0, "online": online, "started": time.time()})
        thread = threading.Thread(target=batch_worker, args=(limit, online, push), daemon=True)
        thread.start()
        return 202, {"ok": True, "job": _BATCH["job"], "total": limit}


def batch_status():
    state = dict(_BATCH)
    if state.get("started"):
        state["elapsed_ms"] = round((time.time() - state["started"]) * 1000)
    state.pop("started", None)
    return {"ok": True, **state}


def available_batches():
    runs_dir = ROOT / "output" / "runs"
    return [
        {"id": key, "label": spec["label"], "outputs": max(
            (path.name for path in runs_dir.glob(spec["outputs_prefix"] + "*.jsonl")), default=None)}
        for key, spec in BATCHES.items()
    ]
