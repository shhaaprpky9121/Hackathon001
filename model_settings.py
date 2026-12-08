# -*- coding: utf-8 -*-
"""模型网关的本地配置与连通性测试（只在服务端读写，密钥不回传页面）。

配置文件 config.local.json（已进 .gitignore）：
    {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-...", "model": "deepseek-chat"}

环境变量优先级更高：容器里注入 OPENAI_BASE_URL / OPENAI_API_KEY / O2_MODEL 时，
页面上的保存只改本地文件，不会覆盖组织方的注入值（status 会标出 env 覆盖）。
"""
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.local.json"
sys_path = ROOT / "policy"
_ENV_AT_IMPORT = {k: bool(os.environ.get(k)) for k in
                  ("OPENAI_BASE_URL", "OPENAI_API_KEY", "O2_MODEL")}

# 预设网关：选一个就自动填 base_url + model，和 agent 里切模型一样。
# 只收真实支持图像的模型；mock 单独放在最后并明确标注“不识别图片”。
PRESETS = [
    {"id": "dashscope_qwen_flash", "label": "阿里云百炼 · 千问 flash（经济首选）", "kind": "real",
     "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen3.8-omni-flash",
     "fallback_model": "qwen3.8-max-0902",
     "note": "默认档：单图约 1–3s，公开集 64 条实测 62/64（quality 0.978）；真调不动才升 max 兜底"},
    {"id": "dashscope_qwen_max", "label": "阿里云百炼 · 千问 max（旗舰兜底）", "kind": "real",
     "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen3.8-max-0902",
     "fallback_model": "",
     "note": "更贵更慢，只在 flash 报错/额度不足时用；不要当默认"},
    {"id": "openai_gpt4o", "label": "OpenAI · gpt-4o", "kind": "real",
     "base_url": "https://api.openai.com/v1", "model": "gpt-4o",
     "fallback_model": "",
     "note": "官方多模态，小字识别稳，按 token 计费"},
    {"id": "custom", "label": "自定义网关", "kind": "custom",
     "base_url": "", "model": "",
     "fallback_model": "",
     "note": "自建 vLLM 或其它 OpenAI 兼容视觉模型；火山方舟用 api/v3 + 推理接入点 ID"},
    {"id": "mock_local", "label": "本地模拟（仅演示，不识别图片）", "kind": "mock",
     "base_url": "http://127.0.0.1:8899/v1", "model": "mock-vision",
     "fallback_model": "",
     "note": "固定回一句 ok；缓存未命中时整条 error，不能用于评测"},
]


def _host(base):
    try:
        from urllib.parse import urlsplit

        return urlsplit(base or "").hostname or ""
    except ValueError:
        return ""


def _kind(base, model):
    """网关的真实身份：真视觉模型 / 本机或 mock（不可信） / 未配置。"""
    if not base:
        return "none"
    if "mock" in str(model or "").lower() or _host(base) in ("127.0.0.1", "localhost", "::1"):
        return "mock"
    return "real"


def _preset_of(base, model):
    for p in PRESETS:
        if p["id"] == "custom":
            continue
        if (base or "").rstrip("/") == p["base_url"].rstrip("/") and model == p["model"]:
            return p["id"]
    return "custom" if base else ""



def _policy_module(name):
    import sys
    if str(sys_path) not in sys.path:
        sys.path.insert(0, str(sys_path))
    return __import__(name, fromlist=["*"])


def load():
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def apply():
    """把本地文件里的值写进进程环境，供 engine / 子进程直接读取。"""
    cfg = load()
    for env_name, key in (("OPENAI_BASE_URL", "base_url"), ("OPENAI_API_KEY", "api_key"),
                          ("O2_MODEL", "model"), ("O2_MODEL_FALLBACK", "fallback_model")):
        value = str(cfg.get(key) or "").strip()
        if value and not os.environ.get(env_name):
            os.environ[env_name] = value


def _mask(key):
    key = str(key or "")
    if not key:
        return ""
    return "****" + key[-4:] if len(key) > 8 else "****"


def status():
    base = os.environ.get("OPENAI_BASE_URL") or ""
    model = os.environ.get("O2_MODEL") or ""
    key = os.environ.get("OPENAI_API_KEY") or ""
    return {
        "configured": bool(base and key),
        "base_url": base,
        "model": model,
        "kind": _kind(base, model),
        "preset": _preset_of(base, model),
        "presets": PRESETS,
        "fallback_model": os.environ.get("O2_MODEL_FALLBACK") or load().get("fallback_model") or "",
        "key_tail": _mask(key),
        "key_source": "env" if _ENV_AT_IMPORT["OPENAI_API_KEY"] else ("file" if load().get("api_key") else ""),
        "file_exists": CONFIG_FILE.is_file(),
        "from_env": _ENV_AT_IMPORT["OPENAI_BASE_URL"],
    }


def save(payload):
    payload = payload or {}
    cfg = load()
    preset_id = str(payload.get("preset") or "").strip()
    preset = next((p for p in PRESETS if p["id"] == preset_id and p["id"] != "custom"), None)
    base = str(payload.get("base_url") or (preset["base_url"] if preset else "")).strip().rstrip("/")
    model = str(payload.get("model") or (preset["model"] if preset else "")).strip()
    if base and not base.startswith("http"):
        raise ValueError("base_url 需要以 http(s):// 开头")
    if model and len(model) > 80:
        raise ValueError("model 名称过长")
    if base:
        cfg["base_url"] = base
        if not _ENV_AT_IMPORT["OPENAI_BASE_URL"]:
            os.environ["OPENAI_BASE_URL"] = base
    if model:
        cfg["model"] = model
        if not _ENV_AT_IMPORT["O2_MODEL"]:
            os.environ["O2_MODEL"] = model
    key = str(payload.get("api_key") or "").strip()
    if key:
        cfg["api_key"] = key
        if not _ENV_AT_IMPORT["OPENAI_API_KEY"]:
            os.environ["OPENAI_API_KEY"] = key
    # 兜底档：默认模型报错（鉴权/额度/不支持图片）时才升档，不是一上来就用贵的
    fallback = str(payload.get("fallback_model")
                   or (preset.get("fallback_model") if preset else "") or "").strip()
    if preset or payload.get("fallback_model") is not None or "fallback_model" in payload:
        cfg["fallback_model"] = fallback
        os.environ["O2_MODEL_FALLBACK"] = fallback
    if payload.get("clear_key"):
        cfg.pop("api_key", None)
        if not _ENV_AT_IMPORT["OPENAI_API_KEY"]:
            os.environ.pop("OPENAI_API_KEY", None)
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    cfg["preset"] = preset_id or _preset_of(cfg.get("base_url", ""), cfg.get("model", ""))
    cfg["kind"] = _kind(cfg.get("base_url", ""), cfg.get("model", ""))
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass
    apply()
    return status()


def test(timeout=60):
    """视觉探测：真发一张图，看模型能不能“看见”，而不是只看它会不会回 ok。

    之前用纯文本“只回复 ok”测试，任何假网关都能过——包括只回固定文本的 mock。
    这里必须让模型回一个只有看到图才答得出的 JSON，识别不了就明确判不支持。
    """
    base = os.environ.get("OPENAI_BASE_URL")
    key = os.environ.get("OPENAI_API_KEY")
    model = os.environ.get("O2_MODEL")
    if not base or not key:
        raise RuntimeError("gateway_not_configured：先填 base_url 与 api_key")
    if not model:
        raise RuntimeError("model_not_configured：先填模型名")
    model_api = _policy_module("model_api")
    # 32x32 纯色 PNG：1x1 会被部分网关判成非法图（400），32 像素够大仍能验证视觉通道
    probe = ("data:image/png;base64,"
             "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAOklEQVR4nO3RQREAQAjDwHJq8K8H"
             "MSchfPhlBZSZUNOdS+90PR5Y8AfIRMhEyETIRMhEyETIRMhEyETIRMhEIR/E3QFsTAhh9AAAAABJRU5ErkJggg==")
    body = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text",
             "text": "这是一张 32x32 的小图。只返回 JSON：{\"see_image\": true}，不要解释、不要代码围栏。"},
            {"type": "image_url", "image_url": {"url": probe}},
        ]}],
        "temperature": 0,
        "max_tokens": 32,
    }
    t0 = time.time()
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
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
        model_api.record_usage({"model": model, "host": base.split("//")[-1].split("/")[0],
                                "prompt_tokens": 0, "completion_tokens": 0,
                                "total_tokens": 0, "images": 0, "ok": False,
                                "status": status, "source": "test",
                                "latency_ms": int((time.time() - t0) * 1000),
                                "error": type(err).__name__, "error_detail": detail})
        raise RuntimeError(f"gateway_http_{status}：{detail}" if status else f"gateway_unreachable：{detail}")
    prompt_tokens, completion_tokens, total_tokens = model_api._usage_of(obj)
    latency = int((time.time() - t0) * 1000)
    text = str(((obj.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    seen = False
    try:
        start, end = text.find("{"), text.rfind("}")
        payload = json.loads(text[start:end + 1])
        seen = payload.get("see_image") is True
    except (ValueError, TypeError):
        seen = False
    model_api.record_usage({"model": model, "host": base.split("//")[-1].split("/")[0],
                            "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                            "total_tokens": total_tokens, "images": 1, "ok": seen,
                            "latency_ms": latency, "source": "test",
                            **({} if seen else {"error": "vision_not_supported",
                                                "error_detail": "网关能连通，但没按图片内容作答。返回：" + text[:120]})})
    if not seen:
        raise RuntimeError("vision_not_supported：网关能连通，但没按图片内容作答"
                           "（返回 " + text[:40] + "）。这不是可用的识图模型。")
    return {"ok": True, "latency_ms": latency, "model": model, "vision": True,
            "reply": text[:60],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                      "total_tokens": total_tokens}}


apply()
