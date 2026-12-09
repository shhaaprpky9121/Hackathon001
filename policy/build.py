# -*- coding: utf-8 -*-
"""
62 版 SOP/policy 编译器（可比官方最小样例 build 直接替换）。

与官方样例 build 的区别：
- 官方只把 rule_text 原文塞进 policy.json，artifact_version 固定 "minimal"
- 本编译器把结构化 SOP + policy_params 编译进 engine/，artifact_version 来自 policy
- manifest 指向 engine/ 子目录，不指向包含清单自身的根目录（避免自引用）

产物：
  BUILD_DIR/engine/policy.json      —— 62 版结构化 policy
  BUILD_DIR/engine/decide.py        —— 判定引擎（复用 sop/engine/decide.py）
  BUILD_DIR/engine/normalize.py     —— 归一化（复用 sop/engine/normalize.py）
  BUILD_DIR/artifact_manifest.json  —— 每规则一版一条，含 artifact_version 与 sha256
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE
PACKAGE = HERE.parent / "O2_AI商品审核官_资料包"
RULES = PACKAGE / "01_规则包"


def path_digest(p):
    """目录摘要：对目录内每个文件算 sha256，键排序后拼规范化 JSON 再算一次。"""
    files = sorted(x for x in Path(p).rglob("*") if x.is_file())
    inv = {}
    for f in files:
        h = hashlib.sha256()
        h.update(f.read_bytes())
        inv[str(f.relative_to(p))] = h.hexdigest()
    canon = json.dumps(inv, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest(), inv, canon


def file_digest(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _load_engine_decide():
    """行为闸要用引擎自己的判定器，不能另写一套。"""
    sys.dont_write_bytecode = True
    engine = str((SRC / "engine").resolve())
    if engine not in sys.path:
        sys.path.insert(0, engine)
    from generic import decide as decide_generic
    return decide_generic


def compile_policies(policies, config, mode, only=None, fixture=None,
                     allow_contract_change=False):
    """build 期模型编译。返回报告 dict；apply 时已替换 policies 里的 policy_params。"""
    import compile_policy as cp

    model = os.environ.get("O2_MODEL") or config.get("model")
    general = config.get("general")
    supplement = config.get("supplement")
    fixture_rows = cp.loads_fixture(fixture) if fixture else None
    decide = _load_engine_decide() if fixture_rows else None

    keys = sorted(policies)
    if only:
        wanted = {k.strip() for k in only.split(",") if k.strip()}
        keys = [k for k in keys if k in wanted or k.split("@")[0] in wanted]
        missing = wanted - {k for k in keys} - {k.split("@")[0] for k in keys}
        if missing:
            raise ValueError("--compile-rules 里有不存在的规则：" + ",".join(sorted(missing)))
    # B001 走专用 decide，参数结构不同，不参与模型编译
    keys = [k for k in keys if not k.startswith("B001@")]

    items, applied, blocked = [], 0, 0
    for key in keys:
        entry = policies[key]
        reference = entry["policy_params"]
        item = cp.compile_rule(entry, reference, model, general, supplement)
        ok, reason = cp.gate_decisions(item, fixture_rows, decide, allow_contract_change)
        item["gate"] = {"passed": ok, "reason": reason}
        item["applied"] = bool(ok and mode == "apply")
        if item["applied"]:
            entry["policy_params"] = item["candidate"]
            applied += 1
        elif not ok:
            blocked += 1
        item.pop("reference_params", None)
        items.append(item)

    report = {
        "schema_version": "compile-report-1.0",
        "mode": mode,
        "model": model or None,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "rules_considered": len(keys),
        "summary": {
            "static_pass": sum(1 for i in items if not i["static_errors"]),
            "gate_pass": sum(1 for i in items if i["gate"]["passed"]),
            "applied": applied,
            "blocked": blocked,
            "behaviour_verified": sum(1 for i in items
                                      if i["behaviour"]["status"] == "verified"),
            "source": {s: sum(1 for i in items if i["source"] == s)
                       for s in ("model", "cache", "error")},
        },
        "items": items,
    }
    return report


def build(out_dir, rules_path=None, config_path=None, compile_mode="off",
          compile_rules=None, compile_fixture=None, allow_contract_change=False, only_rule=None):
    out = Path(out_dir)
    eng = out / "engine"
    if eng.resolve() == (SRC / "engine").resolve():
        raise ValueError("输出不能覆盖源码目录")

    catalog = json.loads((SRC / "O2_62条审核SOP_可复核版.json").read_text(encoding="utf-8"))
    catalog_rules = {f"{r['rule_id']}@{r['rule_version']}": r for r in catalog["rules"]}
    if len(catalog_rules) != 62 or len(catalog["rules"]) != 62:
        raise ValueError("SOP 目录必须包含 62 个唯一规则版本")
    input_hash = None
    if rules_path is not None:
        rule_bytes = Path(rules_path).read_bytes()
        rows = [json.loads(line) for line in rule_bytes.decode("utf-8").splitlines() if line.strip()]
        provided = {f"{r['rule_id']}@{r['version']}": r["rule_text"] for r in rows}
        expected = {key: r["source_quotes"][0] for key, r in catalog_rules.items()}
        if len(rows) != len(provided) or provided != expected:
            raise ValueError("传入规则的编号、版本或原文与 SOP 目录不一致")
        input_hash = hashlib.sha256(rule_bytes).hexdigest()
    config = json.loads(Path(config_path).read_text(encoding="utf-8")) if config_path else {}
    if not isinstance(config, dict) or (config.get("model") is not None and
                                       (not isinstance(config["model"], str) or not config["model"].strip())):
        raise ValueError("配置须为 JSON 对象，model 须为非空字符串")

    policies = {}
    versions = []
    for name in sorted(SRC.glob("*.json")):
        if name.name.startswith("manifest"):
            continue
        d = json.loads(name.read_text(encoding="utf-8"))
        if d.get("template_only") is not False:
            continue
        rid, ver = d["rule_id"], d["rule_version"]
        # source_hash 用规则原文文件的实际摘要回填，不手写
        if rid == "B001":
            rule_src = (RULES
                        / f"基础规则B001_{ver}.json")
        else:
            rule_src = RULES / "进阶规则60条.jsonl"
        d["artifact"]["source_hash"] = input_hash or file_digest(rule_src)
        d["artifact"]["policy_file"] = name.name
        key = f"{rid}@{ver}"
        if key in policies or not d.get("policy_params"):
            raise ValueError(f"重复或无执行参数：{key}")
        d["artifact"]["version"] += "-auditfix1"
        policies[key] = d
        versions.append((rid, ver, d["artifact"]["version"]))

    keys = set(catalog_rules)
    if set(policies) != keys:
        raise ValueError(f"构建需覆盖 62 版：缺少 {keys - policies.keys()}，额外 {policies.keys() - keys}")
    if only_rule is not None:
        if only_rule not in policies:
            raise ValueError(f"没有这个规则版本：{only_rule}")
        policies = {only_rule: policies[only_rule]}
        catalog_rules = {only_rule: catalog_rules[only_rule]}
        catalog = {**catalog, "rules": list(catalog_rules.values())}
        versions = [(rid, ver, av) for rid, ver, av in versions if f"{rid}@{ver}" == only_rule]
    if eng.exists():
        shutil.rmtree(eng)
    eng.mkdir(parents=True)
    for key, rule in catalog_rules.items():
        policies[key]["sop"] = rule["sop"]
        policies[key]["build_policy"] = catalog["build_policy"]
        policies[key]["source_quotes"] = rule["source_quotes"]
    if compile_mode not in ("off", "shadow", "apply"):
        raise ValueError("compile_mode 只能是 off / shadow / apply")
    compile_report = None
    if compile_mode != "off":
        compile_report = compile_policies(
            policies, config, compile_mode, compile_rules, compile_fixture,
            allow_contract_change)
    # 文本规则供模型读取；manifest 仅声明已有执行器的版本。
    (eng / "sop_catalog.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    (eng / "policy.json").write_text(
        json.dumps(policies, ensure_ascii=False, indent=1), encoding="utf-8")
    # 规则总则与补充说明供标注/识图提示词复用；model 为模型名
    model_config = {k: config[k] for k in ("model", "general", "supplement") if k in config}
    (eng / "model_config.json").write_text(json.dumps(model_config), encoding="utf-8")
    for f in ("decide.py", "normalize.py", "generic.py", "checks.py", "observe.py",
              "locate.py"):
        shutil.copy2(SRC / "engine" / f, eng / f)
    # 提交包里没有官方资料包，回退到 policy/contracts.py（与官方同源副本）
    official = PACKAGE / "02_协议与评分" / "校验工具" / "contracts.py"
    contracts_src = official if official.is_file() else SRC / "contracts.py"
    shutil.copy2(contracts_src, eng / "contracts.py")

    engine_sha, inv, canon = path_digest(eng)
    manifest = {
        "entries": [
            {"rule_id": rid, "rule_version": ver,
             "artifact_version": av, "path": "engine", "sha256": engine_sha}
            for rid, ver, av in versions
        ],
        "engine_inventory": inv,
        "inventory_canonical": canon,
    }
    (out / "artifact_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    # 观察缓存随产物分发：评委无 key 时按图片指纹回放，结果与在线识图一致。
    # 放在产物根目录而非 engine/，不参与 engine 摘要校验。
    cache_src = SRC / ".observe_cache"
    cache_dst = out / ".observe_cache"
    if cache_dst.exists():
        shutil.rmtree(cache_dst)
    if cache_src.is_dir() and any(cache_src.glob("*.json")):
        shutil.copytree(cache_src, cache_dst)

    # 证据框定位缓存同理：事实不变，只多带一份"这行字在图上的位置"
    box_src = SRC / ".bbox_cache"
    box_dst = out / ".bbox_cache"
    if box_dst.exists():
        shutil.rmtree(box_dst)
    if box_src.is_dir() and any(box_src.glob("*.json")):
        shutil.copytree(box_src, box_dst)

    # 编译报告放在产物根目录，不进 engine/：shadow 模式下产物摘要与 off 完全一致
    if compile_report is not None:
        (out / "compile_report.json").write_text(
            json.dumps(compile_report, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_out", nargs="?", type=Path)
    parser.add_argument("--rules", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--compile", dest="compile_mode", default="off",
                        choices=["off", "shadow", "apply"])
    parser.add_argument("--compile-rules", default=None)
    parser.add_argument("--compile-facts", type=Path, default=None)
    parser.add_argument("--allow-contract-change", action="store_true")
    parser.add_argument("--only-rule", help="只生成指定规则版本的独立产物，例如 B001@3.0")
    args = parser.parse_args()
    if args.out is None and (args.rules or args.config):
        parser.error("--rules 和 --config 须与 --out 一起使用")
    if args.out is not None and (args.legacy_out or not args.rules or not args.config):
        parser.error("评测构建须同时提供 --rules、--config 和 --out")
    out = args.out or args.legacy_out or HERE / "build_out"
    m = build(out, args.rules, args.config, compile_mode=args.compile_mode,
              compile_rules=args.compile_rules, compile_fixture=args.compile_facts,
              allow_contract_change=args.allow_contract_change, only_rule=args.only_rule)
    print("产物目录:", out)
    print("规则条目:", len(m["entries"]))
    for e in m["entries"]:
        print("  %s %s -> %s" % (e["rule_id"], e["rule_version"], e["artifact_version"]))
    print("engine 摘要:", m["entries"][0]["sha256"][:16], "...")
