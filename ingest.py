# -*- coding: utf-8 -*-
"""材料摄取与申报信息解析（只在服务端跑）。

材料：
- 图片（PNG / JPEG / WEBP / BMP / TIFF / HEIC）直通，HEIC 用 macOS sips 转 PNG；
- PDF 逐页渲染成 PNG（PyMuPDF，缺库时退到 pdftoppm）；
- ZIP 递归展开，里面的图片和 PDF 与直接上传等价。

申报信息：
- Word / Excel / JSON / CSV / TSV / TXT 按元数据字段别名表映射；
- PDF 优先读文字层，扫描件和图片可用本地 OCR 或视觉模型识别。

所有上限集中在这里，不在调用处散落：
单文件 20 MB、一次最多 12 张图、ZIP 最多 60 条目 / 120 MB 解压、PDF 最多 6 页。
"""
import base64
import csv
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

try:
    from policy.runtime_flags import enabled as _runtime_enabled
except Exception:  # noqa: BLE001
    _runtime_enabled = None

MAX_FILE_MB = 20
MAX_IMAGES = 12
MAX_ZIP_ENTRIES = 60
MAX_ZIP_UNCOMPRESSED_MB = 120
MAX_PDF_PAGES = 6
PDF_DPI = 160

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}
TEXT_EXTS = {".json", ".csv", ".tsv", ".txt", ".md", ".xls", ".xlsx", ".xlsm", ".doc", ".docx"}

# 元数据字段别名：表头写中文也能对上字典里的字段名。
ALIASES = {
    "market": ["market", "市场", "站点", "国家", "country"],
    "category": ["category", "类别", "类目", "品类", "商品类别"],
    "power_mode": ["power_mode", "供电方式", "电源", "供电"],
    "declared_model": ["declared_model", "申报型号", "型号", "主型号", "model"],
    "old_model": ["old_model", "旧型号"],
    "declared_bundle_model": ["declared_bundle_model", "套装型号"],
    "declared_component_models": ["declared_component_models", "组件型号", "组件型号清单"],
    "declared_host_model": ["declared_host_model", "主机型号"],
    "declared_generation": ["declared_generation", "代数", "代次"],
    "declared_color_name": ["declared_color_name", "颜色名称", "颜色"],
    "declared_sizes": ["declared_sizes", "尺寸清单", "尺码"],
    "declared_detachable": ["declared_detachable", "可拆卸", "是否可拆卸"],
    "declared_quantity": ["declared_quantity", "数量", "申报数量"],
    "declared_min_age": ["declared_min_age", "年龄下限", "适用年龄"],
    "declared_capacity_ml": ["declared_capacity_ml", "容量", "容量ml"],
    "declared_height_cm": ["declared_height_cm", "可调高度", "高度cm"],
    "declared_length_mm": ["declared_length_mm", "长度", "长mm"],
    "declared_width_mm": ["declared_width_mm", "宽度", "宽mm"],
    "declared_height_mm": ["declared_height_mm", "高度", "高mm"],
    "package_longest_edge_mm": ["package_longest_edge_mm", "包装最长边", "包装最长边mm",
                                "最长边", "包装尺寸"],
    "declared_use": ["declared_use", "用途", "申报用途"],
    "required_document_version": ["required_document_version", "文件版本", "版本"],
    "language_mode": ["language_mode", "语言", "语言模式"],
    "required_faces": ["required_faces", "检查面", "规定检查面"],
    "opening_face": ["opening_face", "开启面"],
    "is_accessory": ["is_accessory", "是否配件"],
    "sold_separately": ["sold_separately", "是否独立销售"],
    "reusable_case": ["reusable_case", "可重复使用收纳盒"],
    "target_field": ["target_field", "目标字段", "待核验字段"],
    "image_color_mode": ["image_color_mode", "图片颜色模式"],
    "declared_material_number": ["declared_material_number", "材料编号", "申报材料编号"],
    "expected_page_count": ["expected_page_count", "总页数", "规定页数"],
    "withdrawal_date": ["withdrawal_date", "撤回日", "撤回日期"],
    "review_date": ["review_date", "审核基准日期"],
    "production_date": ["production_date", "生产日", "生产日期"],
    "scenario.can_disassemble_in_storage": ["scenario.can_disassemble_in_storage",
                                            "可拆解存放", "能否拆解存放"],
    "scenario.one_item_per_use": ["scenario.one_item_per_use", "每次一件", "单件使用"],
    "scenario.declared_mark_type": ["scenario.declared_mark_type", "标识类型"],
    "scenario.declared_color_version": ["scenario.declared_color_version", "颜色版本"],
    "scenario.declared_state": ["scenario.declared_state", "申报状态"],
    "scenario.has_outer_package": ["scenario.has_outer_package", "有外包装"],
    "scenario.is_single_pack": ["scenario.is_single_pack", "单件装"],
    "scenario.is_multi_pack": ["scenario.is_multi_pack", "多件装"],
    "scenario.is_mixed_size_set": ["scenario.is_mixed_size_set", "混码套装"],
    "scenario.is_magnetic_component": ["scenario.is_magnetic_component", "磁性部件"],
    "scenario.has_powered_base": ["scenario.has_powered_base", "带电底座"],
    "scenario.is_practice_box": ["scenario.is_practice_box", "练习盒"],
    "scenario.uses_tag": ["scenario.uses_tag", "使用附签", "附签"],
    "scenario.independent_sale": ["scenario.independent_sale", "独立销售"],
}

_NUM_KEYS = {k for k in ALIASES if k.endswith(("_mm", "_cm", "_ml", "_count",
                                              "_quantity", "_generation", "_min_age"))}
_BOOL_KEYS = {k for k in ALIASES if k.startswith("scenario.")
              or k.startswith("is_") or k.startswith("declared_detachable")}
_BOOL_KEYS |= {"reusable_case", "sold_separately"}
_BOOL_WORDS = {"是": True, "yes": True, "true": True, "1": True, "y": True,
               "否": False, "no": False, "false": False, "0": False, "n": False, "无": False}


# ---------------------------------------------------------------- 类型嗅探
def sniff(data, filename="", media_type=""):
    """按字节判断真实类型，扩展名与 MIME 都只当提示。

    注意顺序：XLSX 本质是 ZIP，先看扩展名，否则会被当成压缩包。
    """
    head = data[:16]
    if head[:4] == b"%PDF":
        return "pdf"
    ext = Path(str(filename or "")).suffix.lower()
    if ext in TEXT_EXTS:
        return ext.lstrip(".")
    if ext == ".pdf" or str(media_type).endswith("pdf"):
        return "pdf"
    if ext == ".zip" or "zip" in str(media_type):
        return "zip"
    if head[:4] == b"PK\x03\x04":
        return "zip"
    if head[:8] == b"\x89PNG\r\n\x1a\n" or head[:2] == b"\xff\xd8":
        return "image"
    if head[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "image"
    if b"ftyp" in data[:32] and b"hei" in data[:32].lower():
        return "heic"
    if ext in IMAGE_EXTS or str(media_type).startswith("image/"):
        return "heic" if ext in (".heic", ".heif") else "image"
    return "unknown"


# ---------------------------------------------------------------- 图片
def _heic_to_png(data):
    """HEIC 只在 macOS 上有系统级解码：落临时文件交给 sips。"""
    sips = shutil.which("sips")
    if not sips:
        raise ValueError("HEIC 需要 macOS sips 才能转码，请先导出成 JPEG/PNG")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.heic"
        dst = Path(tmp) / "out.png"
        src.write_bytes(data)
        proc = subprocess.run([sips, "-s", "format", "png", str(src), "--out", str(dst)],
                              capture_output=True, text=True)
        if proc.returncode != 0 or not dst.is_file():
            raise ValueError("HEIC 转码失败：" + (proc.stderr or "").strip()[:120])
        return dst.read_bytes()


def _pdf_pages(data, *, declaration=False):
    """PDF → 每页一张 PNG。优先 PyMuPDF；缺库时退到 pdftoppm。"""
    if not declaration and _runtime_enabled is not None and not _runtime_enabled("o2.render.pdf"):
        raise ValueError("PDF 单页渲染已在插件市场停用，先把 PDF 转成图片再提交")
    try:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore
        doc = fitz.open(stream=data, filetype="pdf")
        pages = min(doc.page_count, MAX_PDF_PAGES)
        out = []
        for index in range(pages):
            pix = doc[index].get_pixmap(dpi=PDF_DPI)
            out.append(pix.tobytes("png"))
        doc.close()
        return out
    except ImportError:
        pass
    binary = shutil.which("pdftoppm")
    if not binary:
        raise ValueError("没有 PDF 渲染能力：装 PyMuPDF（pip install pymupdf）或 poppler")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.pdf"
        src.write_bytes(data)
        subprocess.run([binary, "-png", "-r", str(PDF_DPI), "-f", "1",
                        "-l", str(MAX_PDF_PAGES), str(src), str(Path(tmp) / "p")],
                       check=True, capture_output=True)
        return [p.read_bytes() for p in sorted(Path(tmp).glob("p-*.png"))]


# ---------------------------------------------------------------- 展开
def expand_materials(materials):
    """把上传的混合材料展开成审核引擎认的图片列表。

    返回 (materials, notes)。notes 是给人看的说明，例如「PDF 渲染 3 页」
    「ZIP 里跳过 2 个不支持的文件」，不回传文件字节。
    """
    out, notes = [], []
    truncated = False

    def add(data, base_id, role, page_index=1, origin=""):
        nonlocal truncated
        if len(out) >= MAX_IMAGES:
            truncated = True
            return
        out.append({
            "id": base_id,
            "media_type": "image/png",
            "role": role,
            "page_index": int(page_index or 1),
            "bytes": base64.b64encode(data).decode("ascii"),
            "origin": origin,
        })

    def walk(data, base_id, role, depth=0):
        kind = _kind_of(data)
        if kind == "image":
            if len(data) > MAX_FILE_MB * 1024 * 1024:
                notes.append(f"{base_id}：图片超过 {MAX_FILE_MB} MB，已跳过")
                return
            if sniff(data) == "heic":
                try:
                    data = _heic_to_png(data)
                except ValueError as err:
                    notes.append(f"{base_id}：{err}")
                    return
            add(data, base_id, role)
        elif kind == "pdf":
            try:
                pages = _pdf_pages(data)
            except ValueError as err:
                notes.append(f"{base_id}：{err}")
                return
            if not pages:
                notes.append(f"{base_id}：PDF 没有可渲染的页")
                return
            for index, page in enumerate(pages, 1):
                add(page, f"{base_id}-p{index}", role, index, "PDF 第 %d 页" % index)
            if len(pages) >= MAX_PDF_PAGES:
                notes.append(f"{base_id}：PDF 超过 {MAX_PDF_PAGES} 页，只渲染了前 {MAX_PDF_PAGES} 页")
        elif kind == "zip":
            if depth > 1:
                notes.append(f"{base_id}：嵌套压缩包过深，已跳过")
                return
            try:
                _walk_zip(data, base_id, role, depth, notes, add)
            except (zipfile.BadZipFile, ValueError) as err:
                notes.append(f"{base_id}：压缩包打不开（{str(err)[:60]}）")
        else:
            notes.append(f"{base_id}：不支持的类型，只收图片 / PDF / ZIP")

    for i, m in enumerate(materials or [], 1):
        raw = m.get("bytes") or ""
        try:
            data = base64.b64decode(raw)
        except (ValueError, TypeError):
            notes.append(f"第 {i} 份材料不是合法 base64，已跳过")
            continue
        if not data:
            notes.append(f"第 {i} 份材料没有内容，已跳过")
            continue
        if len(data) > MAX_FILE_MB * 1024 * 1024:
            notes.append(f"第 {i} 份材料超过 {MAX_FILE_MB} MB，已跳过")
            continue
        base_id = str(m.get("id") or f"m{i}")
        role = str(m.get("role") or "package_photos")
        walk(data, base_id, role)
    if truncated:
        notes.append(f"材料展开超过 {MAX_IMAGES} 张，后面的已截断")
    return out, notes


def _kind_of(data):
    return sniff(data)


def _walk_zip(data, base_id, role, depth, notes, add):
    archive = zipfile.ZipFile(io.BytesIO(data))
    entries = [e for e in archive.infolist()
               if not e.is_dir()
               and not e.filename.startswith("__MACOSX")
               and "/._" not in e.filename
               and not Path(e.filename).name.startswith("._")]
    if len(entries) > MAX_ZIP_ENTRIES:
        notes.append(f"{base_id}：压缩包有 {len(entries)} 个文件，只取前 {MAX_ZIP_ENTRIES} 个")
        entries = entries[:MAX_ZIP_ENTRIES]
    total = sum(e.file_size for e in entries)
    if total > MAX_ZIP_UNCOMPRESSED_MB * 1024 * 1024:
        raise ValueError(f"解压后 {round(total / 1048576)} MB 超过上限 {MAX_ZIP_UNCOMPRESSED_MB} MB")
    picked = 0
    for entry in sorted(entries, key=lambda e: e.filename.lower()):
        ext = Path(entry.filename).suffix.lower()
        if ext not in IMAGE_EXTS and ext != ".pdf":
            continue
        if entry.file_size > MAX_FILE_MB * 1024 * 1024:
            notes.append(f"{Path(entry.filename).name}：单文件超过 {MAX_FILE_MB} MB，已跳过")
            continue
        payload = archive.read(entry)
        stem = re.sub(r"[^0-9A-Za-z\u4e00-\u9fa5]+", "-", Path(entry.filename).stem).strip("-") or "f"
        child_id = f"{base_id}-{stem[:24]}"
        kind = sniff(payload, entry.filename)
        if kind == "pdf":
            try:
                pages = _pdf_pages(payload)
            except ValueError as err:
                notes.append(f"{Path(entry.filename).name}：{err}")
                continue
            for index, page in enumerate(pages, 1):
                add(page, f"{child_id}-p{index}", role, index, f"{entry.filename} 第 {index} 页")
            picked += 1
        elif kind in ("image", "heic"):
            try:
                if kind == "heic":
                    payload = _heic_to_png(payload)
                add(payload, child_id, role, 1, entry.filename)
                picked += 1
            except ValueError as err:
                notes.append(f"{Path(entry.filename).name}：{err}")
        else:
            notes.append(f"{Path(entry.filename).name}：不是图片或 PDF，已跳过")
    if not picked:
        notes.append(f"{base_id}：压缩包里没有可用的图片或 PDF")
    else:
        notes.append(f"{base_id}：从压缩包取出 {picked} 个文件")


# ---------------------------------------------------------------- 申报信息
def parse_declaration(data, filename="", media_type="", fields=None, use_model=True):
    """读一份申报材料，返回 {declaration, mapping, unmapped, source, warnings}。

    fields 供额外的元数据字段提示；模型始终可以抽取标准申报字段。
    """
    if not data:
        raise ValueError("申报文件是空的")
    if len(data) > MAX_FILE_MB * 1024 * 1024:
        raise ValueError(f"申报文件最大 {MAX_FILE_MB} MB")
    kind = sniff(data, filename, media_type)
    warnings = []
    if kind == "json":
        payload = _load_json(data)
        source = "JSON"
        raw = _flatten(payload)
    elif kind in ("csv", "tsv"):
        raw = _read_csv(data, delimiter="\t" if kind == "tsv" else ",")
        source = "CSV" if kind == "csv" else "TSV"
    elif kind in ("xls", "xlsx", "xlsm"):
        raw = _read_excel(data, kind)
        source = kind.upper()
    elif kind == "docx":
        raw, text = _read_docx(data)
        raw, source = _resolve_declaration(raw, "Word", fields, warnings, use_model, text=text)
    elif kind == "doc":
        text = _read_legacy_word(data)
        raw, source = _resolve_declaration(_read_text(text), "Word", fields, warnings, use_model, text=text)
    elif kind == "pdf":
        text = _pdf_text(data)
        raw = _read_text(text)
        source = "PDF · 文字层"
        if not normalize(raw)[0]:
            raw, source = _read_scans(_pdf_pages(data, declaration=True), "PDF", fields, warnings, use_model,
                                      text=text)
    elif kind in ("image", "heic"):
        payload = _heic_to_png(data) if kind == "heic" else data
        raw, source = _read_scans([payload], "图片", fields, warnings, use_model)
    elif kind in ("txt", "md"):
        text = _decode_text(data)
        raw, source = _resolve_declaration(_read_text(text), "文本", fields, warnings, use_model, text=text)
    else:
        raise ValueError("请选择 Word、Excel、PDF、图片、JSON、CSV 或文本格式的申报文件")
    declaration, mapping, unmapped = normalize(raw, fields)
    return {"declaration": declaration, "mapping": mapping,
            "unmapped": unmapped, "source": source, "warnings": warnings,
            "field_count": len(declaration)}


def _load_json(data):
    text = data.decode("utf-8-sig", "ignore")
    try:
        return json.loads(text)
    except ValueError as err:
        raise ValueError("JSON 解析失败：" + str(err)[:120])


def _flatten(payload):
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, list):
        if all(isinstance(x, dict) for x in payload) and payload:
            return dict(payload[0])
        raise ValueError("JSON 顶层要是对象或对象数组")
    raise ValueError("JSON 顶层要是对象")


def _read_csv(data, delimiter=","):
    text = _decode_text(data)
    rows = [row for row in csv.reader(io.StringIO(text), delimiter=delimiter)
            if any(str(cell).strip() for cell in row)]
    if not rows:
        raise ValueError("表格是空的")
    return _rows_to_dict(rows)


def _decode_text(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030", "replace")


def _read_excel(data, kind):
    if kind == "xls":
        try:
            import xlrd
        except ImportError as err:
            raise ValueError("缺少 XLS 解析库，请安装 requirements.txt，或另存为 XLSX") from err
        try:
            book = xlrd.open_workbook(file_contents=data, on_demand=True)
            try:
                return _best_sheet(_xls_rows(sheet, book.datemode, xlrd.xldate_as_datetime)
                                   for sheet in book.sheets())
            finally:
                book.release_resources()
        except xlrd.XLRDError as err:
            raise ValueError("无法读取 XLS，请确认工作簿未加密且可正常打开") from err
    try:
        import openpyxl
    except ImportError as err:
        raise ValueError("缺少 Excel 解析库，请安装 requirements.txt") from err
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        _check_office_size(archive)
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return _best_sheet(sheet.iter_rows(max_row=200, max_col=150, values_only=True)
                           for sheet in book.worksheets)
    finally:
        book.close()


def _xls_rows(sheet, datemode, convert_date):
    for row in range(min(sheet.nrows, 200)):
        yield [convert_date(cell.value, datemode) if cell.ctype == 3 else cell.value
               for cell in sheet.row_slice(row, end_colx=150)]


def _best_sheet(sheets):
    best = {}
    for rows in sheets:
        values = [[value.date().isoformat() if isinstance(value, datetime) else
                   "" if value is None else str(value).strip() for value in row] for row in rows]
        try:
            current = _rows_to_dict(values)
        except ValueError:
            continue
        if not best or len(normalize(current)[0]) > len(normalize(best)[0]):
            best = current
    if not best:
        raise ValueError("工作簿没有可读的数据，请检查表头和对应的申报值")
    return best


def _rows_to_dict(rows):
    """两种常见排法都认：两列的键值表，或首行表头 + 首个数据行。"""
    rows = [[c for c in row] for row in rows]
    filled = [row for row in rows if any(str(c).strip() for c in row)]
    if not filled:
        raise ValueError("表格里没有可用行")
    filled = [list(row) for row in filled]
    for row in filled:
        while row and not str(row[-1]).strip():
            row.pop()
    width = max(map(len, filled))
    pairs = {}
    if width <= 2:
        for row in filled:
            key, value = str(row[0]).strip(), str(row[1]).strip() if len(row) > 1 else ""
            if not key:
                continue
            if key in ("字段", "项目", "key", "field") and value in ("值", "内容", "value"):
                continue
            pairs[key] = value
    header = [str(c).strip() for c in filled[0]]
    data_row = next((row for row in filled[1:] if any(str(c).strip() for c in row)), None)
    if data_row is None:
        if pairs:
            return pairs
        raise ValueError("表格只有表头，没有数据行")
    by_header = {header[i]: (data_row[i] if i < len(data_row) else "")
                 for i in range(len(header)) if header[i]}
    return pairs if len(normalize(pairs)[0]) >= len(normalize(by_header)[0]) and pairs else by_header


def _check_office_size(archive):
    if sum(entry.file_size for entry in archive.infolist()) > MAX_ZIP_UNCOMPRESSED_MB * 1024 * 1024:
        raise ValueError("Office 文件解压后超过大小上限")


def _read_docx(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        _check_office_size(archive)
        try:
            xml = archive.read("word/document.xml")
        except KeyError as err:
            raise ValueError("文件缺少 Word 正文，请确认是 DOCX") from err
    if b"<!DOCTYPE" in xml.upper():
        raise ValueError("Word 文件含不支持的 XML 声明")
    root = ET.fromstring(xml)
    ns = {"w": root.tag.split("}", 1)[0].lstrip("{")}

    def paragraphs(node):
        return ["".join(t.text or "" for t in p.findall(".//w:t", ns))
                for p in node.findall(".//w:p", ns)]

    text = "\n".join(paragraphs(root))
    raw = _read_text(text)
    for table in root.findall(".//w:tbl", ns):
        rows = [[" ".join(paragraphs(cell)) for cell in row.findall("w:tc", ns)]
                for row in table.findall("w:tr", ns)]
        try:
            raw.update(_rows_to_dict(rows))
        except ValueError:
            continue
    return raw, text


def _read_legacy_word(data):
    textutil, antiword = shutil.which("textutil"), shutil.which("antiword")
    if not textutil and not antiword:
        raise ValueError("旧版 DOC 需要系统 Word 解码工具，请另存为 DOCX 后导入")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "document.doc"
        path.write_bytes(data)
        command = ([textutil, "-convert", "txt", "-stdout", str(path)] if textutil else
                   [antiword, "-w", "0", str(path)])
        result = subprocess.run(command, capture_output=True, timeout=20)
        if result.returncode:
            raise ValueError("无法读取 DOC，请确认文件未加密且可正常打开")
        return _decode_text(result.stdout)


def _pdf_text(data):
    try:
        import pymupdf
    except ImportError:
        binary = shutil.which("pdftotext")
        if not binary:
            return ""
        result = subprocess.run([binary, "-layout", "-l", str(MAX_PDF_PAGES), "-", "-"],
                                input=data, capture_output=True, timeout=20)
        return _decode_text(result.stdout) if result.returncode == 0 else ""
    with pymupdf.open(stream=data, filetype="pdf") as document:
        if document.needs_pass:
            raise ValueError("请先解除 PDF 的密码保护")
        return "\n".join(document[index].get_text(sort=True)
                         for index in range(min(document.page_count, MAX_PDF_PAGES)))


def _resolve_declaration(raw, source, fields, warnings, use_model, *, text="", images=None):
    if normalize(raw)[0] or not use_model or not (text.strip() or images):
        return raw, source
    try:
        return _extract_with_model(images, fields, warnings, text=text[:20000]), source + " · 模型抽取"
    except ValueError:
        if images:
            raise
        return raw, source


def _read_scans(images, source, fields, warnings, use_model, *, text=""):
    if not images:
        raise ValueError("文件没有可识别的图片或页面")
    local_text = _ocr_images(images)
    raw = _read_text("\n".join((text, local_text)))
    if normalize(raw)[0]:
        warnings.append("字段由本地 OCR 识别，请核对识别结果")
        return raw, source + " · 本地 OCR"
    if not use_model:
        return raw, source
    try:
        prepared = []
        for image in images:
            if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                from PIL import Image, ImageOps
                with Image.open(io.BytesIO(image)) as original:
                    converted = ImageOps.exif_transpose(original).convert("RGB")
                    converted.thumbnail((2400, 2400))
                    output = io.BytesIO()
                    converted.save(output, format="PNG")
                    image = output.getvalue()
            prepared.append(image)
        return _resolve_declaration(raw, source, fields, warnings, True, text=text, images=prepared)
    except (ImportError, OSError, ValueError) as err:
        if local_text.strip():
            warnings.append("图片中未匹配到可用的申报字段")
            return raw, source + " · 本地 OCR"
        raise ValueError("无法识别清晰的申报文字。请换用清晰图片、Word 或 Excel，或检查视觉模型设置。") from err


def _ocr_images(images):
    tesseract = shutil.which("tesseract")
    swift = shutil.which("swift") if sys.platform == "darwin" else None
    if not tesseract and not swift:
        return ""
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for index, data in enumerate(images):
            path = Path(tmp) / f"page-{index}"
            path.write_bytes(data)
            paths.append(str(path))
        try:
            if swift:
                helper = Path(__file__).with_name("declaration_ocr.swift")
                result = subprocess.run([swift, "-module-cache-path", tmp, str(helper), *paths],
                                        capture_output=True, timeout=60)
                if result.returncode == 0:
                    return _decode_text(result.stdout)
            if tesseract:
                result = subprocess.run([tesseract, "--list-langs"], capture_output=True, timeout=5)
                languages = set(result.stdout.decode("utf-8", "replace").splitlines())
                selected = "+".join(lang for lang in ("chi_sim", "chi_tra", "eng") if lang in languages)
                if selected:
                    results = [subprocess.run([tesseract, path, "stdout", "-l", selected],
                                              capture_output=True, timeout=15) for path in paths]
                    return "\n".join(_decode_text(result.stdout) for result in results if result.returncode == 0)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return ""


def _read_text(text):
    pairs = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[：:\t=＝]|\s{2,}", line, maxsplit=1)
        if len(parts) == 1:
            match = re.match(r"^(.+?)\s+(\S.*)$", line)
            if match and _norm_key(match[1]) in _ALIAS_LOOKUP:
                parts = list(match.groups())
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            pairs[parts[0].strip()] = parts[1].strip()
    return pairs


def _extract_with_model(images, fields, warnings, text=None):
    """PDF / 图片 / 长文本交给模型抽取。没配就明确失败，不猜。"""
    try:
        import model_settings
    except ImportError:
        raise ValueError("申报抽取不可用：缺少 model_settings")
    keys = dict.fromkeys([*ALIASES, *(fields or [])])
    hint = "可用申报字段名：" + "、".join(keys) + "。"
    prompt = (
        "从这份商品申报材料里抽取申报信息，只返回一个 JSON 对象。"
        "键用字段的英文名；识别不到的字段直接省略，不要猜测、不要补默认值。"
        "布尔用 true/false，数值保留数字类型。" + hint
    )
    try:
        result = model_settings.call_json("vision" if images else "text", prompt,
                                         images=images, text=text, source="declaration",
                                         timeout=120)
    except Exception as err:  # noqa: BLE001
        raise ValueError(f"模型抽取失败：{str(err)[:160]}")
    if not isinstance(result, dict):
        raise ValueError("模型没有返回 JSON 对象")
    result.pop("_route", None)
    warnings.append("字段由模型抽取，提交前请核对一遍")
    return result


def normalize(raw, fields=None):
    """别名 → 字段名；数字/布尔按字典类型转；对不上的保留原键并报出来。

    fields 只用于给模型提示（抽取时限定候选键），这里不再拿它二次过滤：
    规则真正需要哪些 metadata 由 policy 决定，前端只做展示。
    """
    declaration, mapping, unmapped = {}, {}, []
    for key, value in (raw or {}).items():
        if isinstance(value, (dict, list)):
            for sub_key, sub_value in _flat_items(str(key), value):
                _assign(declaration, mapping, unmapped, sub_key, sub_value, _ALIAS_LOOKUP)
            continue
        _assign(declaration, mapping, unmapped, str(key), value, _ALIAS_LOOKUP)
    return declaration, mapping, unmapped


def _flat_items(prefix, value):
    if isinstance(value, dict):
        for key, sub in value.items():
            yield from _flat_items(f"{prefix}.{key}", sub)
    elif isinstance(value, list):
        yield prefix, value
    else:
        yield prefix, value


def _assign(declaration, mapping, unmapped, key, value, lookup):
    canonical = lookup.get(_norm_key(key))
    if canonical is None:
        stripped = str(key).strip()
        if stripped and "." in stripped and stripped.split(".")[-1] in {
                alias for aliases in ALIASES.values() for alias in aliases}:
            canonical = stripped
    if canonical is None:
        if str(key).strip():
            unmapped.append(str(key))
        return
    converted = _convert(canonical, value)
    if converted is None or converted == "":
        return
    _put(declaration, canonical, converted)
    mapping[str(key)] = canonical


def _put(target, dotted, value):
    parts = dotted.split(".")
    node = target
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _convert(canonical, value):
    if isinstance(value, (dict, list)):
        return value if value else None
    text = str(value).strip()
    if not text:
        return None
    low = text.lower()
    if canonical in _BOOL_KEYS:
        if low in _BOOL_WORDS:
            return _BOOL_WORDS[low]
        if low in ("是", "有", "支持", "y"):
            return True
        if low in ("否", "无", "不支持", "n"):
            return False
        return None
    if canonical == "review_date":
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    if canonical == "package_longest_edge_mm":
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(mm|cm|m|毫米|厘米|米)?", low)
        if not match:
            return None
        number = float(match[1]) * {"cm": 10, "厘米": 10, "m": 1000, "米": 1000}.get(match[2], 1)
        return number if math.isfinite(number) and number > 0 else None
    if canonical in _NUM_KEYS:
        number = re.sub(r"[^\d.\-]", "", text)
        try:
            return float(number) if "." in number else int(number)
        except ValueError:
            return None
    if isinstance(value, str) and low in _BOOL_WORDS and len(text) <= 4:
        return _BOOL_WORDS[low]
    return value


def _norm_key(key):
    return re.sub(r"[\s_\-()（）:：/]+", "", str(key)).lower()


_ALIAS_LOOKUP = {_norm_key(alias): canonical for canonical, aliases in ALIASES.items() for alias in aliases}


def _json_default(value):
    if isinstance(value, Path):
        return str(value)
    raise TypeError(type(value).__name__)
