"""证据框定位：把「已识别出来的事实」落回图片上的位置。

为什么单独一层：识图那一步（observe）只负责读字，模型不一定会顺手给坐标；
给坐标又是另一次视觉调用的事（模型要按像素找这一行字）。两层分开的好处：

1. 事实层不动。结论只由 facts 决定，加不加框都不改变 label —— 加框不会「顺手改分」。
2. 坐标可以单独缓存、单独复算。没有网关时照样能回放出带框的证据。
3. 定位失败就留空，绝不编造坐标（契约里 bbox 是可选项，瞎给比不给更糟）。

缓存键 = 图片字节 + 这次要定位的文字列表，两者任一变就重新定位。
"""
import hashlib
import json
import os
import re
from pathlib import Path

CACHE_ENV = "O2_BBOX_CACHE"
CACHE_OFF = {"off", "0", "false", "no", "none"}

# 能落到图上的一段具体文字：材料编号、型号、日期
_ANCHORS = (
    re.compile(r"QLAB-\d{6}"),
    re.compile(r"[A-Z]{1,6}-\d{2,8}"),                      # EDU-753 / QL-DL2024A
    re.compile(r"\d{4}-\d{2}-\d{2}"),                       # 2029-01-01
)


def cache_dir():
    raw = os.environ.get(CACHE_ENV)
    if raw is not None and raw.strip().lower() in CACHE_OFF:
        return None
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent.parent / ".bbox_cache"


def anchors_of(fact):
    """从一条事实里抽出「图上应该看得到」的片段。

    归一化的事实是 key=value 形式，value 里才是图上那串字；
    `same_label=true` 这种判断型事实没有可视锚点，直接返回空——它本来就不该有框。
    """
    if not isinstance(fact, str) or not fact:
        return []
    found = []
    for pattern in _ANCHORS:
        for hit in pattern.findall(fact):
            if hit not in found:
                found.append(hit)
    return found


def cache_key(image_bytes, anchors):
    digest = hashlib.sha256()
    digest.update(image_bytes)
    digest.update(b"\0")
    digest.update("\n".join(sorted(anchors)).encode("utf-8"))
    return digest.hexdigest()


def load_boxes(image_bytes, anchors):
    """读定位缓存；没有就返回 None（调用方据此保持「无框」，不去联网）。"""
    root = cache_dir()
    if root is None or not anchors:
        return None
    path = root / f"{cache_key(image_bytes, anchors)}.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    boxes = payload.get("boxes")
    return boxes if isinstance(boxes, dict) else None


def store_boxes(image_bytes, anchors, boxes, model=None):
    root = cache_dir()
    if root is None or not anchors:
        return None
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{cache_key(image_bytes, anchors)}.json"
    payload = {
        "image_sha256": hashlib.sha256(image_bytes).hexdigest(),
        "anchors": sorted(anchors),
        "boxes": boxes,
        "source": "model_locate",
        "model": model,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def attach(record, task, input_dir, read_material):
    """给证据补 bbox。只补缓存里已有的，缺就留空。

    read_material(item, input_dir) -> (bytes, mime)，由 observe 传入，
    避免这里重复实现 PDF 渲染与路径安全校验。
    """
    evidence = record.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return record
    mats = {m["material_id"]: m for m in task.get("materials", [])}
    grouped = {}
    for index, item in enumerate(evidence):
        if isinstance(item, dict) and item.get("material_id") in mats:
            grouped.setdefault(item["material_id"], []).append(index)
    for material_id, indexes in grouped.items():
        anchors = sorted({anchor for i in indexes
                          for anchor in anchors_of(evidence[i].get("fact"))})
        if not anchors:
            continue
        try:
            image_bytes, _ = read_material(mats[material_id], input_dir)
        except Exception:
            continue
        boxes = load_boxes(image_bytes, anchors)
        if not boxes:
            continue
        for i in indexes:
            for anchor in anchors_of(evidence[i].get("fact")):
                box = boxes.get(anchor)
                if isinstance(box, list) and len(box) == 4:
                    evidence[i]["bbox"] = box
                    break
    return record
