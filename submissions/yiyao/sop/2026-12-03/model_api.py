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
import urllib.request
from pathlib import Path

MIME = {"image/png": "image/png", "image/jpeg": "image/jpeg",
        "image/webp": "image/webp", "image/gif": "image/gif"}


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


def call(prompt, task=None, inputdir=None, model=None, timeout=300):
    base = os.environ.get("OPENAI_BASE_URL")
    if not base:
        raise RuntimeError("gateway_not_configured")
    if not model:
        raise RuntimeError("model_not_configured")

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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        obj = json.load(resp)
    return obj["choices"][0]["message"]["content"]
