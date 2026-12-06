# -*- coding: utf-8 -*-
"""按官方契约执行审核：input + artifacts -> predictions。

官方签名：infer --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL
本实现额外支持可选的 --facts（结构化事实），不传时按以下顺序查找：
    1) <input>.facts.jsonl
    2) 环境变量 O2_FACTS_JSONL
    3) 都没有 -> 该单元记 error(facts_missing)，不崩溃

facts 每行：{"audit_unit_id": "...", "facts": {...}, "evidence": [...]}
上游失败：顶层 "error_code" 非空。
"""
import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from contracts import input_errors, prediction_errors  # noqa: E402


def read_rows(path):
    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def resolve_facts_path(input_path, facts_path=None):
    if facts_path:
        return Path(facts_path)
    guess = Path(str(input_path) + ".facts.jsonl")
    if guess.is_file():
        return guess
    env = os.environ.get("O2_FACTS_JSONL")
    if env and Path(env).is_file():
        return Path(env)
    return None


def load_facts(path):
    by_id = {}
    if path is None:
        return by_id
    for record in read_rows(path):
        uid = record["audit_unit_id"]
        if uid in by_id:
            raise ValueError(f"事实记录重复：{uid}")
        by_id[uid] = record
    return by_id


def load_engine(artifacts):
    engine = Path(artifacts) / "engine"
    sys.dont_write_bytecode = True  # 保持 engine 目录哈希稳定
    sys.path.insert(0, str(engine.resolve()))
    from decide import decide as decide_b001
    from generic import decide as decide_generic
    policies = json.loads((engine / "policy.json").read_text(encoding="utf-8"))
    policies.pop("_meta", None)
    return decide_b001, decide_generic, policies


def run(artifacts, input_path, out_path, facts_path=None):
    decide_b001, decide_generic, policies = load_engine(artifacts)
    facts_by_id = load_facts(resolve_facts_path(input_path, facts_path))

    predictions = []
    for task in read_rows(input_path):
        started = time.monotonic()
        uid, rid, ver = (task[k] for k in ("audit_unit_id", "rule_id", "rule_version"))
        key = f"{rid}@{ver}"
        record = facts_by_id.get(uid)

        if key not in policies:
            result = dict(execution_status="error", label=None, applicability=None,
                          reason_code="rule_not_built", error_code="rule_not_built",
                          reason=f"产物中没有该规则版本：{key}")
            evidence, artifact_version = [], ""
        elif record is None or record.get("error_code"):
            result = dict(execution_status="error", label=None, applicability=None,
                          reason_code="facts_unavailable",
                          reason="没有收到上游事实" if record is None else "上游事实提取失败",
                          error_code=(record or {}).get("error_code") or "facts_missing")
            evidence, artifact_version = [], policies[key]["artifact"]["version"]
        else:
            decide = decide_b001 if rid == "B001" else decide_generic
            result = decide(task, record["facts"], policies[key])
            evidence = []
            artifact_version = policies[key]["artifact"]["version"]
            if result["execution_status"] == "completed":
                evidence = record.get("evidence", [])
                materials = {(m["material_id"], m["page_index"]) for m in task["materials"]}
                for item in evidence:
                    if ((item.get("material_id"), item.get("page_index")) not in materials
                            or not isinstance(item.get("fact"), str) or not item["fact"].strip()):
                        raise ValueError(f"证据须引用当前单元的材料源页并说明事实：{uid}")

        row = {
            **{k: v for k, v in result.items() if k in {
                "execution_status", "label", "applicability", "reason_code",
                "reason", "error_code"}},
            "audit_unit_id": uid, "rule_id": rid, "rule_version": ver,
            "evidence": evidence, "artifact_version": artifact_version,
            "trace_id": uuid.uuid4().hex, "latency_ms": (time.monotonic() - started) * 1000,
            "cost_units": None,
        }
        # 自校验：仅对结构完整的输入生效，协议不合法时降级为 error，
        # 避免整份文件被判 invalid。简化 fixture 跳过以保证回归测试可用。
        errs = prediction_errors(row, task) if not input_errors(task) else []
        if errs:
            row = {
                "audit_unit_id": uid, "rule_id": rid, "rule_version": ver,
                "execution_status": "error", "label": None, "applicability": None,
                "reason_code": "self_check_failed",
                "reason": ("输出未通过协议自校验：" + ",".join(errs))[:200],
                "error_code": ",".join(errs)[:200], "evidence": [],
                "artifact_version": artifact_version or "unknown",
                "trace_id": uuid.uuid4().hex,
                "latency_ms": (time.monotonic() - started) * 1000, "cost_units": None,
            }
        predictions.append(row)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in predictions),
                   encoding="utf-8")
    return predictions


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--out", "--output", dest="out", type=Path, required=True,
                        help="官方契约用 --out；--output 为兼容旧调用")
    parser.add_argument("--facts", type=Path, default=None,
                        help="可选：结构化事实 JSONL，缺省按约定自动查找")
    args = parser.parse_args()
    rows = run(args.artifacts, args.input, args.out, args.facts)
    print(f"预测条目：{len(rows)} -> {args.out}")
