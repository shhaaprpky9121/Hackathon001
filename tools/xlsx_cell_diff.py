#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
xlsx 单元格级对比：解决「两人改了同一份工作簿，Git 说 binary files differ，到底谁改了什么」。

Git 对 xlsx 只能整份二选一，但把两份拆到单元格粒度，就能看出真实差异，
从而人工把两边的改动合进一份。这是二进制冲突唯一可操作的解法。

用法：
    # 工作区当前版本 vs 上一次提交（最常用）
    python3 tools/xlsx_cell_diff.py 规则台账_62行判定口径补全.xlsx

    # 工作区 vs 指定提交
    python3 tools/xlsx_cell_diff.py 规则台账_62行判定口径补全.xlsx --against bf0c60c

    # 两个文件直接对比（比如合并前，把对方那份拉到本地再比）
    python3 tools/xlsx_cell_diff.py A.xlsx --other B.xlsx

    # 只看某张表、限制输出条数
    python3 tools/xlsx_cell_diff.py A.xlsx --sheet 01_规则台账 --limit 50

退出码：0 = 无差异；1 = 有差异；2 = 出错。
"""
import argparse
import os
import subprocess
import sys
import tempfile

try:
    import openpyxl
except ImportError:
    sys.exit("需要 openpyxl：python3 -m pip install --user openpyxl")


def load(path):
    """读取工作簿，返回 {sheet: {cell: value}}。只读值，不碰样式。"""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
    data = {}
    for ws in wb.worksheets:
        cells = {}
        for row in ws.iter_rows():
            for c in row:
                if c.value is None:
                    continue
                v = c.value
                if isinstance(v, str):
                    v = v.strip()
                    if v == "":
                        continue
                cells[c.coordinate] = v
        data[ws.title] = cells
    wb.close()
    return data


def cell_of(path, rev):
    """把某个提交里的文件导出到临时文件后读取。"""
    tmp = os.path.join(tempfile.mkdtemp(), "rev.xlsx")
    try:
        blob = subprocess.run(
            ["git", "show", f"{rev}:{path}"],
            capture_output=True, check=True,
        ).stdout
    except subprocess.CalledProcessError:
        sys.exit(f"取不到 {rev}:{path}——确认路径相对仓库根目录，且该提交里存在此文件")
    with open(tmp, "wb") as f:
        f.write(blob)
    return load(tmp)


def short(v, n=42):
    s = str(v).replace("\n", "⏎")
    return s if len(s) <= n else s[:n] + "…"


def diff(a, b, sheet_filter=None, limit=None):
    """a=旧，b=新。返回差异列表。"""
    out = []
    sheets_a, sheets_b = set(a), set(b)
    for s in sorted(sheets_a - sheets_b):
        out.append(("SHEET_REMOVED", s, "", "", f"整张表被删除（{len(a[s])} 个非空单元格）"))
    for s in sorted(sheets_b - sheets_a):
        out.append(("SHEET_ADDED", s, "", "", f"整张表新增（{len(b[s])} 个非空单元格）"))

    for s in sorted(sheets_a & sheets_b):
        if sheet_filter and s != sheet_filter:
            continue
        ca, cb = a[s], b[s]
        for addr in sorted(set(ca) | set(cb)):
            va, vb = ca.get(addr), cb.get(addr)
            if va == vb:
                continue
            if va is None:
                out.append(("ADDED", s, addr, "", short(vb)))
            elif vb is None:
                out.append(("DELETED", s, addr, short(va), ""))
            else:
                out.append(("CHANGED", s, addr, short(va), short(vb)))
    return out[:limit] if limit else out


def main():
    ap = argparse.ArgumentParser(description="xlsx 单元格级对比")
    ap.add_argument("file", help="工作区里的文件路径")
    ap.add_argument("--against", default="HEAD", help="对比的提交（默认 HEAD）")
    ap.add_argument("--other", help="改为与另一个本地文件对比")
    ap.add_argument("--sheet", help="只看这张表")
    ap.add_argument("--limit", type=int, help="最多输出多少条")
    args = ap.parse_args()

    if not os.path.exists(args.file):
        sys.exit(f"文件不存在：{args.file}")

    new = load(args.file)
    if args.other:
        if not os.path.exists(args.other):
            sys.exit(f"对比文件不存在：{args.other}")
        old = load(args.other)
        label_old = args.other
    else:
        old = cell_of(args.file, args.against)
        label_old = args.against

    rows = diff(old, new, args.sheet, args.limit)

    print("=" * 78)
    print(f"对比：{label_old}  →  {args.file}")
    if args.sheet:
        print(f"范围：仅 {args.sheet}")
    print("=" * 78)

    if not rows:
        print("两份文件在单元格层面完全一致。")
        print("（若 git 仍报 binary files differ，说明差异只在样式/批注/隐藏属性，不影响数据）")
        return 0

    counts = {}
    for kind, *_ in rows:
        counts[kind] = counts.get(kind, 0) + 1
    print("差异统计：" + " ｜ ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print()

    cur = None
    for kind, sheet, addr, va, vb in rows:
        if sheet != cur:
            print(f"\n【{sheet}】")
            cur = sheet
        if kind == "CHANGED":
            print(f"  {addr:<7} 改  {va}")
            print(f"  {'':<7}  →  {vb}")
        elif kind == "ADDED":
            print(f"  {addr:<7} 增  {vb}")
        elif kind == "DELETED":
            print(f"  {addr:<7} 删  {va}")
        else:
            print(f"  {kind}  {vb}")

    print()
    print("-" * 78)
    print("合并建议：把这份输出发给改动方，让 TA 指出哪几格是 TA 的；")
    print("按「格子地址」逐格确认后再写回，不要整份覆盖——整份覆盖会丢掉对方的改动。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
