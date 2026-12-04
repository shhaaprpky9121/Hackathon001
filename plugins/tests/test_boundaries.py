#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
插件边界测试（L-FUNC-01 ~ 12）。

每个用例只断言一件事：在特定畸形输入下，指标仍然算对。
其中 L-FUNC-01 与 L-FUNC-02 用的是官方细则给出的**精确期望值**，不是我们自己估的。

    python3 plugins/tests/test_boundaries.py         # 全跑
    python3 plugins/tests/test_boundaries.py -k 02   # 只跑名字含 02 的
"""
import copy
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(HERE)
ROOT = os.path.dirname(PLUGINS)
sys.path.insert(0, os.path.join(PLUGINS, "o2.quality"))
sys.path.insert(0, os.path.join(PLUGINS, "o2.evidence"))

import metric_core  # noqa: E402
import evidence_plugin  # noqa: E402

DATA = os.path.join(ROOT, "O2_AI商品审核官_资料包", "03_公开开发集")
TOL = 1e-12

_passed, _failed = [], []


def check(name, cond, detail=""):
    (_passed if cond else _failed).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"   ← {detail}"))


def near(a, b):
    if a is None or b is None:
        return a is b
    return abs(a - b) <= TOL


def task(uid, label_truth=None, rule="R001", ver="3.0"):
    return {
        "audit_unit_id": uid, "sample_id": "s-" + uid,
        "rule_id": rule, "rule_version": ver, "review_date": "2026-12-01",
        "metadata": {}, "materials": [],
    }


def ref(uid, label, app="applicable", rule="R001", ver="3.0"):
    return {"audit_unit_id": uid, "rule_id": rule, "rule_version": ver,
            "label": label, "applicability": app}


def pred(uid, label, app="applicable", rule="R001", ver="3.0", **over):
    p = {
        "audit_unit_id": uid, "rule_id": rule, "rule_version": ver,
        "execution_status": "completed", "label": label, "applicability": app,
        "reason_code": "all_requirements_met" if label != "ambiguous" else "insufficient_evidence",
        "reason": "测试构造", "evidence": [],
        "artifact_version": "art-v1", "trace_id": "t-" + uid,
        "latency_ms": 100, "cost_units": None,
    }
    if app == "not_applicable":
        p["label"] = "pass"
        p["reason_code"] = "rule_not_applicable"
    if app == "unknown":
        p["label"] = "ambiguous"
    p.update(over)
    return p


# ---------------- L-FUNC-01 常规指标 ----------------
def case_01():
    print("\n[L-FUNC-01] 常规指标：accuracy=0.6 / machine_review_rate=0.6 / machine_accuracy=5/6")
    tasks, refs, preds = [], [], []
    for i in range(6):  # 6 条真值 pass，其中 5 对 1 错
        uid = f"u{i}"
        tasks.append(task(uid)); refs.append(ref(uid, "pass"))
        preds.append(pred(uid, "pass" if i < 5 else "reject"))
    for i in range(6, 9):  # 3 条真值 reject，全判 ambiguous（不机审、不对）
        uid = f"u{i}"
        tasks.append(task(uid)); refs.append(ref(uid, "reject"))
        preds.append(pred(uid, "ambiguous"))
    uid = "u9"  # 1 条真值 ambiguous，判对
    tasks.append(task(uid)); refs.append(ref(uid, "ambiguous"))
    preds.append(pred(uid, "ambiguous"))

    m = metric_core.metric(refs, preds, tasks)
    check("all=10", m["all"] == 10, m["all"])
    check("accuracy=0.6", near(m["accuracy"], 0.6), m["accuracy"])
    check("machine_review_rate=0.6", near(m["machine_review_rate"], 0.6), m["machine_review_rate"])
    check("machine_accuracy=5/6", near(m["machine_accuracy"], 5 / 6), m["machine_accuracy"])
    check("invalid=0", m["invalid"] == 0, m["invalid"])


# ---------------- L-FUNC-02 全不确定输出（官方精确向量） ----------------
def case_02():
    print("\n[L-FUNC-02] 全 ambiguous：all=64 / correct=12 / accuracy=0.1875 / quality=0.13125")
    inp = os.path.join(DATA, "inputs", "audit_inputs.jsonl")
    refp = os.path.join(DATA, "references", "audit_gold.jsonl")
    rp = os.path.join(DATA, "reference_predictions.jsonl")
    if not all(os.path.exists(p) for p in (inp, refp, rp)):
        print("  - 跳过（找不到公开开发集）")
        return

    tasks = [json.loads(l) for l in open(inp, encoding="utf-8") if l.strip()]
    refs = [json.loads(l) for l in open(refp, encoding="utf-8") if l.strip()]
    preds = [json.loads(l) for l in open(rp, encoding="utf-8") if l.strip()]

    for p in preds:
        p["label"] = "ambiguous"
        p["applicability"] = "applicable"
        p["reason_code"] = "model_review"

    m = metric_core.metric(refs, preds, tasks)
    check("all=64", m["all"] == 64, m["all"])
    check("correct=12", m["correct"] == 12, m["correct"])
    check("invalid=0", m["invalid"] == 0, m["invalid"])
    check("accuracy=0.1875", near(m["accuracy"], 0.1875), m["accuracy"])
    check("machine_review_rate=0", near(m["machine_review_rate"], 0.0), m["machine_review_rate"])
    check("machine_accuracy=null", m["machine_accuracy"] is None, m["machine_accuracy"])
    check("correct_decisive_coverage=0", near(m["correct_decisive_coverage"], 0.0),
          m["correct_decisive_coverage"])
    check("quality=0.13125", near(m["quality"], 0.13125), m["quality"])


# ---------------- L-FUNC-03 全缺失 ----------------
def case_03():
    print("\n[L-FUNC-03] 全缺失：all 不变，准确率与机审率为 0")
    tasks = [task(f"u{i}") for i in range(4)]
    refs = [ref(f"u{i}", "pass") for i in range(4)]
    m = metric_core.metric(refs, [], tasks)
    check("all=4", m["all"] == 4, m["all"])
    check("missing=4", m["missing"] == 4, m["missing"])
    check("accuracy=0", near(m["accuracy"], 0.0), m["accuracy"])
    check("machine_review_rate=0", near(m["machine_review_rate"], 0.0), m["machine_review_rate"])


# ---------------- L-FUNC-04 重复输出 ----------------
def case_04():
    print("\n[L-FUNC-04] 重复输出：该单元 invalid，不挑最好那条")
    tasks = [task("u1"), task("u2")]
    refs = [ref("u1", "pass"), ref("u2", "reject")]
    preds = [pred("u1", "reject"), pred("u1", "pass"),   # 一错一对，必须整单元作废
             pred("u2", "reject")]
    m = metric_core.metric(refs, preds, tasks)
    check("u1 判 invalid", m["outcomes"]["u1"] == "invalid", m["outcomes"]["u1"])
    check("invalid=1", m["invalid"] == 1, m["invalid"])
    check("correct=1（只算 u2）", m["correct"] == 1, m["correct"])
    check("错误码含 duplicate_output",
          "duplicate_output" in m["issues"].get("u1", []), m["issues"].get("u1"))


# ---------------- L-FUNC-05 执行错误 ----------------
def case_05():
    print("\n[L-FUNC-05] 执行错误：不计正确与机审分子，仍留在 all")
    tasks = [task("u1"), task("u2")]
    refs = [ref("u1", "pass"), ref("u2", "pass")]
    err = pred("u1", None, execution_status="error", error_code="download_failed")
    m = metric_core.metric(refs, [err, pred("u2", "pass")], tasks)
    check("error=1", m["error"] == 1, m["error"])
    check("all 仍为 2", m["all"] == 2, m["all"])
    check("correct=1", m["correct"] == 1, m["correct"])
    check("machine_review_rate=0.5", near(m["machine_review_rate"], 0.5), m["machine_review_rate"])
    check("accuracy=0.5", near(m["accuracy"], 0.5), m["accuracy"])

    # error 写错成 ambiguous 必须判 invalid（不能拿业务结论冒充故障）
    bad = pred("u1", "ambiguous", execution_status="error", error_code="x")
    m2 = metric_core.metric(refs, [bad, pred("u2", "pass")], tasks)
    check("error 带 label → invalid", m2["outcomes"]["u1"] == "invalid", m2["outcomes"]["u1"])


# ---------------- L-FUNC-06 非法标签 ----------------
def case_06():
    print("\n[L-FUNC-06] 非法标签：invalid 计数正确，all 不变")
    tasks = [task("u1"), task("u2")]
    refs = [ref("u1", "pass"), ref("u2", "pass")]
    m = metric_core.metric(refs, [pred("u1", "maybe"), pred("u2", "pass")], tasks)
    check("invalid=1", m["invalid"] == 1, m["invalid"])
    check("all=2", m["all"] == 2, m["all"])
    check("错误码为 invalid_label", m["issues"]["u1"] == ["invalid_label"], m["issues"]["u1"])


# ---------------- L-FUNC-07 错规则版本 ----------------
def case_07():
    print("\n[L-FUNC-07] 错规则版本：该单元 invalid")
    tasks = [task("u1", ver="3.1"), task("u2", ver="3.1")]
    refs = [ref("u1", "pass", ver="3.1"), ref("u2", "pass", ver="3.1")]
    wrong = pred("u1", "pass", ver="3.0", rule="R001")  # 版本写错
    m = metric_core.metric(refs, [wrong, pred("u2", "pass", ver="3.1")], tasks)
    check("u1 判 invalid", m["outcomes"]["u1"] == "invalid", m["outcomes"]["u1"])
    check("错误码为 wrong_unit_rule_or_version",
          m["issues"]["u1"] == ["wrong_unit_rule_or_version"], m["issues"]["u1"])

    # 产物版本不符也要 invalid
    m2 = metric_core.metric(refs, [pred("u1", "pass", ver="3.1"), pred("u2", "pass", ver="3.1")],
                            tasks, artifact_versions={"R001@3.1": "art-v9"})
    check("产物版本不符 → invalid", m2["outcomes"]["u1"] == "invalid", m2["outcomes"]["u1"])


# ---------------- L-FUNC-08 额外单元 ----------------
def case_08():
    print("\n[L-FUNC-08] 额外单元：单列，不扩大评分分母")
    tasks = [task("u1")]
    refs = [ref("u1", "pass")]
    m = metric_core.metric(refs, [pred("u1", "pass"), pred("u999", "pass")], tasks)
    check("all 仍为 1", m["all"] == 1, m["all"])
    check("extraneous=1", m["extraneous"] == 1, m["extraneous"])
    check("accuracy=1.0", near(m["accuracy"], 1.0), m["accuracy"])


# ---------------- L-FUNC-09 空集合 ----------------
def case_09():
    print("\n[L-FUNC-09] 空集合：两核心指标为 null，不填 0 或 1")
    m = metric_core.metric([], [], [])
    check("all=0", m["all"] == 0, m["all"])
    check("accuracy 为 null", m["accuracy"] is None, m["accuracy"])
    check("quality 为 null", m["quality"] is None, m["quality"])
    check("machine_review_rate 为 null", m["machine_review_rate"] is None, m["machine_review_rate"])


# ---------------- L-FUNC-10 / 11 证据引用 ----------------
def _eval_evidence(ev_items, materials, base=None):
    t = task("u1")
    t["materials"] = materials
    out = pred("u1", "pass")
    out["evidence"] = ev_items
    ctx = {"schema_version": "1.3.1"}
    if base:
        ctx["assets_root"] = base
    rep = evidence_plugin.evaluate([t], [out], [], ctx)
    return rep["metrics"]


def case_10_11():
    print("\n[L-FUNC-10/11] 合法引用 vs 无效引用（不存在 / 坐标错要分开报）")
    mats = [
        {"material_id": "m1", "role": "package_photos", "relative_path": "a.png",
         "media_type": "image/png", "page_index": 1},
    ]
    ok = {"material_id": "m1", "page_index": 1, "fact": "型号 EDU-753",
          "bbox": [0.1, 0.2, 0.4, 0.3]}

    m = _eval_evidence([ok], mats)
    check("合法引用 validity=1", near(m["reference_validity_rate"], 1.0), m["reference_validity_rate"])

    missing = dict(ok, material_id="m不存在")
    m = _eval_evidence([missing], mats)
    check("引用不存在 → material_missing_count=1", m["material_missing_count"] == 1,
          m["material_missing_count"])

    badbox = dict(ok, bbox=[0.5, 0.2, 0.3, 0.3])  # 反向框
    m = _eval_evidence([badbox], mats)
    check("坐标错 → bbox_invalid_count=1", m["bbox_invalid_count"] == 1, m["bbox_invalid_count"])
    check("坐标错不并进 material_missing", m["material_missing_count"] == 0,
          m["material_missing_count"])

    badpage = dict(ok, page_index=3)  # 单张图源页只能是 1
    m = _eval_evidence([badpage], mats)
    check("页码越界 → page_out_of_range_count=1", m["page_out_of_range_count"] == 1,
          m["page_out_of_range_count"])

    boolpage = dict(ok, page_index=True)  # 用布尔冒充整数
    m = _eval_evidence([boolpage], mats)
    check("page_index=True 判非法", m["page_out_of_range_count"] == 1,
          m["page_out_of_range_count"])


# ---------------- L-FUNC-12 内容不支持 ----------------
def case_12():
    print("\n[L-FUNC-12] 内容不支持：不能仅因文件存在就报 grounded=true")
    mats = [{"material_id": "m1", "role": "certificate", "relative_path": "cert.pdf",
             "media_type": "application/pdf", "page_index": 1},
            {"material_id": "m2", "role": "package_photos", "relative_path": "a.png",
             "media_type": "image/png", "page_index": 1}]

    import tempfile
    base = tempfile.mkdtemp()
    open(os.path.join(base, "cert.pdf"), "wb").close()   # 文件真实存在（空 PDF 由桩函数接管解析）
    open(os.path.join(base, "a.png"), "wb").close()

    real = evidence_plugin._pdf_text
    try:
        # 文件"存在"但该页只写了别的内容 → 必须判 unsupported，而不是 grounded
        evidence_plugin._pdf_text = lambda p, i: "本页只有无关声明 ABC"
        m = _eval_evidence(
            [{"material_id": "m1", "page_index": 1, "fact": "材料编号 QLAB-753826"}], mats, base)
        check("内容不支持 → unsupported=1", m["content_unsupported_count"] == 1,
              m["content_unsupported_count"])
        check("grounded_rate=0（不是 1）", near(m["grounded_rate"], 0.0), m["grounded_rate"])

        # 文本里确实有 → supported
        evidence_plugin._pdf_text = lambda p, i: "材料编号 QLAB-753826 覆盖型号 EDU-753"
        m = _eval_evidence(
            [{"material_id": "m1", "page_index": 1, "fact": "材料编号 QLAB-753826"}], mats, base)
        check("内容支持 → grounded_rate=1", near(m["grounded_rate"], 1.0), m["grounded_rate"])

        # 抽不出文本 → unverifiable，且绝不虚报 grounded
        evidence_plugin._pdf_text = lambda p, i: None
        m = _eval_evidence(
            [{"material_id": "m1", "page_index": 1, "fact": "材料编号 QLAB-753826"}], mats, base)
        check("无法核验 → grounded_rate=null", m["grounded_rate"] is None, m["grounded_rate"])
        check("无法核验计入 unverifiable", m["unverifiable_count"] >= 1, m["unverifiable_count"])
        check("绝不虚报 grounded", m["grounded_claim_without_verification"] == 0,
              m["grounded_claim_without_verification"])

        # 位图无 OCR → unverifiable（不能假装核验过）
        m = _eval_evidence(
            [{"material_id": "m2", "page_index": 1, "fact": "型号 EDU-753"}], mats, base)
        check("位图内容标 unverifiable", m["unverifiable_count"] >= 1, m["unverifiable_count"])
        check("位图不报 grounded", m["grounded_rate"] is None, m["grounded_rate"])
    finally:
        evidence_plugin._pdf_text = real


ALL = [
    ("01", case_01), ("02", case_02), ("03", case_03), ("04", case_04),
    ("05", case_05), ("06", case_06), ("07", case_07), ("08", case_08),
    ("09", case_09), ("10", case_10_11), ("12", case_12),
]


def main():
    key = None
    if "-k" in sys.argv:
        key = sys.argv[sys.argv.index("-k") + 1]

    print("=" * 72)
    print("插件边界测试 · 协议 1.3.1")
    print("=" * 72)
    for name, fn in ALL:
        if key and key not in name:
            continue
        fn()

    print("\n" + "=" * 72)
    print(f"通过 {len(_passed)} 项，失败 {len(_failed)} 项")
    if _failed:
        print("失败项：")
        for f in _failed:
            print("  • " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
