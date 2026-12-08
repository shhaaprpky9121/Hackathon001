"""Execute frozen policies with gateway observations or optional local facts."""
import argparse
import inspect
import json
import sys
import time
import uuid
from pathlib import Path


def error_result(code, reason):
    return {"execution_status": "error", "label": None, "applicability": None,
            "reason_code": code, "error_code": code, "reason": reason}


def run(artifacts, input_path, facts_path, output_path, diagnostics_path=None):
    engine = artifacts / "engine"
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(engine.resolve()))
    from contracts import nonempty, prediction_errors, read_rows
    from decide import decide as decide_b001
    from generic import decide as decide_generic
    from observe import ObservationError, observe

    observe_has_diagnostics = "diagnostics" in inspect.signature(observe).parameters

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

    predictions, diagnostics_rows = [], []
    for task in read_rows(input_path, missing_ok=False):
        started = time.monotonic()
        uid, rid, ver = (task[k] for k in ("audit_unit_id", "rule_id", "rule_version"))
        policy = policies[f"{rid}@{ver}"]
        version = versions[(rid, ver)]
        if policy["artifact"]["version"] != version:
            raise ValueError(f"产物版本与清单不一致：{rid}@{ver}")
        evidence = []
        diagnostics = {"observe_mode": "none"}
        decide = decide_b001 if rid == "B001" else decide_generic
        try:
            if facts_by_id is not None:
                diagnostics["observe_mode"] = "manual"
                record = facts_by_id.get(uid)
                if record is None:
                    raise ObservationError("facts_missing")
            else:
                # The official R059 blue declaration is sufficient on its own.
                if (rid == "R059" and task["metadata"].get("declared_color_name")
                        in ("蓝色", "蓝盒", "蓝色练习盒")):
                    record = {"facts": {}}
                else:
                    observation_args = (task, policy, input_path.parent, config.get("model"))
                    if observe_has_diagnostics:
                        record = observe(*observation_args, diagnostics=diagnostics,
                                         legacy_cache_dir=Path(__file__).resolve().parent / ".observe_cache")
                    else:
                        diagnostics["observe_mode"] = "unknown"
                        record = observe(*observation_args)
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
            if str(err) == "observation_gateway_not_configured":
                diagnostics["observe_mode"] = "unavailable"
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
            "cost_units": diagnostics.pop("cost_units", None),
        }
        if result["execution_status"] == "error":
            prediction["error_code"] = result["error_code"]
        errors = prediction_errors(prediction, task, version)
        if errors:
            prediction.update(error_result(errors[0], "审核结果未通过公开输出校验"), evidence=[])
        predictions.append(prediction)
        if diagnostics_path is not None:
            diagnostics_rows.append({"audit_unit_id": uid, **diagnostics})

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
                                   for row in predictions), encoding="utf-8")
    if diagnostics_path is not None:
        diagnostics_path.write_text("".join(json.dumps(row) + "\n" for row in diagnostics_rows),
                                    encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--facts", type=Path)
    parser.add_argument("--out", "--output", dest="output", type=Path, required=True)
    parser.add_argument("--diagnostics", type=Path, help="Internal observation metadata for the web service")
    args = parser.parse_args()
    run(args.artifacts, args.input, args.facts, args.output, args.diagnostics)
