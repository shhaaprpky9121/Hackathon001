#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给图片材料补「文字层」：让证据插件真的能核验内容，而不是一句 unverifiable。

背景：公开集全是位图（PNG），没有可提取的文本层，所以 o2.evidence 的
「核验覆盖率」只能是 0、「已核验证据支持率」只能留空。这不是产品不行，
是缺一层字。这里补的就是这层字。

做法：一张图调一次视觉模型，逐行转录全部可见文字，按图片字节 sha256 落缓存
（policy/.ocr_cache/<sha>.json）。插件侧只读缓存，不联网、不猜：缓存里没有这张图
就仍然报 unverifiable。

    python3 tools/build_ocr_cache.py               # 补公开集全部图片
    python3 tools/build_ocr_cache.py --limit 3     # 先看 3 张
    python3 tools/build_ocr_cache.py --check       # 看命中率，不调模型

需要 OPENAI_BASE_URL / OPENAI_API_KEY（不写进仓库）。
"""
import argparse
import base64
import hashlib
import json
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUB = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集" / "inputs"
PROMPT = (
    "把这张商品审核材料图片里的所有可见文字逐行转录出来，"
    "包括标签、型号、编号、日期、小字和页脚；保留原有的数字、字母和符号，"
    "看不清的字符写成 ?，不要补全、不要解释、不要总结。只输出转录的文字。"
)


def ocr_key(image_bytes):
    return hashlib.sha256(image_bytes).hexdigest()


def cache_path(root, key):
    return Path(root) / (key + ".json")


def read_text(root, image_bytes):
    """插件侧调用：缓存里有这张图的文字层就返回文本，没有返回 None。"""
    if not root:
        return None
    path = cache_path(root, ocr_key(image_bytes))
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    text = payload.get("text")
    return text if isinstance(text, str) and text.strip() else None


def call_ocr(image_bytes, mime, model, timeout=180):
    b64 = base64.b64encode(image_bytes).decode("ascii")
    body = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": PROMPT},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]}],
        "temperature": 0, "max_tokens": 1200,
    }
    request = urllib.request.Request(
        os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", "")})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.load(response)
    return (result["choices"][0]["message"].get("content") or "").strip()


def unique_images(base):
    seen, items = set(), []
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            continue
        raw = path.read_bytes()
        key = ocr_key(raw)
        if key in seen:
            continue
        seen.add(key)
        items.append({"key": key, "path": path, "bytes": raw,
                      "mime": "image/png" if path.suffix.lower() == ".png" else "image/jpeg"})
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "policy" / ".ocr_cache"))
    ap.add_argument("--model", default=os.environ.get("O2_OCR_MODEL") or "deepseek-flash")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--check", action="store_true", help="只看缓存命中率")
    args = ap.parse_args()

    items = unique_images(PUB / "assets")
    if args.limit:
        items = items[:args.limit]
    out = Path(args.out)
    hit = [i for i in items if cache_path(out, i["key"]).is_file()]
    print(f"图片 {len(items)} 张（去重后）　已有文字层 {len(hit)} 张")
    if args.check:
        return 0

    todo = [i for i in items if i not in hit]
    if not todo:
        print("没有需要补的图")
        return 0
    if not (os.environ.get("OPENAI_BASE_URL") and os.environ.get("OPENAI_API_KEY")):
        raise SystemExit("需要 OPENAI_BASE_URL / OPENAI_API_KEY")

    out.mkdir(parents=True, exist_ok=True)
    ok = empty = failed = 0

    def work(item):
        text = call_ocr(item["bytes"], item["mime"], args.model)
        if not text:
            return item, None
        payload = {"image_sha256": item["key"], "text": text, "model": args.model,
                   "source": "vision_transcribe", "image": item["path"].name}
        cache_path(out, item["key"]).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return item, text

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(work, item): item for item in todo}
        for future in as_completed(futures):
            item = futures[future]
            try:
                _, text = future.result()
            except Exception as error:  # noqa: BLE001
                failed += 1
                print(f"  失败 {item['path'].name}: {error}")
                continue
            if not text:
                empty += 1
                print(f"  空 {item['path'].name}")
            else:
                ok += 1
    print(f"完成：{ok} 张有文字层，{empty} 张空，{failed} 张失败　→ {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
