# -*- coding: utf-8 -*-
"""O2 商品审核官 —— 官方五命令统一入口。

    python3 app.py build    --rules RULES_JSONL --config CONFIG_JSON --out BUILD_DIR
    python3 app.py infer    --input INPUT_JSONL --artifacts BUILD_DIR --out PREDICTIONS_JSONL [--facts FACTS_JSONL]
    python3 app.py annotate --input INPUT_JSONL --targets TARGETS_JSONL --artifacts BUILD_DIR --out ANNOTATIONS_JSONL
    python3 app.py iterate  --base BUILD_DIR --feedback FEEDBACK_JSON --input REPAIR_JSONL --out CANDIDATE_DIR
    python3 app.py evaluate --plugin PLUGIN_ID --inputs INPUT_JSONL --outputs PREDICTIONS_JSONL --references REFERENCES_JSONL --out REPORT_JSON

infer 不带 --facts 时由 engine/observe.py 直接识图（需 OPENAI_BASE_URL / OPENAI_API_KEY / O2_MODEL）。
build / infer / annotate / iterate 不读取参考答案；只有 evaluate 接收 references。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import artifact_hash  # noqa: E402
import build as build_mod  # noqa: E402
import infer as infer_mod  # noqa: E402
import model_api  # noqa: E402
from contracts import annotation_errors, read_rows  # noqa: E402


def write_jsonl(path, rows):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                 encoding="utf-8")


def write_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def load_policy(artifacts):
    return json.loads((Path(artifacts) / "engine" / "policy.json").read_text(encoding="utf-8"))


def load_engine_config(artifacts):
    p = Path(artifacts) / "engine" / "model_config.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def rule_text_of(entry):
    """取规则原文：优先 build 注入的 rule_text，再退 source_quotes[0]。"""
    if not isinstance(entry, dict):
        return ""
    if entry.get("rule_text"):
        return entry["rule_text"]
    quotes = entry.get("source_quotes")
    if isinstance(quotes, list) and quotes:
        return "\n".join(str(q) for q in quotes)
    return (entry.get("sop") or {}).get("rule_text", "")


# ---------------------------------------------------------------- build
def cmd_build(a):
    manifest = build_mod.build(a.out, rules_path=a.rules, config_path=a.config,
                               compile_mode=getattr(a, "compile_mode", "off"),
                               compile_rules=getattr(a, "compile_rules", None),
                               compile_fixture=getattr(a, "compile_facts", None),
                               allow_contract_change=getattr(a, "allow_contract_change", False),
                               only_rule=getattr(a, "only_rule", None))
    print(f"产物目录：{a.out}")
    print(f"规则条目：{len(manifest['entries'])}")
    mode = getattr(a, "compile_mode", "off")
    if mode != "off":
        print(f"编译报告：{a.out / 'compile_report.json'}（mode={mode}）")
    return 0


# ---------------------------------------------------------------- infer
def cmd_infer(a):
    infer_mod.run(a.artifacts, a.input, getattr(a, "facts", None), a.out,
                  getattr(a, "gaps", None), getattr(a, "obs", None))
    n = sum(1 for _ in read_rows(a.out))
    print(f"预测条目：{n} -> {a.out}")
    return 0


# ---------------------------------------------------------------- annotate
ANNOTATE_FORMAT = """只输出四行，不要代码围栏，不要解释：
VALUE_JSON: <目标字段的完整原文，JSON 字符串；不可读写 null>
STATUS: <value | unreadable | invalid_value 之一>
LABEL: <pass | reject | ambiguous 之一，指整条规则对该商品的审核结论>
BBOX: <[x1,y1,x2,y2]，0~1 归一化，框住该目标文字或对应遮挡区域>

规则：value 需包含字段名在内的完整行，NFKC 归一化可接受；不可读必须 null + unreadable；
文字可读但该字段值明确非法用 invalid_value；label 是整条规则的审核结论，不是该字段是否合格。
"""


def parse_annotation(raw, target):
    values = {}
    for line in raw.splitlines():
        m = re.match(r"^\s*(VALUE_JSON|STATUS|LABEL|BBOX)\s*[:：]\s*(.*?)\s*$", line)
        if m:
            k, v = m.groups()
            if k in values:
                raise ValueError(f"重复字段：{k}")
            values[k] = v
    need = {"VALUE_JSON", "STATUS", "LABEL", "BBOX"}
    if set(values) != need:
        raise ValueError(f"缺少字段：{need - set(values)}")
    return {
        **{k: target[k] for k in ("annotation_id", "audit_unit_id", "material_id", "page_index")},
        "value": json.loads(values["VALUE_JSON"]),
        "status": values["STATUS"],
        "label": values["LABEL"],
        "bbox": json.loads(values["BBOX"]),
    }


def cmd_annotate(a):
    policy = load_policy(a.artifacts)
    meta = load_engine_config(a.artifacts)
    model = model_api.model_name(meta.get("model"))
    tasks = {t["audit_unit_id"]: t for t in read_rows(a.input)}
    targets = list(read_rows(a.targets))
    inputdir = Path(a.input).parent

    outputs, failures, traces = [], [], []
    if not model_api.configured():
        for t in targets:
            failures.append({"annotation_id": t["annotation_id"],
                             "error": "gateway_not_configured"})
        write_jsonl(a.out, outputs)
        write_json(str(a.out) + ".errors.json", failures)
        print(f"标注目标 {len(targets)} 个：模型网关未配置，全部记 error，未产出标注。")
        return 0

    for target in targets:
        task = tasks.get(target["audit_unit_id"])
        if task is None:
            failures.append({"annotation_id": target["annotation_id"],
                             "error": "audit_unit_not_in_input"})
            continue
        key = f"{task['rule_id']}@{task['rule_version']}"
        prompt = "\n".join([
            ANNOTATE_FORMAT,
            meta.get("general", ""), meta.get("supplement", ""),
            rule_text_of(policy.get(key, {})),
            json.dumps({"task": task, "annotation_target": target}, ensure_ascii=False),
        ])
        try:
            row = None
            for attempt in range(2):
                raw = model_api.call(prompt, task, inputdir, model)
                traces.append({"annotation_id": target["annotation_id"],
                               "attempt": attempt + 1, "response": raw})
                try:
                    cand = parse_annotation(raw, target)
                    errs = annotation_errors(cand, target, task)
                    if errs:
                        raise ValueError(str(errs))
                    row = cand
                    break
                except (ValueError, KeyError, TypeError) as err:
                    if attempt:
                        raise
                    prompt += ("\n【公开格式校验反馈，无标准答案】" + str(err)
                               + "\n请重新输出指定四行。上次输出：" + raw)
            outputs.append(row)
        except Exception as e:  # noqa: BLE001
            failures.append({"annotation_id": target["annotation_id"],
                             "error": (str(e) or type(e).__name__)[:200]})

    write_jsonl(a.out, outputs)
    write_json(str(a.out) + ".errors.json", failures)
    write_jsonl(str(a.out) + ".trace.jsonl", traces)
    print(f"标注完成：{len(outputs)} 条，失败 {len(failures)} 条 -> {a.out}")
    return 0


# ---------------------------------------------------------------- iterate
def apply_policy_patch(engine_dir, patch):
    """patch: {"rule_id","rule_version","set":{dotted.path: value}}。"""
    meta_path = Path(engine_dir) / "policy.json"
    bundle = json.loads(meta_path.read_text(encoding="utf-8"))
    key = f"{patch['rule_id']}@{patch['rule_version']}"
    if key not in bundle:
        raise ValueError(f"产物中没有该规则版本：{key}")
    for dotted, value in patch.get("set", {}).items():
        node = bundle[key]
        parts = dotted.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value
    meta_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=1), encoding="utf-8")


def refresh_manifest(build_dir):
    build_dir = Path(build_dir)
    eng_sha = artifact_hash.path_digest(build_dir / "engine")
    manifest_path = build_dir / "artifact_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest.get("entries", []):
        if entry.get("path") == "engine":
            entry["sha256"] = eng_sha
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                             encoding="utf-8")
    return eng_sha


def cmd_iterate(a):
    base, dst = Path(a.base), Path(a.out)
    if dst.exists():
        raise SystemExit(f"候选目录必须不存在：{dst}")
    if not base.is_dir():
        raise SystemExit(f"base 不存在：{base}")

    # feedback 严格按 feedback.schema.json：只含 proposal，不含决策
    packet = json.loads(Path(a.feedback).read_text(encoding="utf-8"))
    if packet.get("schema_version") != "1.3.1":
        raise SystemExit("feedback.schema_version 必须为 1.3.1")
    base_sha = artifact_hash.path_digest(base)
    if packet.get("base_artifact_sha256") != base_sha:
        raise SystemExit("反馈包的 base_artifact_sha256 与当前 base 产物不一致，拒绝迭代")

    # 决策由修复输入承载：packet_id -> {decision, policy_patch, reason, rule_citations}
    repairs = {}
    for r in read_rows(a.input):
        if r.get("packet_id"):
            repairs[r["packet_id"]] = r

    shutil.copytree(base, dst)
    decisions, changed = [], False
    for item in packet.get("items", []):
        pid = item["packet_id"]
        rep = repairs.get(pid, {})
        if rep.get("audit_unit_id") and rep["audit_unit_id"] != item["audit_unit_id"]:
            raise SystemExit(f"修复输入与反馈单元的 audit_unit_id 不一致：{pid}")
        decision = rep.get("decision", "defer")
        patch = rep.get("policy_patch")
        if decision == "accept" and not patch:
            decision = "defer"
        if decision == "accept":
            apply_policy_patch(dst / "engine", patch)
            changed = True
            decisions.append({"packet_id": pid, "decision": "accept",
                              "reason": rep.get("reason", "按反馈修订 policy 参数"),
                              "rule_citations": rep.get("rule_citations", []),
                              "patch": patch})
        elif decision == "reject":
            decisions.append({"packet_id": pid, "decision": "reject",
                              "reason": rep.get("reason", "反馈与规则原文或现有口径不一致"),
                              "rule_citations": rep.get("rule_citations", [])})
        else:
            decisions.append({"packet_id": pid, "decision": "defer",
                              "reason": rep.get("reason", "证据不足或需补充材料后再定，保留 base 行为"),
                              "rule_citations": rep.get("rule_citations", [])})

    new_sha = refresh_manifest(dst) if changed else base_sha
    write_json(dst / "iteration_report.json", {
        "schema_version": "1.3.1",
        "action": "changed" if changed else "no_change",
        "base_artifact_sha256": base_sha,
        "candidate_artifact_sha256": new_sha,
        "feedback_id": packet.get("feedback_id"),
        "decisions": decisions,
    })
    print(f"候选产物：{dst}  动作：{'changed' if changed else 'no_change'}  "
          f"反馈 {len(decisions)} 条")
    return 0


# ---------------------------------------------------------------- evaluate
PLUGIN_ALIAS = {"quality": "quality", "o2.quality": "quality",
                "evidence": "evidence", "o2.evidence": "evidence", "all": "all"}


def find_plugins_dir():
    env = os.environ.get("O2_PLUGINS_DIR")
    if env and (Path(env) / "evaluate_cli.py").is_file():
        return Path(env)
    for cand in (HERE.parent / "plugins", HERE / "plugins"):
        if (cand / "evaluate_cli.py").is_file():
            return cand
    return None


def cmd_evaluate(a):
    pid = PLUGIN_ALIAS.get(a.plugin, a.plugin)
    plugins_dir = find_plugins_dir()
    if plugins_dir is None:
        raise SystemExit("未找到插件目录（evaluate_cli.py）。请设置 O2_PLUGINS_DIR 指向 plugins/。")
    cmd = [sys.executable, "-B", str(plugins_dir / "evaluate_cli.py"),
           "--plugin", pid, "--inputs", str(a.inputs), "--outputs", str(a.outputs),
           "--references", str(a.references), "--out", str(a.out)]
    if os.environ.get("PLUGIN_TIMEOUT_SECONDS"):
        cmd += ["--timeout", os.environ["PLUGIN_TIMEOUT_SECONDS"]]
    proc = subprocess.run(cmd, text=True, capture_output=True)
    sys.stdout.write(proc.stdout)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
    return proc.returncode


# ---------------------------------------------------------------- main
COMMANDS = {
    "build": (cmd_build, ["rules", "config", "out"]),
    "infer": (cmd_infer, ["input", "artifacts", "out"]),
    "annotate": (cmd_annotate, ["input", "targets", "artifacts", "out"]),
    "iterate": (cmd_iterate, ["base", "feedback", "input", "out"]),
    "evaluate": (cmd_evaluate, ["plugin", "inputs", "outputs", "references", "out"]),
}


def main(argv=None):
    parser = argparse.ArgumentParser(description="O2 商品审核官五命令入口")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, (_, params) in COMMANDS.items():
        sp = sub.add_parser(name)
        for p in params:
            sp.add_argument("--" + p, type=str if p == "plugin" else Path, required=True)
        if name == "infer":
            sp.add_argument("--facts", type=Path, default=None,
                            help="可选：结构化事实 JSONL；不给则识图")
            sp.add_argument("--gaps", type=Path, default=None,
                            help="可选：缺证追问侧车 JSONL；只在 ambiguous 时写，不改变预测字段")
            sp.add_argument("--obs", type=Path, default=None,
                            help="可选：把这次读到的结构化事实单独落盘，供页面做预填确认")
        if name == "build":
            sp.add_argument("--only-rule", help="生成一个指定规则版本的独立产物")
            sp.add_argument("--compile", dest="compile_mode", default="off",
                            choices=["off", "shadow", "apply"],
                            help="off=手写参数（默认，产物不变）；shadow=只出编译报告；"
                                 "apply=闸门全过的规则用模型编译的参数替换")
            sp.add_argument("--compile-rules", default=None,
                            help="只编译这些规则，逗号分隔，例如 R022,R055")
            sp.add_argument("--compile-facts", type=Path, default=None,
                            help="可选：facts fixture JSONL，提供则跑行为闸")
            sp.add_argument("--allow-contract-change", action="store_true",
                            help="允许 facts 字段表变化（会使观察缓存失效）")
    args = parser.parse_args(argv)
    return COMMANDS[args.command][0](args) or 0


if __name__ == "__main__":
    sys.exit(main())
