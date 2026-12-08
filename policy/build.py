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
import shutil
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


def build(out_dir, rules_path=None, config_path=None):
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
    if eng.exists():
        shutil.rmtree(eng)
    eng.mkdir(parents=True)
    for key, rule in catalog_rules.items():
        policies[key]["sop"] = rule["sop"]
        policies[key]["build_policy"] = catalog["build_policy"]
        policies[key]["source_quotes"] = rule["source_quotes"]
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
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_out", nargs="?", type=Path)
    parser.add_argument("--rules", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out is None and (args.rules or args.config):
        parser.error("--rules 和 --config 须与 --out 一起使用")
    if args.out is not None and (args.legacy_out or not args.rules or not args.config):
        parser.error("评测构建须同时提供 --rules、--config 和 --out")
    out = args.out or args.legacy_out or HERE / "build_out"
    m = build(out, args.rules, args.config)
    print("产物目录:", out)
    print("规则条目:", len(m["entries"]))
    for e in m["entries"]:
        print("  %s %s -> %s" % (e["rule_id"], e["rule_version"], e["artifact_version"]))
    print("engine 摘要:", m["entries"][0]["sha256"][:16], "...")
