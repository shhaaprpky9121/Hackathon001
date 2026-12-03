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
RULES = HERE.parents[3] / "O2_AI商品审核官_资料包" / "01_规则包"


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


def build(out_dir):
    out = Path(out_dir)
    eng = out / "engine"
    if eng.resolve() == (SRC / "engine").resolve():
        raise ValueError("输出不能覆盖源码目录")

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
    (eng / "policy.json").write_text(
        json.dumps(policies, ensure_ascii=False, indent=1), encoding="utf-8")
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


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else str(HERE / "build_out")
    m = build(out)
    print("产物目录:", out)
    print("规则条目:", len(m["entries"]))
    for e in m["entries"]:
        print("  %s %s -> %s" % (e["rule_id"], e["rule_version"], e["artifact_version"]))
    print("engine 摘要:", m["entries"][0]["sha256"][:16], "...")
