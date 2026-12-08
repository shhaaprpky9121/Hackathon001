"""缺证追问的回归：不联网。

断言：ambiguous 才追问、追问不改结论、规则缺口与证据缺口分开、
模型改写失败要退回原文、infer 侧车不影响 13 字段预测。
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build
import gaps

PACKAGE = HERE.parent / "O2_AI商品审核官_资料包"
INPUTS = PACKAGE / "03_公开开发集" / "inputs" / "audit_inputs.jsonl"
REFERENCE = PACKAGE / "03_公开开发集" / "reference_predictions.jsonl"
ARTIFACTS = HERE.parent / "artifacts"

DECIDE = build._load_engine_decide()


def policy(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def task(rid, ver="3.0", metadata=None):
    return {"audit_unit_id": "u", "rule_id": rid, "rule_version": ver,
            "metadata": metadata or {}, "materials": []}


def test_r022():
    p = policy("R022-3.0.json")
    t = task("R022")
    r = DECIDE(t, {"carrier": None, "material_number_present": True}, p)
    assert r["label"] == "ambiguous"
    g = gaps.explain(t, p, {}, r)
    assert g["kind"] == "evidence_gap" and g["can_resolve"] is True
    assert g["missing"][0]["label"] == "包装最长边", g
    assert "补" in g["question"]
    print("  R022 缺尺寸 -> 补申报毫米数")


def test_applicability():
    p = policy("R001-3.0.json")
    t = task("R001", metadata={"has_outer_package": None})
    r = DECIDE(t, {"presence": {"main_view_submitted": True, "edges_obscured": True,
                                "four_edges_visible": None}}, p)
    g = gaps.explain(t, p, {}, r)
    assert g["missing"][0]["label"] == "外包装商品身份", g
    assert "申报" in g["missing"][0]["supply"]
    print("  R001 适用性未知 -> 指向申报字段，不是泛泛一句")


def test_obscured():
    p = policy("R005-3.0.json")
    t = task("R005")
    r = DECIDE(t, {"main_field_obscured": True, "unobscured_same_field": None}, p)
    g = gaps.explain(t, p, {}, r)
    assert g["missing"][0]["label"] == "同一字段的无遮挡视图", g
    print("  R005 遮挡 -> 指向同字段补图")


def test_rule_gap():
    p = policy("R060-3.0.json")
    t = task("R060")
    r = DECIDE(t, {}, p)
    assert r["label"] == "ambiguous"
    g = gaps.explain(t, p, {}, r)
    assert g["kind"] == "rule_gap" and g["can_resolve"] is False, g
    assert "不自行补阈值" in g["question"]
    print("  R060 语义缺口 -> 标规则缺口，不假装补材料能解")


def test_non_ambiguous():
    p = policy("R055-3.0.json")
    t = task("R055", metadata={"category": "桌面灯", "power_mode": "可充电"})
    r = DECIDE(t, {"text": {"present": True, "unreadable": False}}, p)
    assert gaps.explain(t, p, {}, r) is None

    r = {"execution_status": "error", "label": None, "reason_code": "facts_unavailable",
         "error_code": "facts_unavailable", "reason": "未能取得该单元的结构化观察"}
    g = gaps.explain(t, p, {}, r)
    assert g["kind"] == "cannot_observe" and g["missing"][0]["label"] == "材料读取"
    print("  结论明确不追问；执行错误给重传指引")


def test_model_phrase():
    p = policy("R022-3.0.json")
    t = task("R022")
    r = DECIDE(t, {"carrier": None, "material_number_present": True}, p)
    g = gaps.explain(t, p, {}, r)
    canned = json.dumps({"question": "补一个包装最长边的实测毫米数就行，其他不用改。",
                         "supply": {"尺寸缺失（不从照片估计）": "在申报里填毫米数"}},
                        ensure_ascii=False)
    g2 = gaps.phrase_with_model(g, p, "fake", call=lambda prompt, model, timeout=120: canned)
    assert g2["phrasing_source"] == "model"
    assert g2["question"].startswith("补一个包装最长边")
    assert len(g2["missing"]) == len(g["missing"])
    g3 = gaps.phrase_with_model(g, p, "fake",
                                call=lambda prompt, model, timeout=120: "不是 JSON")
    assert g3["question"] == g["question"] and g3["phrasing_source"] == "engine"
    print("  模型只改措辞；输出坏了退回引擎原文")


def test_infer_sidecar():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        pred = work / "pred.jsonl"
        gaps_out = work / "gaps.jsonl"
        cmd = [sys.executable, "-B", str(HERE / "app.py"), "infer",
               "--input", str(INPUTS), "--artifacts", str(ARTIFACTS),
               "--out", str(pred), "--gaps", str(gaps_out)]
        subprocess.run(cmd, check=True, capture_output=True)
        rows = [json.loads(x) for x in pred.read_text().splitlines()]
        side = [json.loads(x) for x in gaps_out.read_text().splitlines()]
        assert len(rows) == 64 and len(side) > 0
        amb = [r for r in rows if r["label"] == "ambiguous"]
        assert len(side) == len(amb), (len(side), len(amb))
        required = {"execution_status", "label", "applicability", "reason_code",
                    "reason", "audit_unit_id", "rule_id", "rule_version", "evidence",
                    "artifact_version", "trace_id", "latency_ms", "cost_units"}
        assert set(rows[0]) - {"error_code"} == required
        for row in side:
            assert row["gap"]["kind"] in ("evidence_gap", "rule_gap")
    print(f"  侧车只写 ambiguous；预测仍是 13 字段")


if __name__ == "__main__":
    print("缺证追问：")
    test_r022()
    test_applicability()
    test_obscured()
    test_rule_gap()
    test_non_ambiguous()
    test_model_phrase()
    test_infer_sidecar()
    print("全部通过。")
