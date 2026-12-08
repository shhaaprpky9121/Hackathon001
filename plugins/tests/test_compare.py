#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""版本比较测试（L-FUNC-16）。

    python3 plugins/tests/test_compare.py

断言：修复、新增错误、未变化三个集合与手工推导一致；规则版本不混算；
基线里缺的单元单列；质量插件缺席时比较能力自动降级而不是报错。
"""
import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(HERE)
sys.path.insert(0, PLUGINS)

evalcli = importlib.import_module("evaluate_cli")

ok, bad = [], []


def check(name, cond, detail=""):
    (ok if cond else bad).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + (("　" + detail) if detail and not cond else ""))


def task(uid, version="3.0"):
    return {"audit_unit_id": uid, "sample_id": uid, "rule_id": "B001", "rule_version": version,
            "review_date": "2026-06-15", "metadata": {},
            "materials": [{"material_id": "m1", "page_index": 1,
                           "relative_path": "assets/a.png",
                           "media_type": "image/png", "role": "package_photos"}]}


def ref(uid, label, version="3.0"):
    return {"audit_unit_id": uid, "rule_id": "B001", "rule_version": version,
            "label": label, "applicability": "applicable"}


def pred(uid, label, version="3.0"):
    return {"audit_unit_id": uid, "rule_id": "B001", "rule_version": version,
            "execution_status": "completed", "label": label,
            "applicability": "applicable", "reason_code": "x", "reason": "x",
            "evidence": [{"material_id": "m1", "page_index": 1, "fact": "型号：A"}],
            "artifact_version": "a", "trace_id": "t",
            "latency_ms": 1.0, "cost_units": None}


def main():
    # u1: 错 → 对   = fixed
    # u2: 对 → 错   = new_error
    # u3: 对 → 对   = unchanged
    # u4: 错 → 错（不同错法） = changed_still_wrong
    # u5: 基线里没有 = missing_in_baseline
    inputs = [task("u1"), task("u2"), task("u3"), task("u4"), task("u5")]
    refs = [ref("u1", "pass"), ref("u2", "pass"), ref("u3", "reject"),
            ref("u4", "pass"), ref("u5", "pass")]
    baseline = [pred("u1", "reject"), pred("u2", "pass"), pred("u3", "reject"),
                pred("u4", "reject")]
    current = [pred("u1", "pass"), pred("u2", "reject"), pred("u3", "reject"),
               pred("u4", "ambiguous"), pred("u5", "pass")]

    print("[1] 五类变化逐单元判定")
    c = evalcli.compare(baseline, inputs, current, refs)
    check("比较可用", c.get("available") is True, str(c.get("reason")))
    n = c["counts"]
    check("修复 1", n["fixed"] == 1, str(n))
    check("新增错误 1", n["new_error"] == 1, str(n))
    check("未变化 1", n["unchanged"] == 1, str(n))
    check("仍错但改变 1", n["changed_still_wrong"] == 1, str(n))
    check("基线缺失 1", n["missing_in_baseline"] == 1, str(n))
    detail = {d["audit_unit_id"]: d["change"] for d in c["details"]}
    check("u1 = fixed", detail.get("u1") == "fixed", str(detail))
    check("u2 = new_error", detail.get("u2") == "new_error", str(detail))
    check("u5 记为基线缺失", detail.get("u5") == "missing_in_baseline", str(detail))

    print("[2] 规则版本不混算")
    inputs2 = [task("v1", "3.0"), task("v1b", "3.1")]
    refs2 = [ref("v1", "pass", "3.0"), ref("v1b", "reject", "3.1")]
    base2 = [pred("v1", "reject", "3.0"), pred("v1b", "reject", "3.1")]
    cur2 = [pred("v1", "pass", "3.0"), pred("v1b", "reject", "3.1")]
    c2 = evalcli.compare(base2, inputs2, cur2, refs2)
    check("按 B001@3.0 / B001@3.1 分组", set(c2["groups"]) == {"B001@3.0", "B001@3.1"},
          str(list(c2["groups"])))
    check("3.0 组修复 1", c2["groups"]["B001@3.0"]["fixed"] == 1, str(c2["groups"]["B001@3.0"]))
    check("3.1 组未变化 1", c2["groups"]["B001@3.1"]["unchanged"] == 1, str(c2["groups"]["B001@3.1"]))

    print("[3] 质量插件缺席时降级")
    from unittest.mock import patch
    with patch.object(evalcli.loader, "registry", return_value={"plugins": {}}):
        c3 = evalcli.compare(baseline, inputs, current, refs)
    check("标记不可用", c3.get("available") is False)
    check("给出原因而不是抛错", bool(c3.get("reason")))

    print("[4] 基线全部正确 → 只应出现 unchanged")
    base_ok = [pred("u1", "pass"), pred("u2", "pass"), pred("u3", "reject"),
               pred("u4", "pass"), pred("u5", "pass")]
    c4 = evalcli.compare(base_ok, inputs, base_ok, refs)
    check("修复 0 / 新增 0", c4["counts"]["fixed"] == 0 and c4["counts"]["new_error"] == 0,
          str(c4["counts"]))
    check("未变化 = 全部 5", c4["counts"]["unchanged"] == 5, str(c4["counts"]))

    print("\n" + "=" * 60)
    print("通过 %d 项，失败 %d 项" % (len(ok), len(bad)))
    if bad:
        print("失败项：" + "、".join(bad))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
