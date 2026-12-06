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
import hashlib
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE


def _default_rules_dir():
    """回退用的资料包目录；目录层级不足时返回一个不存在的路径而非抛 IndexError。"""
    try:
        return HERE.parents[3] / "O2_AI商品审核官_资料包" / "01_规则包"
    except IndexError:
        return HERE / "_no_rules_dir_"


RULES = _default_rules_dir()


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


def _text_digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fallback_rules_map():
    """仅在没有 --rules 时，从资料包目录兜底读取规则原文。

    正式运行由 --rules 传入，不依赖任何外部目录。
    """
    m = {}
    base = RULES
    if not base.is_dir():
        return m
    for f in sorted(base.glob("基础规则B001_*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        ver = d.get("rule_version", d.get("version"))
        m[f"{d['rule_id']}@{ver}"] = d.get("rule_text", "")
    adv = base / "进阶规则60条.jsonl"
    if adv.is_file():
        for line in adv.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                m[f"{d['rule_id']}@{d['version']}"] = d.get("rule_text", "")
    return m


def build(out_dir, rules=None, config=None):
    """编译 62 版 policy 到 out_dir。

    rules  : dict{"rule_id@version": rule_text}；为 None 时回退读资料包目录。
    config : dict，取 general / supplement / model 写入 policy 的 _meta。
    """
    out = Path(out_dir)
    eng = out / "engine"
    if eng.resolve() == (SRC / "engine").resolve():
        raise ValueError("输出不能覆盖源码目录")

    rules_map = rules if rules is not None else _fallback_rules_map()

    policies = {}
    versions = []
    for name in sorted(SRC.glob("*.json")):
        if name.name.startswith("manifest"):
            continue
        d = json.loads(name.read_text(encoding="utf-8"))
        if d.get("template_only") is not False:
            continue
        rid, ver = d["rule_id"], d["rule_version"]
        key0 = f"{rid}@{ver}"
        if key0 in rules_map:
            # source_hash 用 --rules 传入的规则原文文本摘要，不依赖外部目录层级
            d["artifact"]["source_hash"] = _text_digest(rules_map[key0])
            # 逐字原文随产物走，避免 source_quotes 缩写后出现双份真相
            d["rule_text"] = rules_map[key0]
        else:
            # 回退：沿用原规则包文件摘要
            if rid == "B001":
                rule_src = RULES / f"基础规则B001_{ver}.json"
            else:
                rule_src = RULES / "进阶规则60条.jsonl"
            d["artifact"]["source_hash"] = file_digest(rule_src)
        d["artifact"]["policy_file"] = name.name
        key = f"{rid}@{ver}"
        if key in policies or not d.get("policy_params"):
            raise ValueError(f"重复或无执行参数：{key}")
        policies[key] = d
        versions.append((rid, ver, d["artifact"]["version"]))

    catalog = json.loads((SRC / "O2_62条审核SOP_可复核版.json").read_text(encoding="utf-8"))
    keys = {f"{rule['rule_id']}@{rule['rule_version']}" for rule in catalog["rules"]}
    if set(policies) != keys or len(keys) != 62:
        raise ValueError(f"构建需覆盖 62 版：缺少 {keys - policies.keys()}，额外 {policies.keys() - keys}")
    if eng.exists():
        shutil.rmtree(eng)
    eng.mkdir(parents=True)
    for rule in catalog["rules"]:
        key = rule["rule_id"] + "@" + rule["rule_version"]
        if key in policies:
            policies[key]["sop"] = rule["sop"]
            policies[key]["build_policy"] = catalog["build_policy"]
    # 文本规则供模型读取；manifest 仅声明已有执行器的版本。
    (eng / "sop_catalog.json").write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    # policy.json 保持 {rule@ver: policy} 纯结构，不在顶层混入元数据
    (eng / "policy.json").write_text(
        json.dumps(policies, ensure_ascii=False, indent=1), encoding="utf-8")
    cfg = config or {}
    (eng / "engine_config.json").write_text(
        json.dumps({
            "schema_version": "1.3.1",
            "general": cfg.get("general", ""),
            "supplement": cfg.get("supplement", ""),
            "model": cfg.get("model"),
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    for f in ("decide.py", "normalize.py", "generic.py", "checks.py"):
        shutil.copy2(SRC / "engine" / f, eng / f)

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
    return manifest


def load_rules(path):
    """读 --rules 传入的 RULES_JSONL（也兼容 JSON 数组），返回 {id@ver: rule_text}。"""
    p = Path(path)
    text = p.read_text(encoding="utf-8").strip()
    if not text:
        return {}
    try:
        obj = json.loads(text)
        records = obj if isinstance(obj, list) else [obj]
    except json.JSONDecodeError:
        records = [json.loads(x) for x in text.splitlines() if x.strip()]
    m = {}
    for r in records:
        rid = r.get("rule_id")
        ver = r.get("version", r.get("rule_version"))
        if not rid or not ver:
            continue
        m[f"{rid}@{ver}"] = r.get("rule_text", "")
    return m


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rules", help="RULES_JSONL（缺省回退资料包目录）")
    ap.add_argument("--config", help="CONFIG_JSON（general/supplement/model）")
    ap.add_argument("--out", default=str(HERE / "build_out"))
    args = ap.parse_args()
    rules = load_rules(args.rules) if args.rules else None
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8")) if args.config else None
    m = build(args.out, rules=rules, config=cfg)
    print("产物目录:", out)
    print("规则条目:", len(m["entries"]))
    for e in m["entries"]:
        print("  %s %s -> %s" % (e["rule_id"], e["rule_version"], e["artifact_version"]))
    print("engine 摘要:", m["entries"][0]["sha256"][:16], "...")
