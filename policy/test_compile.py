"""模型编译闸门的回归测试：不联网，用脚本化的模型响应驱动。

覆盖：
- 提示词必须带规则原文与「禁止自补」
- 手写的四类参数都能过结构闸；编造阈值/未知算子/未声明字段必须被拦
- 同一提示词命中缓存，不重复调模型
- 行为闸：候选与手写版在同一批事实上结论不同 -> 拒绝 apply
- 识图契约变化 -> 拒绝 apply（除非显式放行）
- build 默认 off 产物摘要不变；apply 且参数等价时摘要同样不变
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build
import compile_policy as cp

PACKAGE = HERE.parent / "O2_AI商品审核官_资料包" / "04_最小对接样例"
ARTIFACTS = HERE.parent / "artifacts"
DOCS = ("R001-3.0.json", "R005-3.0.json", "R022-3.0.json", "R055-3.0.json")


def load(name):
    d = json.loads((HERE / name).read_text(encoding="utf-8"))
    return d, d["policy_params"]


def wrap(params):
    return {"decision_type": params["decision_type"], "policy_params": params}


def fake_model(params, calls):
    text = json.dumps({**wrap(params), "rationale": "照原文编译", "unsupported": []},
                      ensure_ascii=False)

    def call(prompt, model, timeout=300):
        calls.append(model)
        return "```json\n" + text + "\n```"

    return call


def test_prompt():
    d, _ = load("R022-3.0.json")
    prompt = cp.build_prompt(d)
    assert "禁止自补" in prompt and d["source_quotes"][0][:20] in prompt
    assert "lt_allows_tag" in prompt
    print("  提示词带规则原文与禁止自补")


def test_validate_references():
    for name in DOCS:
        d, params = load(name)
        errors, _ = cp.validate(wrap(params), params, cp._rule_corpus(d))
        assert not errors, (name, errors)
    print("  手写四类参数均过结构闸")


def test_validate_rejects():
    d, params = load("R022-3.0.json")
    bad = dict(params, size_threshold_mm=90)
    errors, _ = cp.validate(wrap(bad), params, cp._rule_corpus(d))
    assert any("阈值闸" in e for e in errors), errors

    d5, p5 = load("R005-3.0.json")
    bad = json.loads(json.dumps(p5))
    bad["checks"][0]["test"] = {"我猜": ["$facts.main_field_obscured"]}
    assert any("未知算子" in e for e in cp.validate(wrap(bad), p5, cp._rule_corpus(d5))[0])

    bad = json.loads(json.dumps(p5))
    bad["checks"][0]["test"] = {"eq": ["$facts.not_declared", True]}
    assert any("未声明的事实字段" in e for e in cp.validate(wrap(bad), p5, cp._rule_corpus(d5))[0])

    bad = json.loads(json.dumps(p5))
    bad["decision_type"] = "size_carrier"
    errors, warns = cp.validate(wrap(bad), p5, cp._rule_corpus(d5))
    assert warns and any("缺少必需键" in e for e in errors), (errors, warns)
    print("  编造阈值 / 未知算子 / 未声明字段 / 判定器错配均被拦")


def test_cache_and_gate():
    d, params = load("R022-3.0.json")
    calls = []
    old = os.environ.get(cp.CACHE_ENV)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ[cp.CACHE_ENV] = tmp
        try:
            item = cp.compile_rule(d, params, "fake-model", call=fake_model(params, calls))
            assert item["source"] == "model" and not item["static_errors"], item
            assert item["diff"] == [] and item["contract"]["observe_contract_changed"] is False
            assert cp.gate_decisions(item)[0] is True
            again = cp.compile_rule(d, params, "fake-model", call=fake_model(params, calls))
            assert again["source"] == "cache" and len(calls) == 1, (again["source"], calls)
        finally:
            if old is None:
                os.environ.pop(cp.CACHE_ENV, None)
            else:
                os.environ[cp.CACHE_ENV] = old
    print("  同一提示词命中缓存，参数等价时闸门放行")


def test_behaviour_gate():
    d, params = load("R022-3.0.json")
    candidate = dict(params, size_threshold_mm=70)
    fixture = [{
        "audit_unit_id": "u1", "rule_id": "R022", "rule_version": "3.0",
        "task": {"audit_unit_id": "u1", "rule_id": "R022", "rule_version": "3.0",
                 "metadata": {"package_longest_edge_mm": 75},
                 "materials": []},
        "facts": {"carrier": "tag", "material_number_present": True, "tag_connected": True},
    }]
    decide = build._load_engine_decide()
    diffs = cp.replay(params, candidate, fixture, decide)
    assert diffs and diffs[0]["why"] == "结论不同", diffs
    item = {"rule_id": "R022", "rule_version": "3.0", "static_errors": [],
            "contract": {"observe_contract_changed": False}, "candidate": candidate,
            "reference_params": params,
            "behaviour": {"status": "unverified_behaviour"}}
    ok, reason = cp.gate_decisions(item, fixture, decide)
    assert ok is False and "行为闸" in reason, reason
    print("  同一批事实上结论不同 -> 行为闸拦下")


def test_contract_gate():
    d, params = load("R005-3.0.json")
    candidate = json.loads(json.dumps(params))
    candidate["facts"]["extra_field"] = "新字段"
    item = {"static_errors": [], "candidate": candidate,
            "contract": cp.contract_impact(params, candidate)}
    assert item["contract"]["observe_contract_changed"] is True
    assert cp.gate_decisions(item)[0] is False
    assert cp.gate_decisions(item, allow_contract_change=True)[0] is True
    print("  识图契约变化默认拦下，显式放行才过")


def test_build_modes():
    digest = build.path_digest(ARTIFACTS / "engine")[0]
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "off"
        build.build(out, rules_path=PACKAGE / "rules.jsonl", config_path=PACKAGE / "config.json")
        assert build.path_digest(out / "engine")[0] == digest
        assert not (out / "compile_report.json").exists()

        # apply：脚本化模型吐回手写参数，等价替换 -> 产物摘要不变
        d, params = load("R022-3.0.json")
        original = cp._default_call
        calls = []
        cp._default_call = fake_model(params, calls)
        old = os.environ.get(cp.CACHE_ENV)
        os.environ[cp.CACHE_ENV] = str(Path(tmp) / "cache")
        try:
            out = Path(tmp) / "apply"
            build.build(out, rules_path=PACKAGE / "rules.jsonl",
                        config_path=PACKAGE / "config.json",
                        compile_mode="apply", compile_rules="R022")
            report = json.loads((out / "compile_report.json").read_text(encoding="utf-8"))
            assert report["summary"]["applied"] == 1, report["summary"]
            assert build.path_digest(out / "engine")[0] == digest
        finally:
            cp._default_call = original
            if old is None:
                os.environ.pop(cp.CACHE_ENV, None)
            else:
                os.environ[cp.CACHE_ENV] = old
    print("  off 产物摘要不变；apply 等价替换摘要同样不变")


if __name__ == "__main__":
    print("模型编译闸门：")
    test_prompt()
    test_validate_references()
    test_validate_rejects()
    test_cache_and_gate()
    test_behaviour_gate()
    test_contract_gate()
    test_build_modes()
    print("全部通过。")
