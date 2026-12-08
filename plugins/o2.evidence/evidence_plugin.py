# -*- coding: utf-8 -*-
"""
插件二：证据依据（L-FUNC-10 ~ 12）

两件事严格分开：
  ① 引用是否成立（L-FUNC-10 / 11）——材料存在吗、页码在范围内吗、bbox 合法吗
  ② 内容是否支持结论（L-FUNC-12）——fact 里的东西，材料里真的有吗

核心纪律：**绝不因为文件存在就报 grounded=true。**
无法核验（纯图片无 OCR、PDF 抽不出文字）时如实记 unverifiable，
宁可少报一条已核验，也不虚报一条已支持。
"""
import hashlib
import json
import os
import re

PLUGIN_ID = "o2.evidence"
PLUGIN_VERSION = "1.0.0"
SCHEMA_VERSION = "1.3.1"

_CJK = re.compile(r"[\u4e00-\u9fff]{2,}")
_ALNUM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,}")


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _bbox_ok(b):
    if not isinstance(b, (list, tuple)) or len(b) != 4:
        return False
    for v in b:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        if v != v or v in (float("inf"), float("-inf")) or not (0.0 <= float(v) <= 1.0):
            return False
    x1, y1, x2, y2 = (float(v) for v in b)
    return x1 < x2 and y1 < y2


def _tokens(text):
    """抽取可核对的片段：2 字以上中文串、2 字符以上字母数字串。"""
    t = str(text or "")
    return [s for s in _CJK.findall(t)] + [s.lower() for s in _ALNUM.findall(t)]


# 「硬字面」：能拿去跟图片文字层逐字对的东西——编号、带数字的型号、日期
_HARD = (
    re.compile(r"QLAB-\d{6}"),
    re.compile(r"[A-Za-z]{1,6}-\d{2,8}"),
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\d{5,}"),
)
# 判断型表述：说「没有」「同一」「位于」这类，靠比对字面验不了，只能看图理解
_VERDICT_WORDS = ("未见", "没有", "未出现", "无“", "同一", "位于", "=true", "=false")


def _hard_literals(fact):
    """能从图上逐字对上的片段；一个都没有就是判断型事实，不该报 supported/unsupported。"""
    found = []
    for pattern in _HARD:
        for hit in pattern.findall(str(fact or "")):
            if hit not in found:
                found.append(hit)
    return found


def _resolve(rel_path, base):
    if not rel_path or not base:
        return None
    p = os.path.normpath(os.path.join(base, rel_path))
    return p if os.path.exists(p) else None


def _ocr_root(explicit):
    """图片文字层的缓存目录：显式传入 > 环境变量 > 仓库 policy/.ocr_cache。"""
    if explicit:
        return explicit
    env = os.environ.get("O2_OCR_CACHE")
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(os.path.dirname(here)), "policy", ".ocr_cache")


def _image_text(path, ocr_root):
    """读事先转写好的图片文字层（tools/build_ocr_cache.py 产出）。

    只读缓存：没有这张图就返回 None，绝不在这里联网，也不假装看见过。
    """
    root = _ocr_root(ocr_root)
    if not root or not os.path.isdir(root):
        return None
    try:
        raw = open(path, "rb").read()
    except OSError:
        return None
    cache = os.path.join(root, hashlib.sha256(raw).hexdigest() + ".json")
    if not os.path.isfile(cache):
        return None
    try:
        payload = json.load(open(cache, encoding="utf-8"))
    except (OSError, ValueError):
        return None
    text = payload.get("text")
    return text if isinstance(text, str) and text.strip() else None


def _pdf_text(path, page_index):
    """尽力抽取 PDF 某页文本；抽不到返回 None（表示不可核验，不是不支持）。"""
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError:
        try:
            from PyPDF2 import PdfReader  # type: ignore
        except ImportError:
            return None
    try:
        reader = PdfReader(path)
        if page_index < 1 or page_index > len(reader.pages):
            return None
        return reader.pages[page_index - 1].extract_text() or ""
    except Exception:
        return None


def _content_supported(fact, material, page_index, base, ocr_root=None):
    """
    返回 ('supported' | 'unsupported' | 'unverifiable', 说明)
    只有拿到可读文本时才敢下 supported / unsupported 结论。
    """
    path = _resolve(material.get("relative_path"), base)
    if not path:
        return "unverifiable", "材料文件未随任务提供，无法读取内容"

    mt = str(material.get("media_type") or "")
    if mt.startswith("image/"):
        # 位图本身没有文本层；有事先转写好的文字层就据此判断，没有就如实说不可核验
        text = _image_text(path, ocr_root)
        if text is None:
            return "unverifiable", "位图无文字层（未转写），无法核验内容"
        hard = _hard_literals(fact)
        if not hard:
            return "unverifiable", "判断型事实，图上没有可逐字对上的编号/日期"
        low = text.lower()
        hit = [t for t in hard if t.lower() in low]
        if hit:
            return "supported", "文字层命中：" + "、".join(hit[:3])
        toks = _tokens(fact)
        if any(t.lower() in low for t in toks):
            return "supported", "文字层命中片段"
        if len(re.findall(r"[\u4e00-\u9fff]", text)) < 10:
            return "unverifiable", "文字层过短（可能没转全），不下结论"
        return "unsupported", "文字层不含 fact 里的编号/日期"
        low = text.lower()
        hit = [t for t in toks if t.lower() in low]
        if hit:
            return "supported", "文字层命中：" + "、".join(hit[:3])
        return "unsupported", "文字层不含 fact 中任何可核对片段"

    if mt == "application/pdf":
        text = _pdf_text(path, page_index)
        if text is None:
            return "unverifiable", "PDF 无法解析或该页无文本层"
        if not text.strip():
            return "unverifiable", "该页无可提取文本（扫描件）"
        low = text.lower()
        toks = _tokens(fact)
        if not toks:
            return "unverifiable", "fact 中没有可核对的片段"
        hit = [t for t in toks if t.lower() in low]
        if hit:
            return "supported", "命中：" + "、".join(hit[:3])
        if not _hard_literals(fact):
            return "unverifiable", "判断型事实，无法靠字面比对"
        return "unsupported", "该页文本不含 fact 里的编号/日期"

    return "unverifiable", "不支持的材料类型"


def evaluate(inputs, outputs, references, context):
    ctx = context or {}
    base = ctx.get("assets_root") or ctx.get("data_root")
    units = {t["audit_unit_id"]: t for t in inputs}

    ocr_root = ctx.get("ocr_root")
    total = 0
    text_layer = 0
    cnt = {
        "material_missing": 0, "page_out_of_range": 0, "bbox_invalid": 0,
        "fact_empty": 0, "unit_unknown": 0,
        "supported": 0, "unsupported": 0, "unverifiable": 0,
        "with_bbox": 0,
    }
    diagnostics = []
    errors = []

    for p in outputs:
        uid = p.get("audit_unit_id") if isinstance(p, dict) else None
        task = units.get(uid)
        if task is None:
            cnt["unit_unknown"] += 1
            diagnostics.append({"audit_unit_id": uid, "issues": ["audit_unit_unknown"]})
            continue

        mats = {m["material_id"]: m for m in task.get("materials", [])}
        ev = p.get("evidence") if isinstance(p.get("evidence"), list) else []
        unit_issues = []

        for i, e in enumerate(ev):
            total += 1
            if not isinstance(e, dict):
                cnt["material_missing"] += 1
                unit_issues.append(f"evidence[{i}]:not_an_object")
                continue

            mid = e.get("material_id")
            mat = mats.get(mid)
            if mat is None:
                # 引用不存在：单列，不并进「坐标错」
                cnt["material_missing"] += 1
                unit_issues.append(f"evidence[{i}]:material_not_found:{mid}")
                continue

            page = e.get("page_index")
            page_ok = _is_int(page) and page >= 1
            if page_ok and str(mat.get("media_type", "")).startswith("image/"):
                page_ok = page == 1  # 单张图片的源页只能是 1
            if not page_ok:
                cnt["page_out_of_range"] += 1
                unit_issues.append(f"evidence[{i}]:page_out_of_range:{page!r}")

            if e.get("bbox") is not None:
                if _bbox_ok(e["bbox"]):
                    cnt["with_bbox"] += 1
                else:
                    cnt["bbox_invalid"] += 1
                    unit_issues.append(f"evidence[{i}]:bbox_invalid")

            fact = e.get("fact")
            if not isinstance(fact, str) or not fact.strip():
                cnt["fact_empty"] += 1
                unit_issues.append(f"evidence[{i}]:fact_empty")
                continue

            verdict, why = _content_supported(fact, mat, page if page_ok else 1, base, ocr_root)
            if verdict != "unverifiable":
                text_layer += 1
            cnt[verdict] += 1
            if verdict == "unsupported":
                unit_issues.append(f"evidence[{i}]:content_unsupported")
            elif verdict == "unverifiable":
                unit_issues.append(f"evidence[{i}]:unverifiable")

        diagnostics.append({
            "audit_unit_id": uid,
            "issues": unit_issues,
            "evidence_total": len(ev),
        })

    def rate(num, den):
        return (num / den) if den else None

    structural_bad = cnt["material_missing"] + cnt["page_out_of_range"] + cnt["bbox_invalid"] + cnt["fact_empty"]
    verified = cnt["supported"] + cnt["unsupported"]

    metrics = {
        "evidence_total": total,
        # ① 引用是否成立
        "reference_validity_rate": rate(total - structural_bad, total),
        "material_missing_count": cnt["material_missing"],
        "page_out_of_range_count": cnt["page_out_of_range"],
        "bbox_invalid_count": cnt["bbox_invalid"],
        "fact_empty_count": cnt["fact_empty"],
        # ② 内容是否被支持：分母只算「真的核验过」的
        "content_verified_count": verified,
        "verification_coverage": rate(verified, total),   # 核验覆盖率：核验过的占全部证据
        "grounded_rate": rate(cnt["supported"], verified),  # 已核验证据支持率：只对核验过的下结论
        "content_unsupported_count": cnt["unsupported"],
        # ③ 能不能定位：证据带框的比例（框合法才算）
        "bbox_coverage": rate(cnt["with_bbox"], total),
        # ④ 这次判断是不是靠在文字层上（图片转写 → 真去核对了内容）
        "text_layer_used": text_layer,
        # ③ 诚实计数：核验不了多少条，就不该假装核验过
        "unverifiable_count": cnt["unverifiable"],
        "grounded_claim_without_verification": 0,
    }

    if not base:
        errors.append({
            "code": "assets_root_not_provided",
            "detail": "未提供 materials 的根目录，内容核验全部降级为 unverifiable；引用结构校验不受影响",
        })
    if total == 0:
        errors.append({
            "code": "no_evidence_items",
            "detail": "输出中没有任何证据项，无法评估证据依据",
        })

    return {
        "plugin_id": PLUGIN_ID,
        "plugin_version": PLUGIN_VERSION,
        "input_schema_version": SCHEMA_VERSION,
        "metrics": metrics,
        "diagnostics": diagnostics,
        "errors": errors,
    }
