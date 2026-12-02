# -*- coding: utf-8 -*-
"""
落实 10_初审_R021-R040 中的 8 条「建议改」+ R036 语义缺口（必改），共 9 条。

原则：
- 每一处改动都能追溯到官方规则原文 / 规则口径补充说明 / 元数据字段字典
- 二选一的地方一律选「不自造规则」的保守方案
- 只改目标单元格；B001 两行与其余 53 条不动
- 逐格留痕到新表 12_建议改落实记录

前置：工作区台账已恢复到 git HEAD 正确版（B1/B2/B3/B4/B5 与终审列状态均在）。
"""
import shutil

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

SRC = "/Users/s/Desktop/黑客松/shein/规则台账_62行判定口径补全.xlsx"
BAK = "/Users/s/Desktop/黑客松/shein/output/台账_建议改落实前备份.xlsx"
shutil.copy2(SRC, BAK)
print("已备份 ->", BAK)

wb = openpyxl.load_workbook(SRC)
ws = wb["01_规则台账"]

# (行, 规则, 列号, 列名, 新值, 依据)
CHANGES = [
    # R021：缺字段不归本条判 reject（原文只讲"同一标签"，缺件是 R005 的事）
    (25, "R021", 14, "N reject",
     "两字段明确分属不同标签。字段缺失不在本条判 reject（原文未明示缺件违规；缺件判定属 R005）。",
     "R021 原文；口径补充说明「未提交：规则明示缺件属于违规时按 reject」——R021 未明示"),
    (25, "R021", 17, "Q 语义缺口",
     "字段缺失时若无法确认同标签关系 → ambiguous，不判 reject。其余可确定判定口径；必要输入缺失或图像不可读属证据不足。",
     "R021 原文；口径补充说明「不可读与缺失」"),

    # R022：B5 阈值隔离已在 K 列；补「固定附签」的"固定"判读口径
    (26, "R022", 11, "K 阈值边界",
     "<80 mm 可用固定附签，也可在包装。≥80 mm 必须在外包装，80 本身属于后者。"
     "（阈值隔离：本 80mm 仅属 R022，禁止与 B001 3.0 的 100mm 共用常量；两者是独立口径，抽公共常量会一次错两条规则。）"
     "（固定判读：附签须以细线形式连接件固定在包装上；图中斜纹纸贴表示遮挡物，不作为固定附签依据。）",
     "R022 原文；口径补充说明「图中斜纹纸贴表示遮挡物，和细线形式的连接件区分」"),

    # R023：「空白边缘」未定义，如实记缺口
    (27, "R023", 17, "Q 语义缺口",
     "「空白边缘」的允许范围未定义（原文与口径补充说明均未给出）；切线贴文字边缘的灰区按 ambiguous，不得自定容差。"
     "其余可确定判定口径；图像不可读属证据不足。",
     "R023 原文「切线只穿过空白边缘可接受」；口径补充说明未定义「空白边缘」"),

    # R026：原文无申报触发条件，不自行扩展为 not_applicable
    (30, "R026", 17, "Q 语义缺口",
     "原文未给申报触发条件（R025 有「申报使用圆标的包装」，本条无）。未申报该标志时的处理未定义，"
     "不得自行扩展为 not_applicable，也不得因无标志直接 reject；触发未知按 ambiguous。",
     "R026 原文；元数据字段字典 declared_mark_type 存在但原文未引用"),

    # R030：「同组」范围未定义
    (34, "R030", 17, "Q 语义缺口",
     "「同组」的界定范围未定义（同一标签 / 同一型号段落 / 其他分组，原文与字典均未指定）；"
     "无法确定同组关系按 ambiguous（已见 O 列），不得自定分组。其余与可确定判定口径一致。",
     "R030 原文「同组型号文字字符高度」；元数据字段字典未定义「同组」"),

    # R035：language_mode 是检查参数，不决定适用性——写进 H 列避免误设 unknown
    (39, "R035", 8, "H 适用条件",
     "按任务指定的本条规则范围审核，applicability=applicable。字段/检查参数未知属于规则内证据不足，不自动改为 unknown。"
     "本条 language_mode 是检查参数，不决定适用性；其缺失或未支持取值按 ambiguous，不设 unknown。",
     "口径补充说明「规则已适用而某个字段、参数不可确认时，仍为 applicable；只有决定规则是否适用的申报条件未知，才用 unknown」；元数据字段字典 language_mode"),

    # R036：触发条件无元数据字段承载——本轮必改的语义缺口
    (40, "R036", 17, "Q 语义缺口",
     "触发条件「任务明确需要『请勿倒置』」无元数据字段承载：字典 §3 scenario 声明值仅 "
     "can_disassemble_in_storage / one_item_per_use / declared_mark_type / declared_color_version / declared_state，"
     "没有表示是否需要请勿倒置的字段。缺失时只能 unknown/ambiguous，不得按行业常识补成新要求；"
     "建议向组织方答疑是否存在未公开字段。其余判定口径按原文确定。",
     "元数据字段字典 §3（scenario 声明值清单）+ 口径补充说明「某条规则需要的场景条件未提供时，记录缺失条件；不得依靠真实行业常识补成新要求」"),

    # R039：区间倒置是自增条件，移出 N、记入 Q
    (43, "R039", 14, "N reject",
     "申报在区间外、单位不支持或明确缺区间。区间倒置（下限>上限）不在本条判 reject。",
     "R039 原文只规定「区间须包含申报值、端点可等、只允许 cm/mm×10」，未规定区间倒置的判定"),
    (43, "R039", 17, "Q 语义缺口",
     "「区间倒置（下限>上限）」的判定未定义，原文与口径补充说明均未涉及；出现时按影响结论的未知处理 -> ambiguous，"
     "不得自造 reject。其余可确定判定口径；端点/单位不可读属证据不足。",
     "R039 原文；口径补充说明未涉及区间倒置"),

    # R040：不可读不等于缺失——写进 O 列
    (44, "R040", 15, "O ambiguous",
     "某项被遮挡不可读 → ambiguous（不可读不等于缺失）；仅完整清晰范围确认某项不存在才按缺失处理，"
     "且缺失不得当作 0。尚无确定违规。",
     "口径补充说明「不可读与缺失：只有完整清晰检查范围内确认不存在，才认定字段缺失；不可读不等于缺失」；R040 原文「不允许把缺失值当作零」"),
]

BEFORE = {}
for r, rid, c, cname, new, basis in CHANGES:
    BEFORE[(r, c)] = ws.cell(r, c).value

for r, rid, c, cname, new, basis in CHANGES:
    ws.cell(r, c).value = new

wb.save(SRC)
print("改完，共", len(CHANGES), "处单元格改动。")

# ---------- 回读校验 ----------
wb2 = openpyxl.load_workbook(SRC)
w2 = wb2["01_规则台账"]
errs = []
for r, rid, c, cname, new, basis in CHANGES:
    actual = w2.cell(r, c).value
    if actual != new:
        errs.append((r, c, "回读不一致"))
    if w2.cell(r, 2).value != rid:
        errs.append((r, c, "规则编号错位"))
print("回读校验:", errs or "全部一致")

# 确认规则原文 E 列 62/62 未被改动
import json, re
off = {}
for line in open("/Users/s/Desktop/黑客松/shein/O2_AI商品审核官_资料包/01_规则包/进阶规则60条.jsonl", encoding="utf-8"):
    if line.strip():
        d = json.loads(line)
        off[d["rule_id"]] = d["rule_text"]
import subprocess
# B001 原文单独取
for v in ("3.0", "3.1"):
    off[("B001", v)] = json.load(open(
        f"/Users/s/Desktop/黑客松/shein/O2_AI商品审核官_资料包/01_规则包/基础规则B001_{v}.json",
        encoding="utf-8"))["rule_text"]
bad_e = []
for r in range(3, 65):
    rid = w2.cell(r, 2).value
    ver = w2.cell(r, 3).value
    key = rid if rid != "B001" else (rid, ver)
    orig = off.get(key)
    if orig and re.sub(r"\s", "", str(w2.cell(r, 5).value or "")) != re.sub(r"\s", "", orig):
        bad_e.append(rid)
print("E 列原文不一致:", bad_e or "无（62/62 逐字一致）")

# ---------- 写留痕表 ----------
if "12_建议改落实记录" in wb2.sheetnames:
    del wb2["12_建议改落实记录"]
wg = wb2.create_sheet("12_建议改落实记录")

THIN = Side(style="thin", color="BFBFBF")
BD = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

wg.cell(1, 1, "12 建议改落实记录（初审 8 条建议改 + R036 语义缺口）——2026-12-03，逐格可核")
wg.merge_cells("A1:G1")
c = wg.cell(1, 1)
c.font = Font(name="微软雅黑", size=12, bold=True, color="FFFFFF")
c.fill = PatternFill("solid", fgColor="1F3864")
c.alignment = Alignment(horizontal="left", vertical="center")
wg.row_dimensions[1].height = 28

wg.cell(2, 1, "二选一处一律取“不自造规则”的保守方案：R021 字段缺失不判 reject；R039 区间倒置不判 reject，改记缺口。"
              "R025/R034/R036 的 M/O 混列（必改 B2）已在上一轮修复，本表不重复。备份：output/台账_建议改落实前备份.xlsx")
wg.merge_cells("A2:G2")
c = wg.cell(2, 1)
c.font = Font(name="微软雅黑", size=9, italic=True, color="595959")
c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
wg.row_dimensions[2].height = 30

HEAD = ["行号", "规则", "列", "改前", "改后", "依据", "决策"]
for i, h in enumerate(HEAD, 1):
    c = wg.cell(3, i, h)
    c.font = Font(name="微软雅黑", size=9, bold=True, color="FFFFFF")
    c.fill = PatternFill("solid", fgColor="2E5C8A")
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    c.border = BD
wg.row_dimensions[3].height = 24


def cut(x, n=110):
    x = str(x).replace("\n", " ")
    return x if len(x) <= n else x[:n] + "…"


row = 4
for r, rid, col, cname, new, basis in CHANGES:
    decision = ""
    if rid in ("R021", "R039") and col == 14:
        decision = "二选一取①：不判 reject，改记缺口（不自造规则）"
    vals = [r, rid, cname, cut(BEFORE[(r, col)]), cut(new), basis, decision]
    for i, v in enumerate(vals, 1):
        c = wg.cell(row, i, v)
        c.font = Font(name="微软雅黑", size=9)
        c.alignment = Alignment(vertical="top", wrap_text=True, horizontal="left")
        c.border = BD
    wg.cell(row, 1).alignment = Alignment(horizontal="center", vertical="top")
    wg.cell(row, 2).alignment = Alignment(horizontal="center", vertical="top")
    wg.row_dimensions[row].height = 72
    row += 1

for col, w in {"A": 7, "B": 9, "C": 14, "D": 50, "E": 50, "F": 46, "G": 30}.items():
    wg.column_dimensions[col].width = w
wg.freeze_panes = "A4"

wb2.save(SRC)
print("已写入留痕表，行数:", row - 4)
print("工作表数:", len(wb2.sheetnames))
