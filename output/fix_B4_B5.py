# -*- coding: utf-8 -*-
"""
B4 / B5 修正。

B4  T 列「对照组」由一句叙述改成可执行的 是/否 枚举：
    只有公开集里真有样例的规则才标「是」——没有样例就配不出对照组，
    而对照组是「全对才得分」的项目，摊到 62 条上性价比极低。

B5  R022 的 K 列补一句阈值隔离说明：它的 80mm 与 B001 3.0 的 100mm
    是两个独立口径，实现时最容易被抽成一个公共常量，一次错两条规则。
"""
import json
import os
import shutil

import openpyxl
from openpyxl.styles import Alignment, Font

SRC = "/Users/s/Desktop/黑客松/shein/规则台账_62行判定口径补全.xlsx"
BAK = "/Users/s/Desktop/黑客松/shein/output/台账_B4B5修正前备份.xlsx"
DEV = "/Users/s/Desktop/黑客松/shein/O2_AI商品审核官_资料包/03_公开开发集/inputs/audit_inputs.jsonl"

shutil.copy2(SRC, BAK)
print("已备份 ->", BAK)

# 公开集真实覆盖的规则（不靠记忆，直接数）
covered = set()
with open(DEV, encoding="utf-8") as f:
    for line in f:
        if line.strip():
            covered.add(json.loads(line)["rule_id"])
print("公开集覆盖规则：", sorted(covered), f"（{len(covered)} 条）")

wb = openpyxl.load_workbook(SRC)
ws = wb["01_规则台账"]

YES = "是（公开集有样例，纳入）"
NO = "否（无公开样例，暂不纳入，最后再攻）"

changes = []
for r in range(3, 65):
    rid = ws.cell(r, 2).value
    if not rid:
        continue
    rid = str(rid)

    # ---- B4 ----
    cell = ws.cell(r, 20)
    before = str(cell.value or "")
    after = YES if rid in covered else NO
    if before != after:
        cell.value = after
        changes.append((r, rid, "T 对照组", before, after))

    # ---- B5：仅 R022 ----
    if rid == "R022":
        k = ws.cell(r, 11)
        before_k = str(k.value or "")
        if "禁止与 B001" not in before_k:
            note = ("（阈值隔离：本 80mm 仅属 R022，禁止与 B001 3.0 的 100mm 共用常量；"
                    "两者是独立口径，抽公共常量会一次错两条规则。）")
            k.value = before_k + note
            k.alignment = Alignment(wrap_text=True, vertical="top")
            changes.append((r, rid, "K 阈值边界", before_k, str(k.value)))

wb.save(SRC)
print(f"改完 {len(changes)} 格")

# ---------- 回读核对 ----------
wb2 = openpyxl.load_workbook(SRC)
w2 = wb2["01_规则台账"]
yes, no, other = [], [], []
for r in range(3, 65):
    rid = w2.cell(r, 2).value
    if not rid:
        continue
    v = str(w2.cell(r, 20).value or "")
    (yes if v.startswith("是") else no if v.startswith("否") else other).append(rid)
print(f"T 列：是 {len(yes)} 条 {yes}")
print(f"     否 {len(no)} 条")
print(f"     其他（应为空）：{other}")
k22 = [str(w2.cell(r, 11).value) for r in range(3, 65) if w2.cell(r, 2).value == "R022"][0]
print("R022 K 列结尾：", k22[-90:])

# ---------- 追加到修正记录 ----------
wg = wb2["11_批量修正记录"]
row = wg.max_row + 1
while row > 4 and all(wg.cell(row - 1, c).value in (None, "") for c in range(1, 7)):
    row -= 1
row += 1

BASIS = {
    "T 对照组": "验收细则：对照组「全部成员合法且 label 和 applicability 均正确才得分」，需真实样例才配得出",
    "K 阈值边界": "R022 原文「小于 80」；B001 3.0 原文「小于 100 毫米」——两条独立阈值",
}


def cut(x, n=90):
    x = str(x).replace("\n", " ")
    return x if len(x) <= n else x[:n] + "…"


for r, rid, col, before, after in changes:
    for i, v in enumerate([r, rid, col, cut(before), cut(after), BASIS.get(col, "")], 1):
        c = wg.cell(row, i, v)
        c.font = Font(name="微软雅黑", size=9)
        c.alignment = Alignment(vertical="top", wrap_text=True, horizontal="left")
    row += 1

wb2.save(SRC)
print(f"修正记录已追加 {len(changes)} 行，现有 {wg.max_row - 3} 条")
