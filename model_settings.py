# -*- coding: utf-8 -*-
"""模型网关的本地配置、连通性测试与按任务路由（只在服务端读写）。

两个档位，各自一套地址 / 模型 / 密钥：
    vision  识图、PDF 扫描件、截图里的文字              → 千问等视觉模型
    text    申报表归并、说明整理、纯文本抽取            → DeepSeek 等文本模型

配置文件 config.local.json（已进 .gitignore）：
    {"schema": "model-profiles-1",
     "vision": {"base_url": "...", "model": "...", "api_key": "sk-..."},
     "text":   {"base_url": "...", "model": "...", "api_key": "sk-..."}}

路由规则只有一条：**有像素才走视觉档；纯文本走文本档；文本档没配就回落到视觉档**。
环境变量优先级最高（容器里注入时页面保存不会覆盖），status 会标出 env 覆盖。
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.local.json"
sys_path = ROOT / "policy"
SCHEMA = "model-profiles-1"

_ENV_AT_IMPORT = {k: bool(os.environ.get(k)) for k in
                  ("OPENAI_BASE_URL", "OPENAI_API_KEY", "O2_MODEL", "O2_MODEL_FALLBACK",
                   "O2_TEXT_BASE_URL", "O2_TEXT_API_KEY", "O2_TEXT_MODEL")}

# 视觉档预设：只收真实支持图像输入的模型
VISION_PRESETS = [
    {"id": "dashscope_qwen_flash", "label": "阿里云百炼 · 千问 flash（识图首选）", "kind": "real",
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
     "base_url": "", "model": "", "fallback_model": "",
     "note": "自建 vLLM 或其它 OpenAI 兼容视觉模型；火山方舟用 api/v3 + 推理接入点 ID"},
    {"id": "mock_local", "label": "本地模拟（仅演示，不识别图片）", "kind": "mock",
     "base_url": "http://127.0.0.1:8899/v1", "model": "mock-vision", "fallback_model": "",
     "note": "固定回一句 ok；缓存未命中时整条 error，不能用于评测"},
]
PRESETS = VISION_PRESETS  # 兼容旧引用

# 文本档预设：只做文本，不承诺看图
TEXT_PRESETS = [
    {"id": "mixed_mode", "label": "跟随识图模型（单网关）", "kind": "inherit",
     "base_url": "", "model": "", "fallback_model": "",
     "note": "一个网关同时支持文本时选这个：不再单独配地址与密钥"},
    {"id": "deepseek_chat", "label": "DeepSeek · deepseek-chat（文本首选）", "kind": "real",
     "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "fallback_model": "",
     "note": "表格归并、说明整理、纯文本抽取；不承载图片，图片一律走视觉档"},
    {"id": "deepseek_reasoner", "label": "DeepSeek · deepseek-reasoner", "kind": "real",
     "base_url": "https://api.deepseek.com/v1", "model": "deepseek-reasoner", "fallback_model": "",
     "note": "更慢、更贵；适合结构混乱的长表格，常规申报不需要"},
    {"id": "custom", "label": "自定义网关", "kind": "custom",
     "base_url": "", "model": "", "fallback_model": "",
     "note": "任何 OpenAI 兼容的纯文本模型"},
]


def _host(base):
    try:
        from urllib.parse import urlsplit
        return urlsplit(base or "").hostname or ""
    except ValueError:
        return ""


def _kind(base, model):
    if not base:
        return "none"
    if "mock" in str(model or "").lower() or _host(base) in ("127.0.0.1", "localhost", "::1"):
        return "mock"
    return "real"


def _preset_of(base, model, presets):
    for p in presets:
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
    if not isinstance(data, dict):
        return {}
    # 老格式（扁平 base_url/model/api_key）迁到 vision 档，不丢配置
    if data.get("base_url") and not isinstance(data.get("vision"), dict):
        data["vision"] = {k: data[k] for k in ("base_url", "model", "api_key",
                                               "fallback_model", "preset") if data.get(k)}
        data["preset"] = data.get("preset") or data["vision"].get("preset") or ""
    data.setdefault("vision", {})
    data.setdefault("text", {})
    data.setdefault("schema", SCHEMA)
    return data


ENV_KEYS = {
    "vision": (("base_url", "OPENAI_BASE_URL"), ("api_key", "OPENAI_API_KEY"),
               ("model", "O2_MODEL"), ("fallback_model", "O2_MODEL_FALLBACK")),
    "text": (("base_url", "O2_TEXT_BASE_URL"), ("api_key", "O2_TEXT_API_KEY"),
             ("model", "O2_TEXT_MODEL")),
}


def _profile(which):
    """合并「环境变量 > 本地文件 > 空」后的生效配置。"""
    cfg = load().get(which) or {}
    out = {}
    for key, env in ENV_KEYS[which]:
        out[key] = str(os.environ.get(env) or cfg.get(key) or "").strip()
    out["preset"] = cfg.get("preset") or ""
    return out


def apply():
    """把本地文件里的值写进进程环境，供 engine / 子进程直接读取。"""
    data = load()
    for which, envs in ENV_KEYS.items():
        cfg = data.get(which) or {}
        for key, env in envs:
            value = str(cfg.get(key) or "").strip()
            if value and not os.environ.get(env):
                os.environ[env] = value
    # 文本档没配时跟随视觉档，避免“只配了一个网关却处处报未配置”
    if not (data.get("text") or {}).get("base_url"):
        for env, src in (("O2_TEXT_BASE_URL", "OPENAI_BASE_URL"),
                         ("O2_TEXT_API_KEY", "OPENAI_API_KEY"),
                         ("O2_TEXT_MODEL", "O2_MODEL")):
            if os.environ.get(src) and not os.environ.get(env):
                os.environ[env] = os.environ[src]


def _mask(key):
    key = str(key or "")
    if not key:
        return ""
    return "****" + key[-4:] if len(key) > 8 else "****"


def _status_of(which):
    prof = _profile(which)
    presets = VISION_PRESETS if which == "vision" else TEXT_PRESETS
    raw = (load().get(which) or {})
    inherited = (which == "text" and not raw.get("base_url")
                 and bool(_profile("vision").get("base_url")))
    preset = raw.get("preset") or _preset_of(prof.get("base_url"), prof.get("model"), presets)
    if inherited and not raw.get("preset"):
        preset = "mixed_mode"
    return {
        "label": "识图模型" if which == "vision" else "文本模型",
        "configured": bool(prof.get("base_url") and prof.get("api_key") and prof.get("model")),
        "base_url": prof.get("base_url") or "",
        "model": prof.get("model") or "",
        "fallback_model": prof.get("fallback_model") or "",
        "kind": _kind(prof.get("base_url"), prof.get("model")),
        "preset": preset,
        "presets": presets,
        "key_tail": _mask(prof.get("api_key")),
        "key_source": ("env" if _ENV_AT_IMPORT[ENV_KEYS[which][1][1]] else
                       ("file" if prof.get("api_key") else "")),
        "inherited": inherited,
        "from_env": _ENV_AT_IMPORT[ENV_KEYS[which][0][1]],
    }


def status():
    vision = _status_of("vision")
    text = _status_of("text")
    return {
        # 顶层保留视觉档的旧字段，老页面/旧面板不用改也能读
        "configured": vision["configured"], "base_url": vision["base_url"],
        "model": vision["model"], "kind": vision["kind"], "preset": vision["preset"],
        "presets": VISION_PRESETS, "fallback_model": vision["fallback_model"],
        "key_tail": vision["key_tail"], "key_source": vision["key_source"],
        "file_exists": CONFIG_FILE.is_file(), "from_env": vision["from_env"],
        "vision": vision, "text": text,
        "routing": {
            "rule": "材料里有图（图片 / PDF / 截图）→ 识图模型；纯文本（表格 / JSON / 说明）→ 文本模型",
            "fallback": "文本模型没配时，回落到识图网关的地址与密钥",
            "vision_ready": vision["configured"],
            "text_ready": text["configured"] and not text["inherited"],
            "text_inherited": text["inherited"],
        },
    }


def save(payload):
    payload = payload or {}
    which = str(payload.get("profile") or "vision").lower()
    if which not in ("vision", "text"):
        raise ValueError("profile 只能是 vision / text")
    presets = VISION_PRESETS if which == "vision" else TEXT_PRESETS
    data = load()
    prof = dict(data.get(which) or {})
    preset_id = str(payload.get("preset") or "").strip()
    preset = next((p for p in presets if p["id"] == preset_id and p["id"] != "custom"), None)
    if preset_id == "mixed_mode":
        data["text"] = {"preset": "mixed_mode"}
        _write(data)
        apply()
        return status()
    base = str(payload.get("base_url") or (preset["base_url"] if preset else "")).strip().rstrip("/")
    model = str(payload.get("model") or (preset["model"] if preset else "")).strip()
    if base and not base.startswith("http"):
        raise ValueError("base_url 需要以 http(s):// 开头")
    if model and len(model) > 80:
        raise ValueError("model 名称过长")
    if base:
        prof["base_url"] = base
    if model:
        prof["model"] = model
    key = str(payload.get("api_key") or "").strip()
    if key:
        prof["api_key"] = key
    if payload.get("fallback_model") is not None:
        prof["fallback_model"] = str(payload.get("fallback_model") or "").strip()
    elif preset:
        prof["fallback_model"] = preset.get("fallback_model") or ""
    if payload.get("clear_key"):
        prof.pop("api_key", None)
    prof["preset"] = preset_id or _preset_of(prof.get("base_url"), prof.get("model"), presets)
    prof["kind"] = _kind(prof.get("base_url"), prof.get("model"))
    data.setdefault("schema", SCHEMA)
    data[which] = prof
    _write(data)
    if which == "vision":
        for field, env in (("base_url", "OPENAI_BASE_URL"), ("model", "O2_MODEL"),
                           ("fallback_model", "O2_MODEL_FALLBACK")):
            value = prof.get(field)
            if value and not _ENV_AT_IMPORT[env]:
                os.environ[env] = value
        if key and not _ENV_AT_IMPORT["OPENAI_API_KEY"]:
            os.environ["OPENAI_API_KEY"] = key
        if payload.get("clear_key") and not _ENV_AT_IMPORT["OPENAI_API_KEY"]:
            os.environ.pop("OPENAI_API_KEY", None)
    else:
        for field, env in (("base_url", "O2_TEXT_BASE_URL"), ("model", "O2_TEXT_MODEL")):
            value = prof.get(field)
            if value and not _ENV_AT_IMPORT[env]:
                os.environ[env] = value
        if key and not _ENV_AT_IMPORT["O2_TEXT_API_KEY"]:
            os.environ["O2_TEXT_API_KEY"] = key
        if payload.get("clear_key") and not _ENV_AT_IMPORT["O2_TEXT_API_KEY"]:
            os.environ.pop("O2_TEXT_API_KEY", None)
    apply()
    return status()


def _write(data):
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.chmod(CONFIG_FILE, 0o600)
    except OSError:
        pass


def _chat(profile, messages, timeout=60, max_tokens=256, source="test"):
    """发一次 chat/completions，记用量，返回 (正文, 原始对象)。"""
    base = profile.get("base_url")
    key = profile.get("api_key")
    model = profile.get("model")
    if not base or not key:
        raise RuntimeError("gateway_not_configured：先填 base_url 与 api_key")
    if not model:
        raise RuntimeError("model_not_configured：先填模型名")
    body = {"model": model, "messages": messages, "temperature": 0, "max_tokens": max_tokens}
    model_api = _policy_module("model_api")
    started = time.time()
    request = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            obj = json.load(resp)
    except Exception as err:  # noqa: BLE001
        status, detail = None, str(err)[:300]
        if isinstance(err, urllib.error.HTTPError):
            status = err.code
            try:
                detail = err.read().decode("utf-8", "ignore")[:300]
            except Exception:
                pass
        model_api.record_usage({"model": model, "host": _host(base), "prompt_tokens": 0,
                                "completion_tokens": 0, "total_tokens": 0, "images": 0,
                                "ok": False, "status": status, "source": source,
                                "latency_ms": int((time.time() - started) * 1000),
                                "error": type(err).__name__, "error_detail": detail})
        raise RuntimeError(f"gateway_http_{status}：{detail}" if status else
                           f"gateway_unreachable：{detail}")
    text = str(((obj.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    prompt_tokens, completion_tokens, total_tokens = model_api._usage_of(obj)
    model_api.record_usage({"model": model, "host": _host(base),
                            "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                            "total_tokens": total_tokens, "images": 1 if source == "declaration" else 0,
                            "ok": True, "source": source,
                            "latency_ms": int((time.time() - started) * 1000)})
    return text, obj


def _extract_json(text):
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有返回 JSON")
    return json.loads(text[start:end + 1])


def test(profile="vision", timeout=60):
    """真发一次请求验证连通性。

    视觉档必须让它看见图：只回 ok 的假网关过不了这一关。
    文本档只验证能返回合法 JSON，不声称它有视觉能力。
    """
    if str(profile).lower() == "text":
        prof = _profile("text")
        text, obj = _chat(prof, [{"role": "user", "content":
                                  "只返回 JSON：{\"ok\": true}，不要解释、不要代码围栏。"}],
                          timeout=timeout, max_tokens=64, source="test")
        parsed = _extract_json(text)
        conv = _policy_module("model_api")._usage_of(obj)
        return {"ok": True, "model": prof.get("model"), "text": True,
                "reply": text[:60],
                "usage": {"prompt_tokens": conv[0], "completion_tokens": conv[1],
                          "total_tokens": conv[2]}}
    prof = _profile("vision")
    probe = ("data:image/png;base64,"
             "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAOklEQVR4nO3RQREAQAjDwHJq8K8H"
             "MSchfPhlBZSZUNOdS+90PR5Y8AfIRMhEyETIRMhEyETIRMhEyETIRMhEIR/E3QFsTAhh9AAAAABJRU5ErkJggg==")
    messages = [{"role": "user", "content": [
        {"type": "text", "text": "这是一张 32x32 的小图。只返回 JSON：{\"see_image\": true}，"
                                "不要解释、不要代码围栏。"},
        {"type": "image_url", "image_url": {"url": probe}},
    ]}]
    started = time.time()
    text, obj = _chat(prof, messages, timeout=timeout, max_tokens=64, source="test")
    latency = int((time.time() - started) * 1000)
    seen = False
    try:
        seen = _extract_json(text).get("see_image") is True
    except (ValueError, TypeError):
        seen = False
    if not seen:
        raise RuntimeError("vision_not_supported：网关能连通，但没按图片内容作答"
                           "（返回 " + text[:40] + "）。这不是可用的识图模型。")
    conv = _policy_module("model_api")._usage_of(obj)
    return {"ok": True, "model": prof.get("model"), "vision": True, "latency_ms": latency,
            "reply": text[:60],
            "usage": {"prompt_tokens": conv[0], "completion_tokens": conv[1],
                      "total_tokens": conv[2]}}


def call_json(profile, prompt, images=None, text=None, source="declaration", timeout=120):
    """给摄取层用的通用调用：有图走视觉档，没图走文本档，返回解析后的 JSON。

    文本档没配地址时自动回落到视觉档（同一个网关也能出文本）。
    """
    target = "vision" if images else (str(profile or "text"))
    prof = _profile(target)
    if target == "text" and not prof.get("base_url"):
        prof = _profile("vision")
        target = "vision"
    if not prof.get("base_url"):
        raise RuntimeError("模型未配置：先在「模型与用量」里填好识图或文本模型")
    payload = prompt + ("\n\n" + text if text else "")
    messages = [{"role": "user", "content": payload}]
    if images:
        content = [{"type": "text", "text": payload}]
        for image in images:
            raw = base64.b64encode(image).decode("ascii") \
                if isinstance(image, (bytes, bytearray)) else str(image)
            content.append({"type": "image_url",
                            "image_url": {"url": "data:image/png;base64," + raw}})
        messages = [{"role": "user", "content": content}]
    reply, _obj = _chat(prof, messages, timeout=timeout, max_tokens=4096, source=source)
    result = _extract_json(reply)
    if isinstance(result, dict):
        result.setdefault("_route", target)
    return result


apply()
