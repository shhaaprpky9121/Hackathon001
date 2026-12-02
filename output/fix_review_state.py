# -*- coding: utf-8 -*-
"""
让「待复核」这一步真正能走通。

现状问题：
  01_规则台账 的 X 列（A终审）62 行全部写着同一句提示语
  「待负责人A逐条终审并填写意见、日期；本表未执行验收」。
  这一列本该是 A 写结论/意见/日期的地方，被提示语占住后，
  A 只能在那句话上插字，签出来的东西既不是提示也不是签署。

处理：
  1. X 列清空，恢复成「未签署」状态；
  2. 把 X 列的填写规范写进 00_填写说明（并给出格式与示例）；
  3. 06_复核签收 的 R1 行预填「复核范围 + 提交条数」这两个客观事实，
     日期/复核人/通过数/退回数/主要问题 留给 A 填。
"""
import shutil

import openpyxl
from openpyxl.styles import Alignment, Font

SRC = "/Users/s/Desktop/黑客松/shein/规则台账_62行判定口径补全.xlsx"
BAK = "/Users/s/Desktop/黑客松/shein/output/台账_复核状态修正前备份.xlsx"
shutil.copy2(SRC, BAK)
print("已备份 ->", BAK)

wb = openpyxl.load_workbook(SRC)

# ---------- 1. 清空 X 列 ----------
ws = wb["01_规则台账"]
cleared = 0
for r in range(3, 65):
    if not ws.cell(r, 2).value:
        continue
    if ws.cell(r, 24).value:
        ws.cell(r, 24).value = None
        cleared += 1
print(f"X 列清空 {cleared} 格")

# 表头补一句填写要求，避免 A 不知该写什么
h = ws.cell(2, 24)
h.value = "A终审(结论/意见/日期)　→ 例：通过｜已核对H–R与原文一致｜2026-12-05"
h.alignment = Alignment(wrap_text=True, vertical="center")

# ---------- 2. 00_填写说明 补 X 列规范 ----------
wd = wb["00_填写说明"]
rows = []
for r in range(1, wd.max_row + 1):
    if wd.cell(r, 1).value:
        rows.append((r, str(wd.cell(r, 1).value)))

# 在第 5 条（流程）之后插入两行
anchor = None
for r, text in rows:
    if text.startswith("5.") and "待复核" in text:
        anchor = r
        break

if anchor:
    wd.insert_rows(anchor + 1, 2)
    wd.cell(anchor + 1, 1, "6. X 列（A终审）只写三样，用「｜」分隔：结论｜意见｜日期。"
                            "例：通过｜H–R 与原文逐字核对一致，K 列边界已确认｜2026-12-05。"
                            "退回时写：退回｜Q39 区间倒置判 reject 无原文依据，改成归 ambiguous｜2026-12-05。")
    wd.cell(anchor + 2, 1, "7. 原第 6 条顺延：黄底列必须先想清楚再填，不要留空；"
                            "灰字/【待填】是模板占位，不能直接提交。")
    for dr in (1, 2):
        c = wd.cell(anchor + dr, 1)
        c.font = Font(name="微软雅黑", size=10)
        c.alignment = Alignment(wrap_text=True, vertical="top")
    # 原第 6 条改为第 8 条，避免编号冲突
    for r, text in rows:
        if text.startswith("6."):
            wd.cell(r + 2 if r > anchor else r, 1, "8." + text[2:])
            break

# ---------- 3. 06_复核签收 预填客观事实 ----------
w6 = wb["06_复核签收"]
w6.cell(3, 4, "01_规则台账 全部 62 条（B001 两版本 + R001–R060）；其中 R021–R040 已有初审意见，见 10_初审_R021-R040")
w6.cell(3, 5, 62)
for c in (4, 5):
    cell = w6.cell(3, c)
    cell.font = Font(name="微软雅黑", size=9)
    cell.alignment = Alignment(wrap_text=True, vertical="top")

wb.save(SRC)
print("已保存")

# ---------- 回读核对 ----------
wb2 = openpyxl.load_workbook(SRC)
w2 = wb2["01_规则台账"]
left = sum(1 for r in range(3, 65) if w2.cell(r, 2).value and w2.cell(r, 24).value)
print("X 列仍非空的行数（应为 0）：", left)
print("X 列表头：", w2.cell(2, 24).value)
w = wb2["00_填写说明"]
for r in range(4, 12):
    v = w.cell(r, 1).value
    if v:
        print(f"  {r}: {str(v)[:80]}")
w6b = wb2["06_复核签收"]
print("06 R1 行：", [w6b.cell(3, c).value for c in range(1, 6)])
