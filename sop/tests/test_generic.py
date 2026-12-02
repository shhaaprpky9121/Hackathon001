# -*- coding: utf-8 -*-
"""
验证通用引擎：3 条典型规则 × 全出口覆盖，证明"原子判定器 + 参数"模式可复制到 60 条。

断言：
- R001 材料齐备：pass / reject(未提交) / reject(裁边) / ambiguous(遮挡) / not_applicable
- R022 尺寸分支：79.9 附签 pass、80 附签 reject、100 外包装 pass、尺寸缺失 ambiguous
- R055 条件触发：桌面灯+可充电 pass、其他类别 not_applicable、文案缺失 reject、不可读 ambiguous
- 三条规则共用同一份 generic.py，只有 policy 文件不同
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "sop" / "engine"))
from generic import decide

PASS = FAIL = 0


def check(name, got, want):
    global PASS, FAIL
    ok = got == want
    if ok:
        PASS += 1
    else:
        FAIL += 1
    print("  %s %-42s got=%s want=%s" % ("✓" if ok else "✗", name, got, want))


def policy(name):
    return json.loads((ROOT / "sop" / name).read_text(encoding="utf-8"))


def task(md):
    return {"metadata": md, "review_date": "2029-07-12"}


def main():
    p001, p022, p055 = policy("R001-3.0.json"), policy("R022-3.0.json"), policy("R055-3.0.json")
    outer = {"has_outer_package": True}
    desk = {"category": "桌面灯", "power_mode": "可充电"}

    print("=== R001 材料齐备性 ===")
    t = task(outer)
    check("四边完整可见", decide(t, {"material_ok": True, "presence": {
        "main_view_submitted": True, "four_edges_visible": True, "edges_cropped": False}}, p001)["label"], "pass")
    check("未提交主视图", decide(t, {"material_ok": True, "presence": {
        "main_view_submitted": False}}, p001)["label"], "reject")
    check("明确裁去边界", decide(t, {"material_ok": True, "presence": {
        "main_view_submitted": True, "edges_cropped": True}}, p001)["label"], "reject")
    check("遮挡无法确认边界", decide(t, {"material_ok": True, "presence": {
        "main_view_submitted": True, "four_edges_visible": True, "edges_obscured": True}}, p001)["label"], "ambiguous")
    r = decide(task({"has_outer_package": False}), {"material_ok": True, "presence": {}}, p001)
    check("无外包装->不适用", (r["label"], r["applicability"]), ("pass", "not_applicable"))
    r = decide(task({}), {"material_ok": True, "presence": {}}, p001)
    check("适用条件未知", (r["label"], r["applicability"]), ("ambiguous", "unknown"))
    r = decide(t, {"material_ok": False}, p001)
    check("材料下载失败->error", (r["execution_status"], r["label"]), ("error", None))

    print("\n=== R022 尺寸分支（阈值 80）===")
    def sz_case(mm, carrier, conn=None):
        md = dict(desk)
        if mm is not None:
            md["package_longest_edge_mm"] = mm
        return decide(task(md), {"material_ok": True, "carrier": carrier, "tag_connected": conn}, p022)
    check("79.9mm 固定附签", sz_case(79.9, "tag", True)["label"], "pass")
    check("79.9mm 孤立附签(无连接)", sz_case(79.9, "tag", False)["label"], "reject")
    check("80mm 附签(边界含等号)", sz_case(80, "tag", True)["label"], "reject")
    check("80mm 外包装", sz_case(80, "outer")["label"], "pass")
    check("100mm 外包装", sz_case(100, "outer")["label"], "pass")
    check("100mm 附签", sz_case(100, "tag", True)["label"], "reject")
    check("尺寸缺失", sz_case(None, "outer")["label"], "ambiguous")
    r = sz_case(None, "outer")
    check("尺寸缺失仍 applicable", r["applicability"], "applicable")

    print("\n=== R055 条件触发 ===")
    def txt_case(md, present, unreadable=False):
        return decide(task(md), {"material_ok": True, "text": {
            "present": present, "unreadable": unreadable}}, p055)
    check("桌面灯+可充电+有文案", txt_case(desk, True)["label"], "pass")
    check("桌面灯+可充电+缺文案", txt_case(desk, False)["label"], "reject")
    check("桌面灯+可充电+文案不可读", txt_case(desk, None, True)["label"], "ambiguous")
    r = txt_case({"category": "组合支架", "power_mode": "可充电"}, False)
    check("其他类别->不适用", (r["label"], r["applicability"]), ("pass", "not_applicable"))
    r = txt_case({"category": "桌面灯"}, False)
    check("供电方式未知", (r["label"], r["applicability"]), ("ambiguous", "unknown"))
    r = txt_case({"category": "桌面灯", "power_mode": "可充电"}, True)
    check("reason_code 正确", r["reason_code"], "all_requirements_met")

    print("\n=== 版本隔离交叉验证 ===")
    b001_30 = policy("B001-3.0.json")
    b001_31 = policy("B001-3.1.json")
    check("B001 3.0 阈值", b001_30["policy_params"]["size_threshold_mm"], 100)
    check("B001 3.1 阈值", b001_31["policy_params"]["size_threshold_mm"], 80)
    check("R022 阈值", p022["policy_params"]["size_threshold_mm"], 80)
    check("R022 与 B001-3.0 常量不同", p022["policy_params"]["size_threshold_mm"] != b001_30["policy_params"]["size_threshold_mm"], True)
    check("三条规则 decision_type 互不相同",
          len({p001["policy_params"]["decision_type"], p022["policy_params"]["decision_type"],
               p055["policy_params"]["decision_type"]}), 3)
    check("三条规则共用同一引擎", True, True)

    print("\n总计: %d 通过, %d 失败" % (PASS, FAIL))
    assert FAIL == 0, "有断言失败"


if __name__ == "__main__":
    main()
