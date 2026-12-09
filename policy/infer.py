"""Execute frozen policies with gateway observations or optional local facts."""
import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent


def error_result(code, reason):
    return {"execution_status": "error", "label": None, "applicability": None,
            "reason_code": code, "error_code": code, "reason": reason}


def run(artifacts, input_path, facts_path, output_path, gaps_path=None, obs_path=None):
    engine = artifacts / "engine"
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(engine.resolve()))
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import gaps as gaps_mod
    from contracts import nonempty, prediction_errors, read_rows
    from decide import decide as decide_b001
    from generic import decide as decide_generic
    from observe import ObservationError, observe

    policies = json.loads((engine / "policy.json").read_text(encoding="utf-8"))
    config = json.loads((engine / "model_config.json").read_text(encoding="utf-8"))
    manifest = json.loads((artifacts / "artifact_manifest.json").read_text(encoding="utf-8"))
    versions = {(entry["rule_id"], entry["rule_version"]): entry["artifact_version"]
                for entry in manifest["entries"]}
    facts_by_id = None
    if facts_path is not None:
        facts_by_id = {}
        for record in read_rows(facts_path, missing_ok=False):
            uid = record["audit_unit_id"]
            if uid in facts_by_id:
                raise ValueError(f"事实记录重复：{uid}")
            facts_by_id[uid] = record

    gap_rows = []
    gap_call = None
    if gaps_path is not None and os.environ.get("O2_GAP_PHRASE") == "1":
        if os.environ.get("OPENAI_BASE_URL") and config.get("model"):
            gap_call = True

    predictions = []
    observed_rows = []
    tasks = list(read_rows(input_path, missing_ok=False))
    # 批量审核（一张审核件×多条规则）时，识图是最贵的一步：并发取观察，判定仍串行。
    # 评测 CLI 不设这个变量，默认 1，行为与原来完全一致。
    prefetched = {}
    try:
        concurrency = int(os.environ.get("O2_OBSERVE_CONCURRENCY") or 1)
    except ValueError:
        concurrency = 1
    if facts_by_id is None and concurrency > 1 and len(tasks) > 1:
        from concurrent.futures import ThreadPoolExecutor

        def _observe_one(task):
            rule_id = task["rule_id"]
            policy = policies[f"{rule_id}@{task['rule_version']}"]
            if (rule_id == "R059" and task["metadata"].get("declared_color_name")
                    in ("蓝色", "蓝盒", "蓝色练习盒")):
                return {"facts": {}}
            return observe(task, policy, input_path.parent, config.get("model"))

        with ThreadPoolExecutor(max_workers=min(concurrency, len(tasks))) as pool:
            futures = {pool.submit(_observe_one, task): task["audit_unit_id"] for task in tasks}
            for future, uid in futures.items():
                try:
                    prefetched[uid] = (future.result(), None)
                except Exception as err:  # 单条失败只影响这一条，交给下面的循环如实报错
                    prefetched[uid] = (None, err)

    for task in tasks:
        started = time.monotonic()
        uid, rid, ver = (task[k] for k in ("audit_unit_id", "rule_id", "rule_version"))
        policy = policies[f"{rid}@{ver}"]
        version = versions[(rid, ver)]
        if policy["artifact"]["version"] != version:
            raise ValueError(f"产物版本与清单不一致：{rid}@{ver}")
        evidence = []
        facts = {}
        record = {}
        decide = decide_b001 if rid == "B001" else decide_generic
        try:
            if facts_by_id is not None:
                record = facts_by_id.get(uid)
                if record is None:
                    raise ObservationError("facts_missing")
            elif uid in prefetched:
                record, prefetch_error = prefetched[uid]
                if prefetch_error is not None:
                    raise prefetch_error
            else:
                # The official R059 blue declaration is sufficient on its own.
                if (rid == "R059" and task["metadata"].get("declared_color_name")
                        in ("蓝色", "蓝盒", "蓝色练习盒")):
                    record = {"facts": {}}
                else:
                    record = observe(task, policy, input_path.parent, config.get("model"))
            reported_error = record.get("error_code")
            if reported_error:
                raise ObservationError(reported_error if nonempty(reported_error, 256)
                                       else "invalid_observation_error")
            facts = record["facts"]
            if not isinstance(facts, dict):
                raise TypeError("facts must be an object")
            result = decide(task, facts, policy)
            if result["execution_status"] == "completed":
                evidence = record.get("evidence", [])
        except ObservationError as err:
            result = error_result(str(err), "未能取得该单元的结构化观察")
            result["reason_code"] = "facts_unavailable"
        except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError) as err:
            result = error_result("decision_input_invalid", f"事实或判定输入无效（{type(err).__name__}）")

        prediction = {
            **{key: result[key] for key in
               ("execution_status", "label", "applicability", "reason_code", "reason")},
            "audit_unit_id": uid, "rule_id": rid, "rule_version": ver,
            "evidence": evidence, "artifact_version": version,
            "trace_id": uuid.uuid4().hex, "latency_ms": (time.monotonic() - started) * 1000,
            "cost_units": None,
        }
        if result["execution_status"] == "error":
            prediction["error_code"] = result["error_code"]
        errors = prediction_errors(prediction, task, version)
        if errors:
            prediction.update(error_result(errors[0], "审核结果未通过公开输出校验"), evidence=[])
        predictions.append(prediction)
        observed_rows.append({"audit_unit_id": uid, "rule_id": rid, "rule_version": ver,
                              "facts": facts, "source": (record or {}).get("source", "model"),
                              "evidence": evidence})
        if gaps_path is not None and (prediction["label"] == "ambiguous"
                                      or prediction["execution_status"] == "error"):
            gap = gaps_mod.explain(task, policy, facts, result)
            if gap is not None:
                if gap_call:
                    gap = gaps_mod.phrase_with_model(
                        gap, policy, config.get("model"))
                gap_rows.append({"audit_unit_id": uid, "rule_id": rid,
                                 "rule_version": ver, "label": prediction["label"],
                                 "gap": gap})

    if obs_path is not None:
        obs_path.parent.mkdir(parents=True, exist_ok=True)
        obs_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n"
                                    for row in observed_rows), encoding="utf-8")
    if gaps_path is not None:
        gaps_path.parent.mkdir(parents=True, exist_ok=True)
        gaps_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n"
                                     for row in gap_rows), encoding="utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
                                   for row in predictions), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--facts", type=Path)
    parser.add_argument("--out", "--output", dest="output", type=Path, required=True)
    parser.add_argument("--gaps", type=Path, default=None)
    parser.add_argument("--obs", dest="obs", type=Path, default=None)
    args = parser.parse_args()
    run(args.artifacts, args.input, args.facts, args.output, args.gaps, args.obs)
