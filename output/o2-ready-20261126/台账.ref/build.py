import json
import os
import shutil

try:
    import openpyxl
except ImportError:
    import subprocess
    import sys
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "openpyxl>=3.1.0"])
    import openpyxl

from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.comments import Comment

SRC = "/Users/s/Downloads/规则台账模板_v1.xlsx"
OUT = "/Users/s/Desktop/黑客松/shein/output/o2-ready-20261126/规则台账模板_v2_已核对补全.xlsx"
RULE_DIR = "/Users/s/Desktop/黑客松/shein/O2_AI商品审核官_资料包/01_规则包"


def xl_color(css_hex: str) -> str:
    value = css_hex.removeprefix("#").upper()
    if len(value) != 6:
        raise ValueError(f"Expected #RRGGBB, got: {css_hex}")
    return "FF" + value


XL_PRIMARY = xl_color("#4472C4")
XL_LIGHT = xl_color("#D9E2F3")
XL_WARN = xl_color("#FFF2CC")
XL_OK = xl_color("#E2EFDA")
XL_BORDER = xl_color("#BFBFBF")
XL_MUTED = xl_color("#808080")
thin = Side(style="thin", color=XL_BORDER)
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)

wb = openpyxl.load_workbook(SRC)
wb.properties.title = "规则台账模板 v2（按官方协议 1.3.1 核对补全）"

# ---------- 官方规则数据 ----------
adv = {}
with open(os.path.join(RULE_DIR, "进阶规则60条.jsonl"), encoding="utf-8") as f:
    for line in f:
        if line.strip():
            r = json.loads(line)
            adv[r["rule_id"]] = r

base = {}
for v in ("3.0", "3.1"):
    with open(os.path.join(RULE_DIR, f"基础规则B001_{v}.json"), encoding="utf-8") as f:
        base[v] = json.load(f)

FAMILY = {
    "F01": "实拍证据完整性", "F02": "商品身份与型号", "F03": "字段完整性与格式",
    "F04": "标签位置与载体", "F05": "图形与视觉关系", "F06": "警示与说明内容",
    "F07": "参数与数值关系", "F08": "证明文件结构与时效", "F09": "跨材料关系核验",
    "F10": "适用条件与规则边界",
}


def fill(cell, value, *, wrap=True, fill_color=None):
    cell.value = value
    cell.alignment = Alignment(vertical="top", horizontal="left", wrap_text=wrap)
    cell.border = BORDER
    if fill_color:
        cell.fill = PatternFill("solid", fgColor=fill_color)


# ---------- 01_规则台账：补规则原文/简称/来源/族，加 artifact_version 列 ----------
ws = wb["01_规则台账"]
headers = {ws.cell(2, c).value: c for c in range(1, ws.max_column + 1)}
c_rule = headers["rule_id"]
c_ver = headers["rule_version"]
c_title = headers["规则简称"]
c_text = headers[[k for k in headers if k.startswith("规则原文")][0]]
c_src = headers["来源/条款号"]
c_mat = headers["适用对象(材料类型)"]
c_status = headers["填写状态"]

# 新增两列：artifact_version、规则族（放在现有列之后）
new_col_art = ws.max_column + 1
new_col_fam = ws.max_column + 2
ws.cell(2, new_col_art).value = "artifact_version"
ws.cell(2, new_col_fam).value = "规则族/条款"
for c in (new_col_art, new_col_fam):
    h = ws.cell(2, c)
    h.font = Font(bold=True, color=xl_color("#FFFFFF"), size=10)
    h.fill = PatternFill("solid", fgColor=XL_PRIMARY)
    h.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    h.border = BORDER
ws.column_dimensions[openpyxl.utils.get_column_letter(new_col_art)].width = 16
ws.column_dimensions[openpyxl.utils.get_column_letter(new_col_fam)].width = 18
# 标题合并区扩展到新列
for rng in list(ws.merged_cells.ranges):
    if rng.min_row == 1:
        ws.unmerge_cells(str(rng))
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=new_col_fam)
        break

for r in range(3, ws.max_row + 1):
    rid = ws.cell(r, c_rule).value
    if not rid:
        continue
    if rid == "B001":
        ver = str(ws.cell(r, c_ver).value).replace("v", "")
        obj = base.get(ver, {})
        title = obj.get("title", "可充电桌面灯包装与证明文件核验")
        text = obj.get("rule_text", "")
        src = f"01_规则包/基础规则B001_{ver}.json"
        mats = "、".join(obj.get("material_role_candidates", []))
        fam = "基础规则 B001"
    else:
        obj = adv.get(rid)
        if not obj:
            continue
        title = obj.get("title", "")
        text = obj.get("rule_text", "")
        src = f"01_规则包/进阶规则60条.jsonl#{rid}"
        mats = "、".join(obj.get("material_role_candidates", []))
        fam = f"{obj.get('rule_family_id')} {FAMILY.get(obj.get('rule_family_id'), obj.get('rule_family',''))}"
        if not ws.cell(r, c_ver).value or "待填" in str(ws.cell(r, c_ver).value):
            fill(ws.cell(r, c_ver), obj.get("version", "3.0"), wrap=False)

    fill(ws.cell(r, c_title), title, wrap=True)
    fill(ws.cell(r, c_text), text, wrap=True, fill_color=XL_OK)
    fill(ws.cell(r, c_src), src, wrap=True)
    fill(ws.cell(r, c_mat), mats, wrap=True)
    fill(ws.cell(r, new_col_art), "【待填：与 artifact_manifest.json 中该规则 artifact_version 一致】", wrap=True, fill_color=XL_WARN)
    fill(ws.cell(r, new_col_fam), fam, wrap=True)
    # 版本缓存注释
    ws.cell(r, c_ver).comment = Comment("缓存键必须含 rule_version + 材料哈希，禁止跨版本复用结论。", "WorkBuddy")
    # 状态：仅把“未开始”更新为“原文已填，判定口径待填”，不删原值
    if str(ws.cell(r, c_status).value) == "未开始":
        fill(ws.cell(r, c_status), "原文已填，判定口径待填", wrap=False)
    # 加高规则原文行的可读性
    ws.row_dimensions[r].height = None  # 让 Excel 自动行高，长文本不被裁切

# R059/R060 语义缺口：补全官方口径，不覆盖原有提示而是写具体
c_gap = headers.get("语义缺口(有/无+说明)")
if c_gap:
    for r in range(3, ws.max_row + 1):
        rid = ws.cell(r, c_rule).value
        if rid == "R059":
            fill(ws.cell(r, c_gap), "有：同级冲突（原文未给同级如何裁决的阈值）。不得借用其他规则阈值补齐；不依赖该缺口的分支仍须正常执行。", wrap=True, fill_color=XL_WARN)
        elif rid == "R060":
            fill(ws.cell(r, c_gap), "有：未定义“较小”。不得自行补数值；教师给的数值建议无授权不得生效；不依赖缺口的分支仍须执行。", wrap=True, fill_color=XL_WARN)

# ---------- 02_字段口径：修正协议级错误 ----------
ws2 = wb["02_字段口径"]
fixes = {
    6: ("applicability", "applicable / not_applicable / unknown / null",
        "这条规则是否适用于本材料（字符串枚举，不是布尔 true/false）",
        "unknown 仅指「判断不了是否适用」；not_applicable 必须配 label=pass 且 reason_code=rule_not_applicable；unknown 必须配 label=ambiguous"),
    7: ("label", "pass / reject / ambiguous / null",
        "业务结论（三类，外加 null 仅用于 error）",
        "error 时必须是 null 并填 error_code，不得写 ambiguous"),
    8: ("execution_status", "completed / error",
        "本次执行的运行状态（字段名是 execution_status，不是 status）",
        "error 需记录 error_code 并可重试；error 不计正确但仍占分母"),
}
for r, vals in fixes.items():
    for c, v in enumerate(vals, start=1):
        fill(ws2.cell(r, c), v, wrap=True, fill_color=XL_WARN)

# 修正 evidence 字段行（原 field/type 非法）
ev_fix = {
    9: ("evidence.bbox", "[x1,y1,x2,y2]，0≤x1<x2≤1、0≤y1<y2≤1",
        "证据区域（归一化坐标，可选）", "不能给 null、越界、空框、反向框或布尔坐标"),
    10: ("evidence.page_index", "JSON 整数（≥1）", "证据所在源文件页码", "必须是整数；不能用 true/false 或 1.0 冒充；不是图内印刷页码"),
    11: ("evidence.fact", "非空字符串", "支撑结论的事实描述", "必填，不得只含空白；合法引用不等于语义已获认证"),
    12: ("evidence.rule_quote / material_id", "字符串", "规则原文片段 / 证据所属材料 ID", "evidence 必填 material_id、page_index、fact；original field/type/source 不是合法字段"),
}
for r, vals in ev_fix.items():
    for c, v in enumerate(vals, start=1):
        fill(ws2.cell(r, c), v, wrap=True, fill_color=XL_WARN)

# 追加新的必填字段说明（不删原有行）
extra = [
    ("reason_code", "非空字符串，如 rule_not_applicable", "结论理由码", "not_applicable 时固定为 rule_not_applicable"),
    ("reason", "非空字符串", "结论理由", "reason、reason_code、fact 都不能只含空白"),
    ("artifact_version", "字符串", "本次推理实际使用的产物版本", "必须与 artifact_manifest.json 中该规则版本一致；错版本视为 invalid"),
    ("trace_id", "字符串", "运行轨迹标识", "结论必须能回到运行轨迹与证据"),
    ("latency_ms / cost_units", "有限非负数 / 非负数或 null", "耗时与自报资源", "cost_units 未知填 null，不能填 0；自报费用不参与计分"),
    ("error_code", "非空字符串", "执行失败原因码", "仅 execution_status=error 时必填"),
]
start = ws2.max_row + 1
for i, row in enumerate(extra):
    r = start + i
    for c, v in enumerate(row, start=1):
        fill(ws2.cell(r, c), v, wrap=True, fill_color=XL_LIGHT)

# ---------- 04_版本差异：补全可从官方原文确定的项 ----------
ws4 = wb["04_版本差异"]
ws4.cell(4, 3, "包装最长边 < 100 毫米（严格小于，不含等号）")
ws4.cell(4, 4, "包装最长边 < 80 毫米（严格小于，不含等号）")
ws4.cell(4, 8, "官方原文用「小于」，不含等号；90mm 在 3.0 pass、3.1 reject")
ws4.cell(5, 3, "市场 Q 且桌面灯且可充电，同一件商品")
ws4.cell(5, 4, "与市场 Q 且桌面灯且可充电，同一件商品（适用条件不变）")
ws4.cell(5, 8, "官方明确：两版本唯一区别是小包装阈值，其余不变")
ws4.cell(6, 3, "无特别例外（按总则冲突优先级）")
ws4.cell(6, 4, "无特别例外（按总则冲突优先级）")
ws4.cell(7, 3, "附签连接关系需实拍图同时显示附签与包装")
ws4.cell(7, 4, "同 3.0，证据要求不变")
ws4.cell(7, 8, "整份 B001 3.1 JSON 仅阈值一处与 3.0 不同")
ws4.cell(8, 4, "无新增子条款")
for r in range(4, 9):
    for c in range(1, 9):
        ws4.cell(r, c).alignment = Alignment(vertical="top", wrap_text=True)
        ws4.cell(r, c).border = BORDER

# ---------- 05_陷阱与对照组：修正 status 枚举 ----------
ws5 = wb["05_陷阱与对照组"]
ws5.cell(7, 5, "label=null、execution_status=error、error_code 非空")
ws5.cell(7, 6, "—（error 不伪造业务适用性）")
ws5.cell(10, 5, "【待填：按公开集 gold 逐条核对，不靠猜】")
for r in (7, 10):
    for c in range(1, 11):
        ws5.cell(r, c).alignment = Alignment(vertical="top", wrap_text=True)
        ws5.cell(r, c).border = BORDER
        ws5.cell(r, c).fill = PatternFill("solid", fgColor=XL_WARN)

# ---------- 新增 07_本次核对说明 ----------
if "07_本次核对说明" in wb.sheetnames:
    del wb["07_本次核对说明"]
ws7 = wb.create_sheet("07_本次核对说明")
ws7.cell(1, 1, "本次核对说明：v1 → v2 改了什么、还差什么")
ws7.merge_cells(start_row=1, start_column=1, end_row=1, end_column=3)
ws7.cell(1, 1).font = Font(bold=True, size=13, color=xl_color("#FFFFFF"))
ws7.cell(1, 1).fill = PatternFill("solid", fgColor=XL_PRIMARY)
ws7.cell(1, 1).alignment = Alignment(horizontal="center", vertical="center")

notes = [
    ("类别", "位置", "处理说明"),
    ("修正", "02_字段口径 第6行", "inapplicable → not_applicable；枚举改为 applicable/not_applicable/unknown/null；补 not_applicable↔pass、unknown↔ambiguous 联动"),
    ("修正", "02_字段口径 第8行", "status: ok/error → execution_status: completed/error；error 必须 error_code 非空、label=null"),
    ("修正", "02_字段口径 第9-12行", "evidence.field / evidence.type / evidence.page 非法 → 官方必填 material_id、page_index、fact；bbox 归一化 0-1"),
    ("新增", "02_字段口径 末尾", "补 reason_code、reason、artifact_version、trace_id、latency_ms/cost_units、error_code 六个必填字段说明"),
    ("新增", "01_规则台账 Y列", "新增 artifact_version 列（官方输出必填，v1 完全缺失）"),
    ("补全", "01_规则台账 E列", "62 行规则原文从官方 01_规则包逐字填入（B001 两 JSON + 60 条 jsonl），原【待填】占位已替换"),
    ("补全", "01_规则台账 D/F/G/Z列", "规则简称、来源条款、材料角色、规则族按官方数据填入"),
    ("补全", "01_规则台账 Q列", "R059/R060 语义缺口写明官方口径：不得自补阈值，不依赖缺口分支仍须执行"),
    ("补全", "04_版本差异", "边界语义/适用条件/例外/证据/新增条款按官方原文补齐；明确两版本唯一区别是阈值"),
    ("修正", "05_陷阱与对照组", "E1-05 的 status=error 改为 execution_status=error + error_code；CG-01 期望值仍需按公开集 gold 核对"),
    ("保留", "00/03/06 等", "v1 中符合官方要求的填写说明、B001 六步 SOP、复核签收模板均未删减、原样保留"),
    ("仍需人工完成", "01_规则台账 G-R 列", "60 条规则的适用条件、判定字段、阈值边界、冲突例外、pass/reject/ambiguous 条件等需 A/B/C 按官方原文逐条填写并经 A 终审"),
    ("仍需人工完成", "01_规则台账 Y列", "artifact_version 待 build 产出后按 manifest 实际值回填"),
    ("仍需人工完成", "05/06", "陷阱集与对照组期望值按公开集 64 单元 + gold 核对；复核签收按轮次记录"),
]
for ri, row in enumerate(notes, start=3):
    for ci, v in enumerate(row, start=1):
        cell = ws7.cell(ri, ci, v)
        cell.alignment = Alignment(vertical="top", wrap_text=True)
        cell.border = BORDER
        if ri == 3:
            cell.font = Font(bold=True, color=xl_color("#FFFFFF"))
            cell.fill = PatternFill("solid", fgColor=XL_PRIMARY)
        elif row[0] in ("修正", "新增", "补全"):
            cell.fill = PatternFill("solid", fgColor=XL_WARN)
        elif row[0] == "仍需人工完成":
            cell.fill = PatternFill("solid", fgColor=XL_LIGHT)

ws7.column_dimensions["A"].width = 16
ws7.column_dimensions["B"].width = 22
ws7.column_dimensions["C"].width = 85

# 调整主台账列宽（长文本列）
widths = {"D": 22, "E": 70, "F": 34, "G": 30, "Q": 40, "R": 34, "X": 30}
for col, w in widths.items():
    try:
        ws.column_dimensions[col].width = w
    except Exception:
        pass

wb.save(OUT)
print("saved:", OUT)
print("sheets:", wb.sheetnames)
