"""Check evidence references and verify literal facts when readable text is available."""

import csv
import io
import json
import re
import shutil
import stat
import subprocess
import unicodedata
from collections import Counter
from pathlib import Path

PLUGIN_ID = "o2.evidence"
PLUGIN_VERSION = "1.1.0"
SCHEMA_VERSION = "1.3.1"

_OUT_OF_RANGE = object()
_EVIDENCE_FIELDS = {"material_id", "page_index", "fact", "bbox", "rule_quote"}
_REQUIRED = {"material_id", "page_index", "fact"}


def _integer(value):
    return type(value) is int and value >= 1


def _nonempty(value, limit=16384):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def _bbox_ok(box):
    return (isinstance(box, list) and len(box) == 4
            and all(type(v) in (int, float) and 0 <= v <= 1 for v in box)
            and box[0] < box[2] and box[1] < box[3])


def _resolve(relative_path, base):
    if not base:
        return None, "assets_root_not_provided"
    if not _nonempty(relative_path, 4096) or any(c in relative_path for c in ("\\", "\x00", ":")):
        return None, "invalid_material_path"
    parts = relative_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None, "invalid_material_path"
    path = base
    try:
        for part in parts:
            path /= part
            if path.is_symlink():
                return None, "invalid_material_path"
        if not stat.S_ISREG(path.stat().st_mode):
            return None, "invalid_material_path"
    except FileNotFoundError:
        return None, "material_file_missing"
    except OSError:
        return None, "material_file_unreadable"
    return path, None


def _pdf_text(path, page_index):
    """Return None for unreadable pages and a distinct value for proven wrong pages."""
    try:
        from pypdf import PdfReader
    except ImportError:
        try:
            from PyPDF2 import PdfReader
        except ImportError:
            return None
    try:
        reader = PdfReader(path)
        if page_index > len(reader.pages):
            return _OUT_OF_RANGE
        return reader.pages[page_index - 1].extract_text()
    except Exception:
        return None


def _normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _contains_fact(text, fact):
    """Match the complete normalized claim with text boundaries."""
    wanted = _normalize(fact)
    if not wanted:
        return False
    pattern = re.escape(wanted)
    for edge, at_start in ((wanted[0], True), (wanted[-1], False)):
        boundary = r"[\u3400-\u9fff]" if re.fullmatch(r"[\u3400-\u9fff]", edge) else r"[A-Za-z0-9_-]"
        if re.fullmatch(boundary, edge):
            pattern = (r"(?<!" + boundary + ")" + pattern if at_start else
                       pattern + r"(?!" + boundary + ")")
    return re.search(pattern, _normalize(text)) is not None


def _ocr_page(executable, path, language):
    """Read Tesseract's OCR with positions so a claimed box can be checked."""
    try:
        result = subprocess.run(
            [executable, str(path), "stdout", "-l", language, "tsv"],
            capture_output=True, encoding="utf-8", check=True, timeout=5,
        )
        words = []
        width = height = 0
        for row in csv.DictReader(io.StringIO(result.stdout), delimiter="\t"):
            if row["level"] == "1":
                width, height = int(row["width"]), int(row["height"])
            if row["level"] != "5" or not row["text"].strip() or not 70 <= float(row["conf"]) <= 100:
                continue
            left, top, w, h = (int(row[k]) for k in ("left", "top", "width", "height"))
            if not (0 <= left < left + w <= width and 0 <= top < top + h <= height):
                continue
            box = (left / width, top / height, (left + w) / width, (top + h) / height)
            line = tuple(row[k] for k in ("block_num", "par_num", "line_num"))
            words.append((line, row["text"], box))
        return words
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return None


def _ocr_text(words, box):
    lines = {}
    for line, text, (x1, y1, x2, y2) in words:
        # Keep gaps between excluded words so partial spans cannot join into a new claim.
        inside = box is None or (box[0] <= x1 < x2 <= box[2] and box[1] <= y1 < y2 <= box[3])
        lines.setdefault(line, []).append(text if inside else "\x00")
    return [" ".join(tokens) for tokens in lines.values()]


def _reference_issues(item, materials, seen):
    if not isinstance(item, dict):
        return ["invalid_evidence_fields"]
    issues = []
    if not _REQUIRED <= item.keys() or item.keys() - _EVIDENCE_FIELDS:
        issues.append("invalid_evidence_fields")
    mid, page = item.get("material_id"), item.get("page_index")
    material = materials.get(mid) if _nonempty(mid, 128) else None
    if material is None:
        issues.append("material_not_found")
    if not _integer(page) or (material is not None and page != material.get("page_index")):
        issues.append("page_out_of_range")
    if "bbox" in item and not _bbox_ok(item["bbox"]):
        issues.append("bbox_invalid")
    if not _nonempty(item.get("fact")):
        issues.append("fact_empty")
    if "rule_quote" in item and not _nonempty(item["rule_quote"]):
        issues.append("blank_rule_quote")
    if not issues:
        signature = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if signature in seen:
            issues.append("duplicate_evidence")
        seen.add(signature)
    return issues


def evaluate(inputs, outputs, references, context):
    ctx = context or {}
    root = ctx.get("assets_root") or ctx.get("data_root")
    base = Path(root).resolve() if root else None
    use_ocr = ctx.get("ocr") == "tesseract"
    executable = shutil.which("tesseract") if use_ocr else None
    materials_by_unit = {
        task["audit_unit_id"]: {m["material_id"]: m for m in task.get("materials", [])}
        for task in inputs
    }
    cached_pages, cached_ocr = {}, {}
    counts, diagnostics, errors = Counter(), [], []
    if base is None:
        errors.append({"code": "assets_root_not_provided"})
    if use_ocr and executable is None:
        errors.append({"code": "ocr_backend_unavailable", "detail": "找不到 Tesseract"})

    def verify(item, material):
        path, reason = _resolve(material.get("relative_path"), base)
        if reason:
            return "unverifiable", reason
        media = material.get("media_type")
        box, fact = item.get("bbox"), item["fact"]
        if media == "application/pdf":
            key = (path, item["page_index"])
            if key not in cached_pages:
                cached_pages[key] = _pdf_text(*key)
            page_text = cached_pages[key]
            if page_text is _OUT_OF_RANGE:
                return "not_evaluated", "page_out_of_range"
            if not page_text or not page_text.strip():
                return "unverifiable", "pdf_text_unavailable"
            if box is not None:
                return "unverifiable", "pdf_text_has_no_coordinates"
            if _contains_fact(page_text, fact):
                return "supported", "exact_fact_in_pdf"
            return "unsupported", "fact_not_found_in_pdf"
        if media in ("image/png", "image/jpeg"):
            if not executable:
                return "unverifiable", "ocr_backend_unavailable" if use_ocr else "ocr_disabled"
            if path not in cached_ocr:
                cached_ocr[path] = _ocr_page(executable, path, ctx.get("ocr_lang") or "eng")
            words = cached_ocr[path]
            if words is None:
                return "unverifiable", "ocr_failed"
            if any(_contains_fact(line, fact) for line in _ocr_text(words, box)):
                return "supported", "exact_fact_in_ocr"
            return "unverifiable", "fact_not_confirmed_by_ocr"
        return "unverifiable", "unsupported_media_type"

    for prediction in outputs:
        uid = prediction.get("audit_unit_id") if isinstance(prediction, dict) else None
        materials = materials_by_unit.get(uid) if isinstance(uid, str) else None
        if materials is None:
            counts["unit_unknown"] += 1
            diagnostics.append({"audit_unit_id": uid, "issues": ["audit_unit_unknown"]})
            continue
        items = prediction.get("evidence")
        if not isinstance(items, list):
            counts["invalid_evidence_array"] += 1
            diagnostics.append({"audit_unit_id": uid, "issues": ["invalid_evidence_array"]})
            continue
        entries, unit_issues, seen = [], [], set()
        for index, item in enumerate(items):
            issues = _reference_issues(item, materials, seen)
            state, reason = ("not_evaluated", "invalid_reference") if issues else verify(
                item, materials[item["material_id"]])
            if reason == "page_out_of_range":
                issues.append(reason)
            counts.update(issues)
            counts["evidence_total"] += 1
            counts["reference_invalid"] += bool(issues)
            counts["bbox_localized"] += not issues and "bbox" in item
            counts[state] += 1
            if reason in {"material_file_missing", "invalid_material_path"}:
                counts[reason] += 1
            unit_issues.extend(f"evidence[{index}]:{code}" for code in issues)
            if state in {"unsupported", "unverifiable"}:
                unit_issues.append(f"evidence[{index}]:{state}")
            entries.append({"index": index, "issues": issues, "content_status": state,
                            "content_reason": reason})
        diagnostics.append({"audit_unit_id": uid, "issues": unit_issues,
                            "evidence_total": len(items), "evidence": entries})

    def rate(numerator, denominator):
        return numerator / denominator if denominator else None

    total = counts["evidence_total"]
    verified = counts["supported"] + counts["unsupported"]
    if not total:
        errors.append({"code": "no_evidence_items"})
    return {
        "plugin_id": PLUGIN_ID,
        "plugin_version": PLUGIN_VERSION,
        "input_schema_version": SCHEMA_VERSION,
        "metrics": {
            "evidence_total": total,
            "reference_validity_rate": rate(total - counts["reference_invalid"], total),
            "reference_invalid_count": counts["reference_invalid"],
            "material_missing_count": counts["material_not_found"],
            "material_file_missing_count": counts["material_file_missing"],
            "invalid_material_path_count": counts["invalid_material_path"],
            "page_out_of_range_count": counts["page_out_of_range"],
            "bbox_invalid_count": counts["bbox_invalid"],
            "fact_empty_count": counts["fact_empty"],
            "duplicate_evidence_count": counts["duplicate_evidence"],
            "invalid_evidence_array_count": counts["invalid_evidence_array"],
            "unknown_unit_count": counts["unit_unknown"],
            "bbox_localized_count": counts["bbox_localized"],
            "bbox_coverage": rate(counts["bbox_localized"], total),
            "content_verified_count": verified,
            "content_verification_rate": rate(verified, total),
            "grounded_rate": rate(counts["supported"], verified),
            "content_unsupported_count": counts["unsupported"],
            "unverifiable_count": counts["unverifiable"],
            "content_not_evaluated_count": counts["not_evaluated"],
            "grounded_claim_without_verification": 0,
        },
        "diagnostics": diagnostics,
        "errors": errors,
    }
