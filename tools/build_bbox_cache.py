#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给已经跑出来的证据补「图上的位置」，结果落到 artifacts/.bbox_cache/。

为什么要有这一步：识图那一步只保证读出事实，模型不一定顺带给坐标；而我们自己的
证据里几乎都没有 bbox（公开集 223 条只有 5 条带框）。坐标缺失的直接后果是证据
无法定位、也无法和官方标注的框比较。

做法：一条证据里的具体文字（材料编号、型号、日期）就是「图上该看到的那串字」。
对同一张图上所有待定位文字，一次调用请模型给出归一化框；结果按「图片字节 + 文字列表」
缓存。定位不出来的文字不写框，绝不编造。

    python3 tools/build_bbox_cache.py                    # 补公开集
    python3 tools/build_bbox_cache.py --limit 2          # 只跑 2 张图，先看效果
    python3 tools/build_bbox_cache.py --verify           # 与官方标注的框比 IoU

需要环境变量 OPENAI_BASE_URL / OPENAI_API_KEY（不写进仓库）。
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "policy" / "engine"))

import locate  # noqa: E402

PUB = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集"
PROMPT = (
    "这是一张商品审核材料照片。下列文字都在图中的某一行里；请给出该文字"
    "所在整行的位置（框要盖住整行，包括同一行里这个文字前面的标签），"
    "坐标用归一化 [x1,y1,x2,y2]（0 到 1，左上到右下）。\n"
    "文字：" + "{texts}" + "\n"
    "只返回 JSON：{\"boxes\":[{\"text\":\"...\",\"bbox\":[x1,y1,x2,y2]}]}，不要解释。"
    "图上没有的文字不要编造，直接省略。"
)


def call_boxes(image_bytes, mime, anchors, model, timeout=180):
    import base64
    b64 = base64.b64encode(image_bytes).decode("ascii")
    body = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": PROMPT.replace("{texts}", json.dumps(anchors, ensure_ascii=False))},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]}],
        "temperature": 0, "max_tokens": 4000,
    }
    request = urllib.request.Request(
        os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", "")})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.load(response)
    text = result["choices"][0]["message"].get("content") or ""
    text = text.strip().removeprefix("```json").removeprefix("```").rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {}
    payload = json.loads(text[start:end + 1])
    found = []
    for item in payload.get("boxes") or []:
        text_value, box = item.get("text"), item.get("bbox")
        if not isinstance(text_value, str) or not isinstance(box, list) or len(box) != 4:
            continue
        try:
            values = [float(v) for v in box]
        except (TypeError, ValueError):
            continue
        if all(0 <= v <= 1 for v in values) and values[0] < values[2] and values[1] < values[3]:
            found.append((text_value.strip(), [round(v, 4) for v in values]))
    # 模型常把整行文字（「材料编号：QLAB-753826」）一起返回，按包含关系对回锚点
    boxes = {}
    for anchor in anchors:
        hits = [box for text, box in found if anchor in text or text in anchor]
        if len(hits) == 1:                       # 一个锚点对上多个框就弃用，避免张冠李戴
            boxes[anchor] = hits[0]
    return boxes


def iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / area if area else 0.0


def read_jsonl(path):
    return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]


def newest_run(prefix="公开集64单元_"):
    runs = sorted((ROOT / "output" / "runs").glob(prefix + "*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not runs:
        raise SystemExit("output/runs 里没有公开集跑测结果")
    return runs[-1]


def plan_jobs(inputs, outputs, base):
    """(图片, 待定位文字) 去重成任务；同一张图只调一次模型。"""
    mats = {}
    for unit in inputs:
        for m in unit["materials"]:
            mats[m["material_id"]] = (m, unit)
    jobs, seen = [], set()
    for pred in outputs:
        by_mat = {}
        for e in pred.get("evidence") or []:
            if e.get("material_id") in mats:
                by_mat.setdefault(e["material_id"], []).extend(locate.anchors_of(e.get("fact")))
        for mid, anchors in by_mat.items():
            if not anchors:
                continue
            m, _ = mats[mid]
            image_bytes, mime = read_image(m, base)
            key = locate.cache_key(image_bytes, sorted(set(anchors)))
            if key in seen:
                continue
            seen.add(key)
            jobs.append({"key": key, "material_id": mid, "anchors": sorted(set(anchors)),
                         "bytes": image_bytes, "mime": mime, "path": m["relative_path"]})
    return jobs


def read_image(material, base):
    path = (base / material["relative_path"]).resolve()
    return path.read_bytes(), material.get("media_type") or "image/png"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "policy" / ".bbox_cache"))
    ap.add_argument("--run", default="", help="指定用哪一轮跑测的输出，默认最新")
    # 定位用非推理模型：推理模型会把 token 全花在思考上，返回空 content
    ap.add_argument("--model", default=os.environ.get("O2_LOCATE_MODEL") or "deepseek-chat")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--verify", action="store_true", help="和官方标注的框比 IoU")
    args = ap.parse_args()

    if not (os.environ.get("OPENAI_BASE_URL") and os.environ.get("OPENAI_API_KEY")):
        raise SystemExit("需要 OPENAI_BASE_URL / OPENAI_API_KEY")
    os.environ["O2_BBOX_CACHE"] = str(Path(args.out))

    inputs = read_jsonl(PUB / "inputs" / "audit_inputs.jsonl")
    run = Path(args.run) if args.run else newest_run()
    outputs = read_jsonl(run)
    jobs = plan_jobs(inputs, outputs, PUB / "inputs")
    if args.limit:
        jobs = jobs[:args.limit]
    print(f"输出 {run.name} · 待定位图片 {len(jobs)} 张 · 模型 {args.model}")

    done, failed = 0, []
    started = time.time()

    def work(job):
        boxes = call_boxes(job["bytes"], job["mime"], job["anchors"], args.model)
        locate.store_boxes(job["bytes"], job["anchors"], boxes, args.model)
        return job, boxes

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(work, job) for job in jobs]
        for future in as_completed(futures):
            try:
                job, boxes = future.result()
                done += 1
                print(f"  [{done}/{len(jobs)}] {job['path'][-28:]} "
                      f"定位 {len(boxes)}/{len(job['anchors'])}")
            except Exception as err:  # 单张失败不影响其他
                failed.append(str(err)[:120])
                print(f"  失败：{str(err)[:120]}")

    print(f"完成 {done} 张，失败 {len(failed)}，耗时 {time.time() - started:.0f}s")

    if args.verify:
        gold = {g["audit_unit_id"]: g for g in read_jsonl(PUB / "references" / "audit_gold.jsonl")}
        mats = {m["material_id"]: m for unit in inputs for m in unit["materials"]}
        matched, hits = 0, []
        for pred in outputs:
            g = gold.get(pred["audit_unit_id"])
            facts_by_mat = {}
            for e in g["evidence"] if g else []:
                for f in e.get("visible_facts") or []:
                    if f.get("bbox"):
                        facts_by_mat.setdefault(e["material_id"], []).append(f)
            for e in pred.get("evidence") or []:
                if not e.get("material_id") in mats:
                    continue
                m = mats[e["material_id"]]
                image_bytes, mime = read_image(m, PUB / "inputs")
                for anchor in locate.anchors_of(e.get("fact")):
                    boxes = locate.load_boxes(image_bytes, sorted(
                        {a for x in pred.get("evidence") or []
                         if x.get("material_id") == e["material_id"]
                         for a in locate.anchors_of(x.get("fact"))})) or {}
                    box = boxes.get(anchor)
                    if not box:
                        continue
                    for f in facts_by_mat.get(e["material_id"], []):
                        if anchor in f["text"]:
                            matched += 1
                            hits.append(iou(box, f["bbox"]))
                            break
        if hits:
            avg = sum(hits) / len(hits)
            ok = sum(1 for v in hits if v >= 0.5)
            print(f"与官方标注框比对：{matched} 对，平均 IoU {avg:.3f}，IoU>=0.5 占 {ok}/{matched}")
    print(f"缓存目录：{args.out}")


if __name__ == "__main__":
    main()
