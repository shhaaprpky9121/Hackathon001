# -*- coding: utf-8 -*-
"""最小模型网关：OpenAI 兼容 /chat/completions，图片以 base64 data URL 传入。

配置全部走环境变量，便于组织方在容器里注入：
    OPENAI_BASE_URL   例如 https://xxx/v1
    OPENAI_API_KEY
    O2_MODEL          默认取 config.json 的 model 字段

未配置时抛 RuntimeError，调用方应降级为 error / 写 errors 文件，不能崩溃。
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

try:
    import runtime_flags
except Exception:  # noqa: BLE001 - 独立被 import 时不阻塞
    runtime_flags = None

MIME = {"image/png": "image/png", "image/jpeg": "image/jpeg",
        "image/webp": "image/webp", "image/gif": "image/gif"}
USAGE_FILE = Path(os.environ.get("O2_USAGE_FILE") or (Path(__file__).resolve().parent.parent / "var" / "model_usage.jsonl"))


def record_usage(entry):
    """一笔模型调用的用量记录（追加 JSONL，密钥与图片不进日志）。

    由服务端注入 O2_CASE_ID / O2_RUN_ID 时，这笔钱就记到具体审核件上，
    用量页才能回答“这条规则 / 这次审核花了多少”。
    """
    entry.setdefault("id", uuid.uuid4().hex[:12])
    entry.setdefault("ts", time.strftime("%Y-%m-%dT%H:%M:%S"))
    entry.setdefault("source", "observe")
    for env, key in (("O2_CASE_ID", "case_id"), ("O2_RUN_ID", "run_id")):
        value = os.environ.get(env)
        if value and not entry.get(key):
            entry[key] = value
    try:
        USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with USAGE_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _usage_of(obj):
    u = (obj or {}).get("usage") or {}
    prompt = int(u.get("prompt_tokens") or 0)
    completion = int(u.get("completion_tokens") or 0)
    total = int(u.get("total_tokens") or (prompt + completion))
    return prompt, completion, total


def usage_records():
    if not USAGE_FILE.is_file():
        return []
    out = []
    for line in USAGE_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def usage_summary(days=7):
    """按本地日期聚合：今日、累计、近 N 日、最近 20 笔。"""
    records = usage_records()
    today = time.strftime("%Y-%m-%d")
    by_day = {}
    for day in range(days - 1, -1, -1):
        stamp = time.strftime("%Y-%m-%d", time.localtime(time.time() - day * 86400))
        by_day[stamp] = {"date": stamp, "prompt": 0, "completion": 0, "total": 0, "calls": 0, "failed": 0}
    agg = {"prompt": 0, "completion": 0, "total": 0, "calls": len(records),
           "failed": sum(1 for r in records if not r.get("ok"))}
    day_agg = {"prompt": 0, "completion": 0, "total": 0, "calls": 0, "failed": 0}
    for rec in records:
        prompt = int(rec.get("prompt_tokens") or 0)
        completion = int(rec.get("completion_tokens") or 0)
        total = int(rec.get("total_tokens") or 0)
        agg["prompt"] += prompt; agg["completion"] += completion; agg["total"] += total
        stamp = str(rec.get("ts") or "")[:10]
        bucket = by_day.get(stamp)
        if bucket is not None:
            bucket["prompt"] += prompt; bucket["completion"] += completion
            bucket["total"] += total; bucket["calls"] += 1
            if not rec.get("ok"):
                bucket["failed"] += 1
        if stamp == today:
            day_agg["prompt"] += prompt; day_agg["completion"] += completion
            day_agg["total"] += total; day_agg["calls"] += 1
            if not rec.get("ok"):
                day_agg["failed"] += 1
    by_rule, by_case = {}, {}
    for rec in records:
        rid = rec.get("rule_id") or "未标注"
        row = by_rule.setdefault(rid, {"rule_id": rid, "calls": 0, "total": 0,
                                       "latency_ms": 0, "failed": 0})
        row["calls"] += 1
        row["total"] += int(rec.get("total_tokens") or 0)
        row["latency_ms"] += int(rec.get("latency_ms") or 0)
        if not rec.get("ok"):
            row["failed"] += 1
        case_id = rec.get("case_id")
        if case_id:
            item = by_case.setdefault(case_id, {"case_id": case_id, "calls": 0, "total": 0,
                                                "latency_ms": 0, "rules": set()})
            item["calls"] += 1
            item["total"] += int(rec.get("total_tokens") or 0)
            item["latency_ms"] += int(rec.get("latency_ms") or 0)
            item["rules"].add(rid)
    case_rows = [{"case_id": v["case_id"], "calls": v["calls"], "total": v["total"],
                  "latency_ms": v["latency_ms"], "rules": len(v["rules"])}
                 for v in sorted(by_case.values(), key=lambda v: -v["total"])]
    rule_rows = sorted(by_rule.values(), key=lambda v: -v["total"])
    return {
        "today": day_agg,
        "total": agg,
        "days": [by_day[k] for k in sorted(by_day)],
        "recent": list(reversed(records[-20:])),
        "by_rule": rule_rows[:20],
        "by_case": case_rows[:20],
    }


def clear_usage():
    try:
        USAGE_FILE.unlink()
    except FileNotFoundError:
        pass


def configured():
    return bool(os.environ.get("OPENAI_BASE_URL"))


def model_name(fallback=None):
    return os.environ.get("O2_MODEL") or fallback


def _material_content(task, inputdir, max_images=12):
    """按 materials 顺序把图片编码成 image_url 块，并标注 material_id/page_index。"""
    content = []
    root = Path(inputdir).resolve()
    used = 0
    for m in task.get("materials", []):
        if used >= max_images:
            break
        rel = m.get("relative_path", "")
        path = (root / rel).resolve()
        if not str(path).startswith(str(root)):
            raise ValueError("material path escapes input dir")
        if not path.is_file():
            continue
        media = m.get("media_type", "image/jpeg")
        if media == "application/pdf":
            continue  # 图片网关只吃位图；PDF 请先转页
        mime = MIME.get(media, "image/jpeg")
        b64 = base64.b64encode(path.read_bytes()).decode()
        content.append({"type": "text",
                        "text": f"material_id={m['material_id']} page_index={m['page_index']}"})
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{b64}"}})
        used += 1
    return content


def call(prompt, task=None, inputdir=None, model=None, timeout=300, source="observe"):
    if runtime_flags is not None and not runtime_flags.enabled("o2.gateway.openai"):
        raise RuntimeError("gateway_disabled_by_registry")
    base = os.environ.get("OPENAI_BASE_URL")
    if not base:
        raise RuntimeError("gateway_not_configured")
    if not model:
        raise RuntimeError("model_not_configured")
    t0 = time.time()

    content = [{"type": "text", "text": prompt}]
    if task is not None and inputdir is not None:
        content += _material_content(task, inputdir)

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0,
        "max_tokens": 4096,
        "enable_thinking": False,
    }
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", "")},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            obj = json.load(resp)
    except Exception as err:
        status, detail = None, str(err)[:300]
        if isinstance(err, urllib.error.HTTPError):
            status = err.code
            try:
                detail = err.read().decode("utf-8", "ignore")[:300]
            except Exception:
                pass
        record_usage({"model": model, "host": base.split("//")[-1].split("/")[0],
                      "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
                      "images": len(content) - 1, "ok": False, "status": status,
                      "latency_ms": int((time.time() - t0) * 1000),
                      "error": type(err).__name__, "error_detail": detail,
                      "source": source})
        raise
    prompt_tokens, completion_tokens, total_tokens = _usage_of(obj)
    record_usage({"model": model, "host": base.split("//")[-1].split("/")[0],
                  "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                  "total_tokens": total_tokens, "images": len(content) - 1, "ok": True,
                  "latency_ms": int((time.time() - t0) * 1000), "source": source})
    return obj["choices"][0]["message"]["content"]
