"""Run the built policies with structured facts supplied by OCR or review."""
import argparse
import json
import sys
import time
import uuid
from pathlib import Path


def read_rows(path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def run(artifacts, input_path, facts_path, output_path):
    engine = artifacts / "engine"
    sys.dont_write_bytecode = True  # Preserve the engine directory hash.
    sys.path.insert(0, str(engine.resolve()))
    from decide import decide as decide_b001
    from generic import decide as decide_generic

    policies = json.loads((engine / "policy.json").read_text(encoding="utf-8"))
    facts_by_id = {}
    for record in read_rows(facts_path):
        uid = record["audit_unit_id"]
        if uid in facts_by_id:
            raise ValueError(f"事实记录重复：{uid}")
        facts_by_id[uid] = record

    predictions = []
    for task in read_rows(input_path):
        started = time.monotonic()
        uid, rid, ver = (task[k] for k in ("audit_unit_id", "rule_id", "rule_version"))
        policy = policies[f"{rid}@{ver}"]
        record = facts_by_id.get(uid)
        evidence = []
        if record is None or record.get("error_code"):
            reason = "没有收到上游事实" if record is None else "上游事实提取失败"
            result = dict(execution_status="error", label=None, applicability=None,
                          reason_code="facts_unavailable", reason=reason,
                          error_code=record["error_code"] if record else "facts_missing")
        else:
            decide = decide_b001 if rid == "B001" else decide_generic
            result = decide(task, record["facts"], policy)
            if result["execution_status"] == "completed":
                evidence = record.get("evidence", [])
                materials = {(m["material_id"], m["page_index"]) for m in task["materials"]}
                for item in evidence:
                    if ((item["material_id"], item["page_index"]) not in materials
                            or not isinstance(item["fact"], str) or not item["fact"].strip()):
                        raise ValueError(f"证据须引用当前单元的材料源页并说明事实：{uid}")
        predictions.append({
            **{k: v for k, v in result.items() if k in {
                "execution_status", "label", "applicability", "reason_code", "reason", "error_code"}},
            "audit_unit_id": uid, "rule_id": rid, "rule_version": ver,
            "evidence": evidence, "artifact_version": policy["artifact"]["version"],
            "trace_id": uuid.uuid4().hex, "latency_ms": (time.monotonic() - started) * 1000,
            "cost_units": None,
        })

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in predictions),
                           encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("artifacts", "input", "facts", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    args = parser.parse_args()
    run(args.artifacts, args.input, args.facts, args.output)
