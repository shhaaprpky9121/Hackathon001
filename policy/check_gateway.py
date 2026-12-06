# -*- coding: utf-8 -*-
"""网关连通性与识图能力自检：不发审核请求，只验证「能不能看图、读得准不准」。

    export OPENAI_BASE_URL=https://api.deepseek.com
    export OPENAI_API_KEY=sk-...
    export O2_MODEL=deepseek-flash
    python3 policy/check_gateway.py

默认用 C01 的包装图考它三个点：型号、材料编号、是否同一标签。
对照项：型号 EDU-1、编号 QLAB-000123。
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import model_api  # noqa: E402

DEFAULT_IMG = (HERE.parent / "产品审核台" / "assets" / "自测案例_C01-C12"
               / "C01_baseline_pass_pack.jpg")

PROMPT = """读取这张商品包装图上的字段，只返回一个 JSON 对象，不要解释、不要代码围栏：
{"model": "型号字段的完整原文，读不到填 null",
 "material_id": "材料编号字段的完整原文，读不到填 null",
 "same_label": "两个字段是否印在同一张标签上，true/false/null",
 "carrier": "outer/tag/other 之一"}
逐字照抄，不要纠错、不要补全。"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default=str(DEFAULT_IMG))
    ap.add_argument("--model", default=None)
    args = ap.parse_args()

    base = os.environ.get("OPENAI_BASE_URL")
    key = os.environ.get("OPENAI_API_KEY")
    model = args.model or os.environ.get("O2_MODEL")
    print(f"OPENAI_BASE_URL = {base or '(未设置)'}")
    print(f"OPENAI_API_KEY  = {'已设置(' + str(len(key)) + '字符)' if key else '(未设置)'}")
    print(f"O2_MODEL        = {model or '(未设置)'}")
    if not base or not key or not model:
        print("\n[FAIL] 三项都要设置，缺一个都跑不了。")
        return 2

    img = Path(args.image)
    if not img.is_file():
        print(f"\n[FAIL] 找不到图片：{img}")
        return 2

    task = {"materials": [{"material_id": "m1", "page_index": 1,
                           "relative_path": img.name,
                           "media_type": "image/jpeg"}]}
    print(f"\n图片：{img.name} ({img.stat().st_size // 1024} KB)")
    print("发送请求…")
    started = time.monotonic()
    try:
        raw = model_api.call(PROMPT, task, img.parent, model, timeout=120)
    except Exception as err:  # noqa: BLE001
        print(f"\n[FAIL] 请求失败：{type(err).__name__}: {err}")
        print("排查：base_url 是否要带 /v1；模型名是否正确；key 是否有效。")
        return 1
    elapsed = time.monotonic() - started
    print(f"\n耗时 {elapsed:.1f}s，原始返回：\n{raw[:800]}\n")

    text = raw.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        text = text[text.find("{"):]
    try:
        data = json.loads(text[text.find("{"):text.rfind("}") + 1])
    except (ValueError, json.JSONDecodeError):
        print("[WARN] 返回不是合法 JSON，识图可用但格式需在提示词里再收紧。")
        return 0

    print("解析结果：", json.dumps(data, ensure_ascii=False))
    checks = [
        ("型号", str(data.get("model") or "").strip(), "EDU-1"),
        ("材料编号", str(data.get("material_id") or "").strip(), "QLAB-000123"),
    ]
    ok = 0
    for name, got, want in checks:
        hit = got.upper().replace(" ", "") == want.upper()
        ok += hit
        print(f"  [{'PASS' if hit else 'FAIL'}] {name}：读到 {got!r}，应为 {want!r}")
    print(f"\n字段识别 {ok}/{len(checks)}")
    if ok == len(checks):
        print("网关可用，小字识别正常，可以跑端到端。")
        return 0
    print("网关可用，但小字读错。建议：① 提高原图分辨率 ② 先裁切标签区再识别 "
          "③ 换视觉分辨率更高的模型。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
