# -*- coding: utf-8 -*-
"""材料体检 + 完整性预检 + 待办清单：判定之前的一道闸。

这个模块只做三件不产出标签的事：
1. 看材料本身能不能用（清晰度 / 分辨率 / 曝光 / 重复），能本地算的先本地算，只把
   疑似有问题的图送去模型复看一眼；
2. 看材料齐不齐（按规则原文里的 material_scope / evidence_requirements 反推必需项），
   模型只负责「这张图是什么」和「证明页是否整页四字段齐全」，不判适用性；
3. 把上面两类问题和引擎给出的证据缺口合并成一张可执行的待办单（action / target /
   resolves），供前端直接渲染。

红线不变：不产出 label / applicability / policy_params，不改 13 字段预测。
模型不可用（没配、欠费、限流）时一律降级为本地模式，只报本地能确认的问题，
并在返回里写明 role_source，不假装做过识别。
"""
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    import numpy as np
    from PIL import Image, ImageOps
except Exception:  # noqa: BLE001
    np = None
    Image = None
    ImageOps = None

SCHEMA = "precheck-1"

# 问题码是闭集：只有闭集才能自动生成动作、才能统计“驳回主因”。
ISSUE_ACTIONS = {
    "blur": ("重拍该区域特写",
             "镜头离文字 20cm 内，先点屏幕对焦到文字再拍；别用放大裁切代替近拍"),
    "low_res": ("换原图重传",
                "直接上传手机原图或相机 JPG，不要发微信压缩图、不要截图"),
    "glare": ("换个角度避开反光",
              "关掉顶灯或侧移 30°，让文字不反光再拍；别开闪光灯"),
    "unreadable_text": ("重拍这一页",
                        "确保四边完整、文字正向、整页入画；斜着拍会把边角压扁"),
    "duplicate": ("确认是否重复上传",
                  "这两张看起来是同一张，删掉多余的一张可以省一次识图"),
    "cropped": ("拍全四边",
                "退后一点让包装四个边都进画面，型号常在边角"),
    "occluded": ("移开遮挡物再拍",
                 "手指、胶带、气泡袋挡住的位置需要单独补一张"),
    "wrong_doc_type": ("确认材料类型",
                       "这张看起来不是它声明的类型，换对材料或改归类"),
}
SEVERITY_CN = {"blocking": "必须处理", "warn": "建议处理", "info": "提示"}

ROLE_ENUM = ["packaging_front", "packaging_back", "label_closeup", "certificate",
             "manual", "declaration", "product_photo", "other", "unreadable"]
ROLE_CN = {"packaging_front": "包装正面", "packaging_back": "包装背面",
           "label_closeup": "标签特写", "certificate": "证明文件",
           "manual": "说明书/警示", "declaration": "申报表",
           "product_photo": "商品实拍", "other": "其他", "unreadable": "看不清"}

DECLARATION_FIELDS = {
    "market": ("市场", "在申报里填市场代码（US / EU 等）"),
    "category": ("商品类别", "在申报里填商品类别"),
    "power_mode": ("供电方式", "在申报里填供电方式（可充电 / 插电）"),
    "declared_model": ("申报型号", "在申报里填型号原文，和包装一致"),
    "package_longest_edge_mm": ("包装最长边", "在申报里填实测毫米数，不从照片反推"),
}

BLUR_WARN = float(os.environ.get("O2_PRECHECK_BLUR_WARN") or 140)
BLUR_BLOCK = float(os.environ.get("O2_PRECHECK_BLUR_BLOCK") or 60)
LOW_RES_BLOCK = int(os.environ.get("O2_PRECHECK_LOW_RES_BLOCK") or 540)
LOW_RES_WARN = int(os.environ.get("O2_PRECHECK_LOW_RES_WARN") or 900)

_MODEL_DOWN_UNTIL = 0.0  # 一次 4xx（欠费 / 鉴权 / 限流）后安静十分钟，不拖慢整批


def _hint(code):
    return ISSUE_ACTIONS.get(code, ("按提示补材料", "补一张更清晰的图"))


def _issue(code, severity, why, bbox=None, hint=None, source="local"):
    action, tip = _hint(code)
    return {"code": code, "severity": severity, "why": why,
            "hint": hint or tip, "action": action,
            "bbox": bbox, "source": source}


def _sha256(path):
    import hashlib
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return ""


def _open(path):
    """解码一张图；JPEG 先 draft 降低解码成本，再统一到 RGB。"""
    img = Image.open(path)
    try:
        img.draft("RGB", (1600, 1600))
    except Exception:  # noqa: BLE001
        pass
    img = ImageOps.exif_transpose(img) or img
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    return img


def _sharpness(img):
    """拉普拉斯方差：固定到最长边 1000 再算，阈值才可比。"""
    w, h = img.size
    scale = 1000.0 / max(w, h) if max(w, h) > 1000 else 1.0
    small = img.convert("L").resize((max(1, int(w * scale)), max(1, int(h * scale)))
                                    if scale != 1.0 else (w, h))
    arr = np.asarray(small, dtype=np.float32)
    if arr.size < 9:
        return 0.0
    lap = (-4 * arr[1:-1, 1:-1] + arr[:-2, 1:-1] + arr[2:, 1:-1]
           + arr[1:-1, :-2] + arr[1:-1, 2:])
    return float(lap.var())


def _local_issues(img, item, seen_digests):
    """本地能确认的问题。阈值都可用 O2_PRECHECK_* 覆盖，避免换设备就判错。"""
    issues = []
    w, h = img.size
    short = min(w, h)
    if short < LOW_RES_BLOCK:
        # 分辨率已经不够，再算模糊/曝光没有意义，只会给同一张图叠三条待办
        issues.append(_issue("low_res", "blocking",
                             "最短边只有 %d 像素，文字必然糊" % short))
        return issues
    if short < LOW_RES_WARN:
        issues.append(_issue("low_res", "warn",
                             "短边 %d 像素，小字（型号 / 日期）可能不够" % short))
    if np is not None:
        sharp = _sharpness(img)
        item["sharpness"] = round(sharp, 1)
        if sharp < BLUR_BLOCK:
            issues.append(_issue("blur", "blocking",
                                 "清晰度分 %.0f，明显失焦或手抖" % sharp))
        elif sharp < BLUR_WARN:
            issues.append(_issue("blur", "warn",
                                 "清晰度分 %.0f，小字可能读不稳" % sharp))
        gray = np.asarray(img.convert("L"), dtype=np.float32)
        mean, std = float(gray.mean()), float(gray.std())
        item["mean"] = round(mean, 1)
        if mean >= 236 and std <= 10:
            issues.append(_issue("glare", "blocking",
                                 "画面接近全白（均值 %.0f），过曝或强反光" % mean))
        elif mean >= 225 and std <= 18:
            issues.append(_issue("glare", "warn",
                                 "偏亮（均值 %.0f），文字对比度低" % mean))
        digest = item.get("sha256") or ""
        if digest:
            for other_id, other_digest in seen_digests:
                if digest == other_digest:
                    issues.append(_issue("duplicate", "warn",
                                         "和 %s 是同一个文件" % other_id))
                    break
            seen_digests.append((item["material_id"], digest))
    return issues


def _declared_role(role):
    text = str(role or "").lower().strip()
    # 上传页给的 "package_photos" 是笼统归类，等于没选：当成未知，不据此报缺件
    if text in ("", "package_photos", "package", "photos", "other", "unknown"):
        return ""
    for key, value in (("label", "label_closeup"), ("tag", "label_closeup"),
                       ("cert", "certificate"), ("report", "certificate"),
                       ("manual", "manual"), ("instruct", "manual"),
                       ("front", "packaging_front"), ("back", "packaging_back"),
                       ("package", "packaging_front"), ("product", "product_photo")):
        if key in text:
            return value
    return ""


def _data_url(path, max_side=900, quality=80):
    img = _open(path)
    w, h = img.size
    scale = min(1.0, max_side / float(max(w, h)))
    if scale < 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))))
    buf = __import__("io").BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _model_roles(items, timeout=40):
    """一次调用给整批材料归类并把“看不清”的图挑出来；失败一律返回空。"""
    global _MODEL_DOWN_UNTIL
    if time.time() < _MODEL_DOWN_UNTIL:
        return {}, "cooldown"
    if os.environ.get("O2_PRECHECK_MODEL", "auto").lower() in ("0", "off", "false"):
        return {}, "disabled"
    base = os.environ.get("OPENAI_BASE_URL") or ""
    key = os.environ.get("OPENAI_API_KEY") or ""
    model = os.environ.get("O2_MODEL") or ""
    if not (base and key and model) or "mock" in model.lower() or "127.0.0.1" in base:
        return {}, "not_configured"
    usable = [i for i in items if i.get("path") and i.get("readable_image")][:8]
    if not usable:
        return {}, "no_image"
    content = [{"type": "text", "text":
                "你在做商品审核材料的初步体检，不判断合规结论。逐个材料给出：\n"
                "role 只能取 %s；readable=false 表示文字区域模糊/过曝/被遮挡到读不出；\n"
                "issues 只能取 blur / glare / cropped / occluded / unreadable_text / "
                "wrong_doc_type 之一，没问题给空数组。\n"
                "同时给 model_no：图里可读的型号原文（如 EDU-753），没有或读不清给空字符串。\n"
                "只返回 JSON：{\"materials\":[{\"material_id\":\"m1\",\"role\":\"label_closeup\","
                "\"readable\":true,\"model_no\":\"EDU-753\",\"issues\":[],"
                "\"note\":\"型号区在画面右下，字偏小\"}]}"
                % "|".join(ROLE_ENUM)}]
    for item in usable:
        content.append({"type": "text", "text": "material_id=%s page=%s 声明类型=%s" % (
            item["material_id"], item.get("page_index"), item.get("role") or "未声明")})
        try:
            content.append({"type": "image_url",
                            "image_url": {"url": _data_url(item["path"])}})
        except Exception:  # noqa: BLE001
            continue
    body = {"model": model, "messages": [{"role": "user", "content": content}],
            "temperature": 0, "max_tokens": 900}
    request = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    started = time.time()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as err:
        # 欠费 / 鉴权 / 限流：十分钟内不再尝试，别让每次体检都白等一次超时
        if err.code in (400, 401, 402, 403, 429):
            _MODEL_DOWN_UNTIL = time.time() + 600
        _record(model, base, started, False, err.code, "precheck")
        return {}, "error_%s" % err.code
    except Exception as err:  # noqa: BLE001
        _record(model, base, started, False, None, "precheck", type(err).__name__)
        return {}, "error"
    text = str((((payload.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
    _record(model, base, started, True, 200, "precheck", payload=payload)
    try:
        start, end = text.find("{"), text.rfind("}")
        data = json.loads(text[start:end + 1])
    except (ValueError, TypeError):
        return {}, "bad_json"
    out = {}
    for row in data.get("materials") or []:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("material_id") or "")
        if mid:
            out[mid] = row
    return out, "model"


def _record(model, base, started, ok, status, source, error=None, payload=None):
    try:
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent / "policy"))
        import model_api
        usage = model_api._usage_of(payload) if payload else (0, 0, 0)
        model_api.record_usage({
            "model": model, "host": base.split("//")[-1].split("/")[0],
            "prompt_tokens": usage[0], "completion_tokens": usage[1],
            "total_tokens": usage[2], "images": 1 if payload else 0,
            "ok": bool(ok), "status": status, "source": source,
            "latency_ms": int((time.time() - started) * 1000),
            **({"error": error} if error else {})})
    except Exception:  # noqa: BLE001
        pass


def _need_of(text):
    text = str(text or "")
    if any(k in text for k in ("证明", "检测报告", "证书", "有效期", "作废", "签发")):
        return "certificate"
    if any(k in text for k in ("说明书", "警示", "语言", "文案")):
        return "manual"
    if any(k in text for k in ("型号", "标签", "编号", "附签", "载体", "同一标签", "主视图区")):
        return "label_closeup"
    if any(k in text for k in ("包装", "四边", "外观", "正面", "背面", "实物")):
        return "packaging_front"
    return ""


NEED_CN = {"certificate": "证明文件（整页、含型号与有效期）",
           "label_closeup": "标签特写（型号 / 编号逐字可读）",
           "packaging_front": "包装实拍（四边完整、不裁切）",
           "manual": "说明书或警示文案页"}


def required_items(policies, rule_keys=None):
    """从规则原文反推必需材料；同一类只留一条，带上是哪些规则要的。"""
    needs = {}
    for key, policy in (policies or {}).items():
        if rule_keys and key not in rule_keys:
            continue
        sop = policy.get("sop") or {}
        scope = sop.get("material_scope") or ""
        quotes = " ".join(policy.get("source_quotes") or [])
        need = _need_of(scope) or _need_of(quotes)
        if not need:
            continue
        entry = needs.setdefault(need, {"item": NEED_CN.get(need, need), "need": need,
                                        "because_rule_ids": [], "scope": str(scope)[:80]})
        rid = str(policy.get("rule_id") or key.split("@")[0])
        if rid not in entry["because_rule_ids"]:
            entry["because_rule_ids"].append(rid)
    return list(needs.values())


KIND_RANK = {"identity": 0, "conflict": 1, "material": 2, "gap": 3, "missing": 4}


def _action_key(text):
    return re.sub(r"「.*?」|\s+", "", str(text or ""))


def merge_tasks(pre, gaps=None):
    """把体检待办整理成一张清单：同动作合并、身份缺口排最前、规则号并进 resolves。

    证据缺口在 precheck 里已经并进来了（kind=gap / identity），这里只做排序与去重，
    避免同一条缺口出现两次。
    """
    items = []
    for task in (pre or {}).get("tasks") or []:
        kind = task.get("kind") if task.get("kind") in ("identity", "material", "gap", "missing", "conflict") else "material"
        row = dict(task, kind=kind)
        row.pop("_key", None)
        items.append(row)
    merged, index = [], {}
    for item in items:
        key = _action_key(item.get("action"))
        if key in index:
            got = merged[index[key]]
            got["resolves"] = sorted(set((got.get("resolves") or []) + (item.get("resolves") or [])))
            got["blocking"] = bool(got.get("blocking") or item.get("blocking"))
            if not got.get("why") and item.get("why"):
                got["why"] = item["why"]
            continue
        index[key] = len(merged)
        merged.append(item)
    merged.sort(key=lambda x: (KIND_RANK.get(x.get("kind"), 9), 0 if x.get("blocking") else 1))
    for i, item in enumerate(merged, 1):
        item["id"] = "t%d" % i
    return merged


def analyze(materials, declaration=None, policies=None, rule_keys=None,
            gaps=None, assets_root=None, url_of=None, use_model=True):
    """一次性体检：materials 需含 material_id / page_index / path（或 relative_path）。"""
    started = time.time()
    out = {"schema": SCHEMA, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "mode": "local", "role_source": "none", "materials": [], "missing": [],
           "tasks": [], "summary": {"blocking": 0, "warn": 0, "ready": False},
           "notes": []}
    items, seen = [], []
    for material in materials or []:
        path = material.get("path")
        if not path and material.get("relative_path") and assets_root:
            candidate = Path(assets_root) / Path(material["relative_path"]).name
            path = candidate if candidate.is_file() else Path(assets_root) / material["relative_path"]
        item = {"material_id": str(material.get("material_id") or ""),
                "page_index": material.get("page_index") or 1,
                "role": material.get("role") or "",
                "url": (url_of or {}).get(str(material.get("material_id")), "") or material.get("url", ""),
                "path": str(path) if path else "", "size": None, "sharpness": None,
                "mean": None, "sha256": "", "issues": [], "usable": True,
                "readable_image": False}
        issues = []
        if Image is None or np is None:
            out["notes"].append("本地图像库不可用：只做完整性检查，不做清晰度判断")
        elif item["path"]:
            try:
                item["sha256"] = _sha256(item["path"])
                img = _open(item["path"])
                item["size"] = list(img.size)
                item["readable_image"] = True
                issues = _local_issues(img, item, seen)
            except Exception as error:  # noqa: BLE001
                issues = [_issue("unreadable_text", "blocking",
                                 "这张图打不开（%s）" % type(error).__name__)]
        item["issues"] = issues
        items.append(item)

    # 模型复看：只补本地判断不了的部分（角色、文字是否读得出），不覆盖本地问题
    if use_model and items:
        roles, source = _model_roles(items)
        out["role_source"] = source
        if source != "model":
            out["notes"].append({
                "not_configured": "识图网关未配置，这次只做了本地体检",
                "disabled": "已按开关跳过模型复看",
                "cooldown": "识图网关刚报过错（多半是欠费或未开通），10 分钟内不再调模型，只做本地体检",
                "no_image": "这批材料没有可解码的图片",
            }.get(source, "识图网关暂时不可用，已降级为本地体检"
                      "（清晰度与分辨率照查，材料类型这次没识别）"))
        for item in items:
            row = roles.get(item["material_id"]) or {}
            role = str(row.get("role") or "")
            if role in ROLE_ENUM and role != "other":
                item["role_model"] = role
            model_no = str(row.get("model_no") or "").strip()
            if model_no and len(model_no) <= 32:
                item["model_no"] = model_no
            for code in row.get("issues") or []:
                if code in ISSUE_ACTIONS and not any(i["code"] == code for i in item["issues"]):
                    item["issues"].append(_issue(code, "warn" if code == "duplicate" else "blocking",
                                                 "模型复看：%s" % (row.get("note") or "该区域读不出"),
                                                 source="model"))
            if row.get("readable") is False and not any(i["code"] == "unreadable_text"
                                                        for i in item["issues"]):
                item["issues"].append(_issue("unreadable_text", "blocking",
                                             "模型复看：%s" % (row.get("note") or "文字区域读不出"),
                                             source="model"))

    for item in items:
        item["usable"] = not any(i["severity"] == "blocking" for i in item["issues"])
        out["materials"].append({k: v for k, v in item.items()
                                 if k not in ("path", "readable_image", "sha256")} | {"issues":
                                 sorted(item["issues"], key=lambda i: i["severity"] != "blocking")})

    # 材料齐不齐：角色来源如实标注（模型 > 商家声明 > 未知）
    roles_present = {i.get("role_model") or _declared_role(i.get("role")) for i in items}
    roles_present.discard("")
    if out["role_source"] == "model":
        out["role_source"] = "model"
    elif roles_present:
        out["role_source"] = "declared"
        out["notes"].append("材料类型是按上传时选的归类判断的，没有模型复看，可能认错")
    else:
        out["role_source"] = "none"
        out["notes"].append("这批材料没识别出类型（上传时没选具体归类），"
                            "完整性只查了申报字段；不会因为认不出就判缺件")
    for need in required_items(policies, rule_keys):
        if roles_present and need["need"] not in roles_present \
                and need["need"] != "manual":
            out["missing"].append({"item": need["item"], "need": need["need"],
                                   "because_rule_ids": need["because_rule_ids"],
                                   "scope": need["scope"], "can_resolve": True,
                                   "severity": "blocking",
                                   "action": "补交%s" % need["item"],
                                   "hint": "按规则「%s」补一张/一页，四边完整、字能逐字读" % need["item"]})
    declared = declaration or {}
    for key, (label, tip) in DECLARATION_FIELDS.items():
        value = declared.get(key)
        if value in (None, "", [], {}):
            out["missing"].append({"item": label, "need": "declaration_field",
                                   "because_rule_ids": [], "can_resolve": True,
                                   "severity": "warn", "action": "申报里补「%s」" % label,
                                   "hint": tip})
    expected = declared.get("expected_page_count")
    cert_pages = sum(1 for i in items if (i.get("role_model") or _declared_role(i.get("role"))
                                          or _declared_role(i.get("role"))) == "certificate")
    if isinstance(expected, int) and expected > 0 and cert_pages and cert_pages < expected:
        out["missing"].append({"item": "证明文件页数", "need": "certificate",
                               "because_rule_ids": [], "can_resolve": True,
                               "severity": "blocking", "action": "补交证明文件缺的 %d 页"
                               % (expected - cert_pages),
                               "hint": "整页扫描，别只拍上半页"})

    # 待办单：材料问题 + 缺材料 + 引擎的证据缺口，去重后按“必须处理”优先
    tasks, keys_seen = [], set()

    def add(action, why, target=None, resolves=None, blocking=False, kind="material", hint=""):
        key = (action, (target or {}).get("material_id"), kind)
        for existing in tasks:
            if existing["_key"] == key:
                # 同一动作被多条规则分别提到时合成一条，规则号并进 resolves
                for rid in resolves or []:
                    if rid and rid not in existing["resolves"]:
                        existing["resolves"].append(rid)
                existing["blocking"] = existing["blocking"] or bool(blocking)
                return
        tasks.append({"id": "t%d" % (len(tasks) + 1), "_key": key, "kind": kind,
                      "action": action, "why": why, "hint": hint, "target": target or {},
                      "resolves": list(resolves or []), "blocking": bool(blocking)})

    for item in items:
        for issue in item["issues"]:
            add(issue["action"], "%s · %s" % (item["material_id"], issue["why"]),
                {"material_id": item["material_id"], "page": item["page_index"],
                 "bbox": issue.get("bbox"), "url": item.get("url") or ""},
                blocking=issue["severity"] == "blocking", hint=issue["hint"])
    for miss in out["missing"]:
        add(miss["action"], miss["item"] + ("（规则 %s 需要）" % "、".join(miss["because_rule_ids"])
                                           if miss["because_rule_ids"] else ""),
            resolves=miss["because_rule_ids"], blocking=miss["severity"] == "blocking",
            kind="missing", hint=miss["hint"])
    for gap in gaps or []:
        detail = (gap or {}).get("gap") or {}
        if not detail.get("can_resolve"):
            continue
        rid = str(gap.get("rule_id") or "")
        for entry in detail.get("missing") or []:
            supply = entry.get("supply") or entry.get("label") or ""
            if not supply:
                continue
            add(supply, "%s 判不了，缺：%s" % (rid, entry.get("label") or supply),
                resolves=[rid] if rid else [],
                blocking=str(gap.get("label")) == "ambiguous",
                kind="identity" if entry.get("item") == "identity_gap" else "gap")

    # 多文档对照：同一件里不同材料的型号必须一致；不一致先让商家确认，
    # 否则后面按哪个型号判断都可能踩错规则。
    model_map = {}
    for item in items:
        role = item.get("role_model") or _declared_role(item.get("role")) or ""
        if role == "certificate":
            continue  # 证明文件可能覆盖多个型号，不拿它和包装标签互相对照
        no = str(item.get("model_no") or "").strip()
        if no:
            model_map.setdefault(no.lower(), {"model": no, "ids": []})["ids"].append(
                str(item.get("material_id") or ""))
    if len(model_map) > 1:
        shown = "；".join("%s ← %s" % (v["model"], "、".join(v["ids"]))
                         for v in model_map.values())
        first_item = next((i for i in items if str(i.get("model_no") or "").strip()), {})
        add("确认这一件到底是哪一个型号",
            "多份材料读到不同型号：" + shown,
            target={"material_id": first_item.get("material_id"),
                    "page": first_item.get("page_index"),
                    "url": first_item.get("url") or ""},
            blocking=True, kind="conflict",
            hint="把同一件只保留一个型号的包装/标签；多型号套装的，拆成多件分别提交")
    declared_model = str((declaration or {}).get("declared_model") or "").strip()
    if declared_model and model_map:
        different = [v for v in model_map.values()
                     if v["model"].lower() != declared_model.lower()]
        if different and len(model_map) == 1:
            v = different[0]
            add("确认图中型号与申报型号是否一致",
                "申报是 %s，材料读到 %s（%s）" % (declared_model, v["model"],
                                                   "、".join(v["ids"])),
                target={"material_id": v["ids"][0]},
                blocking=True, kind="conflict",
                hint="型号写法要逐字一致；不一致就改申报或换成本件的包装/标签")
    tasks.sort(key=lambda t: (not t["blocking"], t["kind"] != "material"))
    for index, task in enumerate(tasks, 1):
        task["id"] = "t%d" % index
        task.pop("_key", None)
    out["tasks"] = tasks
    out["summary"] = {
        "blocking": sum(1 for t in tasks if t["blocking"]),
        "warn": sum(1 for t in tasks if not t["blocking"]),
        "ready": not any(t["blocking"] for t in tasks),
        "materials": len(items),
        "unusable": sum(1 for i in items if not i["usable"]),
    }
    out["mode"] = "model" if out["role_source"] == "model" else "local"
    out["ms"] = round((time.time() - started) * 1000, 1)
    return out
