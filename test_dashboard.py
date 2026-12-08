#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看板数据的最小闭环测试：只断言口径自洽，不锁死具体数字。"""
import json

import dashboard


def check(cond, label, fails):
    print(("  ✓ " if cond else "  ✗ ") + label)
    if not cond:
        fails.append(label)


def main():
    fails = []
    m = dashboard.metrics()

    check(m["ok"] and m["total"] > 0, "有实测数据", fails)
    check(sum(m["labels"].values()) == m["total"], "结论分布合计等于总量", fails)
    check(sum(m["applicability"].values()) == m["total"], "适用性合计等于总量", fails)
    check(m["accuracy"]["n"] <= m["total"], "比对条数不超过总量", fails)
    check(all(r["total"] > 0 for r in m["rules"]), "每条规则至少 1 个单元", fails)
    check(sum(b["count"] for b in m["latency"]["buckets"]) == m["latency"]["n"],
          "耗时分桶合计等于有耗时的条数", fails)
    check(m["gaps"]["evidence"] + m["gaps"]["rule"] == m["gaps"]["records"],
          "缺口分类合计等于侧车记录数", fails)
    check(bool(m["rules"][0].get("title")), "规则标题能补齐（policy.json 缺失时回落 rules.jsonl）", fails)
    check(len(m["units"]) == m["total"], "单元明细条数等于总量", fails)
    check({u["label"] for u in m["units"]} <= {"pass", "reject", "ambiguous", "None"},
          "单元明细的结论都在枚举内", fails)
    check(all(isinstance(i["count"], int) and i["count"] > 0 for i in m["gaps"]["items"]),
          "缺口条目计数为正整数", fails)
    try:
        json.dumps(m, allow_nan=False)
        check(True, "payload 不含 NaN/Infinity", fails)
    except ValueError:
        check(False, "payload 不含 NaN/Infinity", fails)

    print(("全部通过" if not fails else f"失败 {len(fails)} 项"))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
