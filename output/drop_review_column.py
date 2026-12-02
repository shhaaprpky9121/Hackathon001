# -*- coding: utf-8 -*-
"""
按用户要求删除 01_规则台账 的 X 列（A终审列，第24列），并清理所有指向它的悬空引用：
- 00_填写说明：第5条改述、删除第6条（整条讲 X 列填法）
- 09_台账审核流程：S9 改为不依赖 X 列的复核签收；S11 表述微调
- 06_复核签收：标题去掉「逐条终审」

只删这一列；Y/Z 列（artifact_version / 规则族）左移一列，值不变。
"""
import shutil

import openpyxl
from openpyxl.styles import Alignment

SRC = "/Users/s/Desktop/黑客松/shein/规则台账_62行判定口径补全.xlsx"
BAK = "/Users/s/Desktop/黑客松/shein/output/台账_删终审列前备份.xlsx"
shutil.copy2(SRC, BAK)
print("已备份 ->", BAK)

wb = openpyxl.load_workbook(SRC)
ws = wb["01_规则台账"]

# 前置确认：第24列确实是 A终审列
assert "A终审" in str(ws.cell(2, 24).value), "第24列不是 A终审列，停止"
print("待删列确认:", ws.cell(2, 24).value)

# 记录删除前后的 25/26 列，验证左移后值不变
y_before = [ws.cell(r, 25).value for r in range(1, ws.max_row + 1)]
z_before = [ws.cell(r, 26).value for r in range(1, ws.max_row + 1)]

ws.delete_cols(24)

y_after = [ws.cell(r, 24).value for r in range(1, ws.max_row + 1)]
z_after = [ws.cell(r, 25).value for r in range(1, ws.max_row + 1)]
assert y_before == y_after, "artifact_version 列左移后值变化"
assert z_before == z_after, "规则族列左移后值变化"
print("左移校验: artifact_version / 规则族 值不变 ✓")
print("01 表现列数:", ws.max_column)

# ---------- 00_填写说明 ----------
w0 = wb["00_填写说明"]
found5 = found6 = None
for r in range(1, w0.max_row + 1):
    v = str(w0.cell(r, 1).value or "")
    if v.startswith("5. 填完自己那部分"):
        found5 = r
    if v.startswith("6. X 列（A终审）"):
        found6 = r
assert found5 and found6, "未找到待改的说明行"

w0.cell(found5, 1).value = (
    "5. 填完自己那部分 → W 列改成「待复核」 → 复核结果记进 06_复核签收。"
    "不再设 A 终审签字列；退回项在 06 表写明改了哪格、为什么改。"
)
w0.cell(found5, 1).alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
print("00 第5条已改述（行%d）" % found5)

w0.delete_rows(found6, 1)  # 删第6条整行，后续行上移
print("00 第6条（X列填法）已删除（原行%d）" % found6)

# ---------- 09_台账审核流程 ----------
w9 = wb["09_台账审核流程"]
for r in range(1, w9.max_row + 1):
    a = str(w9.cell(r, 1).value or "")
    if "S9" in a:
        w9.cell(r, 1).value = "S9 复核签收（记入 06 表）"
        w9.cell(r, 2).value = "A"
        w9.cell(r, 3).value = "全部定稿列 + 06_复核签收"
        w9.cell(r, 4).value = (
            "复核本轮定稿口径，把提交数、通过数、退回数、主要问题记进 06 表；"
            "不再逐格签 X 列"
        )
        w9.cell(r, 5).value = "06 表本轮记录完整；退回项写明改了哪格、为什么改"
        print("09 S9 已改（行%d）" % r)
    if "S11" in a:
        v = str(w9.cell(r, 4).value or "")
        if "终审后" in v:
            w9.cell(r, 4).value = v.replace("终审后", "复核后")
            print("09 S11 表述已微调（行%d）" % r)

# ---------- 06_复核签收 ----------
w6 = wb["06_复核签收"]
t = str(w6.cell(1, 1).value or "")
if "逐条终审" in t:
    w6.cell(1, 1).value = t.replace("A 逐条终审记录", "按轮次的复核签收记录")
    print("06 标题已改述")

wb.save(SRC)
print("已保存")

# ---------- 全局悬空引用检查 ----------
wb2 = openpyxl.load_workbook(SRC)
hits = []
for sn in wb2.sheetnames:
    s = wb2[sn]
    for r in range(1, s.max_row + 1):
        for c in range(1, s.max_column + 1):
            v = str(s.cell(r, c).value or "")
            if "X 列" in v or "X列" in v or "A 终审" in v or "A终审" in v or "逐条终审" in v:
                hits.append((sn, r, c, v[:70]))
print("残留终审引用:", hits or "无 ✓")
print("工作表数:", len(wb2.sheetnames))
