# -*- coding: utf-8 -*-
"""
批量修正台账 01 表中的三处协议级问题（B1 / B2 / B3）。

B1  P 列末句「业务缺件、不可读和规则缺口按本条处理」→ 改为与口径一致的表述
B2  M / O 列里混入的跨字段联动约束 → 移出，追加到 H 列（适用条件）
B3  S 列自造的 R0xx-T01 / B001-xx-xx 用例编号（05 表中不存在）→ 改为「未登记」表述

只改这四列（H/M/O/P/S），其余列一律不动；B001 两行手写的 M/O 条件式写法保持原样。
所有改动写入新表 11_批量修正记录，便于 A 逐格核对。
"""
import re
import shutil

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

SRC = "/Users/s/Desktop/黑客松/shein/规则台账_62行判定口径补全.xlsx"
BAK = "/Users/s/Desktop/黑客松/shein/output/台账_批量修正前备份.xlsx"
shutil.copy2(SRC, BAK)
print("已备份 ->", BAK)

wb = openpyxl.load_workbook(SRC)
ws = wb["01_规则台账"]

# ---------- 待替换的三种形态 ----------
P_OLD = "业务缺件、不可读和规则缺口按本条处理。"
P_NEW = ("业务缺件与不可读不属 error——按口径「不可读不等于缺失」，仅在完整清晰检查范围内确认"
         "不存在才可判 reject，不可读按 ambiguous 处理。")

RE_M_MIX = re.compile(r"\s*明确不适用统一输出pass/not_applicable，reason_code=rule_not_applicable。?")
RE_O_MIX = re.compile(r"\s*适用条件未知时unknown/ambiguous，已适用但证据不足时applicable/ambiguous。?")

LINK = (" 联动约束：not_applicable → label=pass 且 reason_code=rule_not_applicable；"
        "unknown → label=ambiguous；已适用但证据不足 → applicable + ambiguous。")

RE_S_R = re.compile(r"^R\d{3}-T\d+（建议自测，未执行）：")
RE_S_B001 = re.compile(r"^建议自测 B001-[\w.-]+：")
RE_S_B001_ID = re.compile(r"B001-\d+-\d+：")

changes = []  # (行, 规则, 列, 改前, 改后)


def rec(r, rid, col, before, after):
    changes.append((r, rid, col, str(before), str(after)))


for r in range(3, 65):
    rid = ws.cell(r, 2).value
    if not rid:
        continue
    rid = str(rid)

    # ---- B1：P 列 ----
    p = ws.cell(r, 16).value
    if p and P_OLD in str(p):
        new = str(p).replace(P_OLD, P_NEW)
        ws.cell(r, 16).value = new
        rec(r, rid, "P error", P_OLD, P_NEW)

    # ---- B2：M / O 列的联动约束 → 移到 H ----
    h = str(ws.cell(r, 8).value or "")
    moved = []
    m = ws.cell(r, 13).value
    if m and RE_M_MIX.search(str(m)):
        new_m = RE_M_MIX.sub("", str(m)).strip()
        if new_m != str(m).strip():
            ws.cell(r, 13).value = new_m
            rec(r, rid, "M pass", m, new_m)
            moved.append("not_applicable 分支")
    o = ws.cell(r, 15).value
    if o and RE_O_MIX.search(str(o)):
        new_o = RE_O_MIX.sub("", str(o)).strip()
        if new_o != str(o).strip():
            ws.cell(r, 15).value = new_o
            rec(r, rid, "O ambiguous", o, new_o)
            moved.append("unknown / 证据不足分支")

    if moved and "联动约束" not in h:
        new_h = h + LINK
        ws.cell(r, 8).value = new_h
        rec(r, rid, "H 适用条件", h, new_h)

    # ---- B3：S 列自造用例编号 ----
    s = ws.cell(r, 19).value
    if s:
        new_s = str(s)
        new_s = RE_S_R.sub("自测建议（未登记，未执行）：", new_s)
        new_s = RE_S_B001.sub("自测建议（未登记，未执行）：", new_s)
        new_s = RE_S_B001_ID.sub("另例：", new_s)
        if new_s != str(s):
            ws.cell(r, 19).value = new_s
            rec(r, rid, "S 陷阱用例", s, new_s)

wb.save(SRC)
print(f"改完，共 {len(changes)} 处单元格改动。")

# ---------- 复核 ----------
wb2 = openpyxl.load_workbook(SRC)
w2 = wb2["01_规则台账"]
left = {"P": 0, "M": 0, "O": 0, "S": 0}
for r in range(3, 65):
    if not w2.cell(r, 2).value:
        continue
    if P_OLD in str(w2.cell(r, 16).value or ""):
        left["P"] += 1
    if "明确不适用统一输出pass" in str(w2.cell(r, 13).value or ""):
        left["M"] += 1
    if "适用条件未知时unknown/ambiguous" in str(w2.cell(r, 15).value or ""):
        left["O"] += 1
    if re.search(r"R\d{3}-T\d+|B001-\d+-\d+", str(w2.cell(r, 19).value or "")):
        left["S"] += 1
print("残留检查：", left, "（全为 0 才算干净）")

# ---------- 写修改记录表 ----------
if "11_批量修正记录" in wb2.sheetnames:
    del wb2["11_批量修正记录"]
wg = wb2.create_sheet("11_批量修正记录")

THIN = Side(style="thin", color="BFBFBF")
BD = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

wg.cell(1, 1, "11 批量修正记录（B1 / B2 / B3）——2026-12-03，逐格可核")
wg.merge_cells("A1:F1")
c = wg.cell(1, 1)
c.font = Font(name="微软雅黑", size=12, bold=True, color="FFFFFF")
c.fill = PatternFill("solid", fgColor="1F3864")
c.alignment = Alignment(horizontal="left", vertical="center")
wg.row_dimensions[1].height = 28

wg.cell(2, 1, "只改了 H / M / O / P / S 五列；B001 两行手写的 M/O 条件式写法保持原样未动。"
              "备份：output/台账_批量修正前备份.xlsx")
wg.merge_cells("A2:F2")
c = wg.cell(2, 1)
c.font = Font(name="微软雅黑", size=9, italic=True, color="595959")
c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
wg.row_dimensions[2].height = 28

HEAD = ["行号", "规则", "列", "修正前（截断）", "修正后（截断）", "依据"]
for i, h in enumerate(HEAD, 1):
    c = wg.cell(3, i, h)
    c.font = Font(name="微软雅黑", size=9, bold=True, color="FFFFFF")
    c.fill = PatternFill("solid", fgColor="2E5C8A")
    c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    c.border = BD
wg.row_dimensions[3].height = 24

BASIS = {
    "P error": "口径补充说明「不可读与缺失」「下载失败：error，不是ambiguous」",
    "M pass": "output.schema：applicability 与 label 的联动约束，不属于 pass 条件",
    "O ambiguous": "同上；unknown 与「已适用但证据不足」是两种不同分支",
    "H 适用条件": "同上，联动约束归属适用性口径",
    "S 陷阱用例": "05_陷阱与对照组仅有 E1-01~E1-07 与 CG-01，自造编号为悬空引用",
}


def cut(x, n=90):
    x = str(x).replace("\n", " ")
    return x if len(x) <= n else x[:n] + "…"


row = 4
for r, rid, col, before, after in changes:
    vals = [r, rid, col, cut(before), cut(after), BASIS.get(col, "")]
    for i, v in enumerate(vals, 1):
        c = wg.cell(row, i, v)
        c.font = Font(name="微软雅黑", size=9)
        c.alignment = Alignment(vertical="top", wrap_text=True, horizontal="left")
        c.border = BD
    wg.cell(row, 1).alignment = Alignment(horizontal="center", vertical="top")
    wg.cell(row, 3).alignment = Alignment(horizontal="center", vertical="top")
    wg.row_dimensions[row].height = 46
    row += 1

for col, w in {"A": 7, "B": 9, "C": 15, "D": 58, "E": 58, "F": 40}.items():
    wg.column_dimensions[col].width = w
wg.freeze_panes = "A4"

wb2.save(SRC)
print("已写入修改记录，行数：", row - 4)
print("工作表数：", len(wb2.sheetnames))
