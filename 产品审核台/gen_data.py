#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从官方公开集生成正式前端 index11.html 的数据文件 index11-data.js（单文件、离线可用）。"""
import argparse, glob, json, os, re
import pathlib

HERE = pathlib.Path(__file__).resolve().parent          # 产品审核台/
ROOT = HERE.parent                                      # 仓库根

ap = argparse.ArgumentParser(description="从公开开发集生成 根目录 index11-data.js")
ap.add_argument("--pkg", default="", help="资料包目录；默认在仓库根下自动查找 O2_*资料包")
args = ap.parse_args()

if args.pkg:
    BASE = args.pkg
else:
    cands = [str(ROOT / "O2_AI商品审核官_资料包")] + sorted(glob.glob(str(ROOT / "O2_*资料包")))
    BASE = next((c for c in cands if os.path.isdir(c)), "")
if not BASE:
    raise SystemExit("找不到 O2 资料包目录，用 --pkg 指定")
PUB = os.path.join(BASE, "03_公开开发集")
REL = "assets/"


def load_jsonl(p):
    with open(p, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


rules = []
for r in load_jsonl(os.path.join(BASE, "01_规则包", "进阶规则60条.jsonl")):
    rules.append({
        "id": r["rule_id"], "version": r["version"], "family": r["rule_family"],
        "title": r["title"], "text": r["rule_text"],
    })
for v in ("3.0", "3.1"):
    d = json.load(open(os.path.join(BASE, "01_规则包", f"基础规则B001_{v}.json"), encoding="utf-8"))
    rules.append({
        "id": d.get("rule_id", "B001"), "version": v, "family": "基础规则",
        "title": d.get("title", "包装与证明文件完整性"), "text": d["rule_text"],
    })
rules.sort(key=lambda x: (x["id"] != "B001", x["id"], x["version"]))

# 每条规则的实现状态（唯一真相：sop/ 里实际存在的可执行 policy）
IMPLEMENTED = {"B001@3.0", "B001@3.1", "R001@3.0", "R022@3.0", "R055@3.0"}
# 语义缺口已澄清为可执行分支（输出 ambiguous，不自补阈值）：policy 在 submissions/
CLARIFIED = {"R059@3.0", "R060@3.0"}
for r in rules:
    k = r["id"] + "@" + r["version"]
    r["impl"] = "verified" if k in IMPLEMENTED else ("clarified" if k in CLARIFIED else "skeleton")

inputs = {u["audit_unit_id"]: u for u in load_jsonl(os.path.join(PUB, "inputs", "audit_inputs.jsonl"))}
gold = {g["audit_unit_id"]: g for g in load_jsonl(os.path.join(PUB, "references", "audit_gold.jsonl"))}
pred = {p["audit_unit_id"]: p for p in load_jsonl(os.path.join(PUB, "reference_predictions.jsonl"))}

# 本引擎的真实跑测结果（output/runs/ 里最新一轮）。
# 注意：pred 是官方参考预测，不是我们的输出；前端评测必须用 ours，否则展示的是参考答案的分数。
RUNS = ROOT / "output" / "runs"
ours, run_meta = {}, None
if RUNS.is_dir():
    def run_order(path):
        date = re.search(r"_([0-9]{8})$", path.stem)
        return (date.group(1) if date else "", path.stat().st_mtime_ns, path.name)

    cand = sorted((p for p in RUNS.glob("公开集64单元_*.jsonl") if "评分" not in p.name),
                  key=run_order, reverse=True)
    if cand:
        src = cand[0]
        ours = {r["audit_unit_id"]: r for r in load_jsonl(str(src))}
        run_meta = {"file": src.name, "units": len(ours),
                    "mtime": __import__("datetime").datetime.fromtimestamp(src.stat().st_mtime).strftime("%Y-%m-%d %H:%M")}
        score = src.with_suffix(".score.json")
        if src.name == "公开集64单元_无密钥回放_20261207.jsonl" and not score.is_file():
            score = RUNS / "公开集64单元_评分_20261207.json"
        if score.is_file():
            s = json.load(open(score, encoding="utf-8"))
            run_meta["metrics"] = {k: s.get(k) for k in
                                   ("accuracy", "applicability_accuracy", "quality",
                                    "correct_decisive_coverage", "machine_review_rate",
                                    "correct", "all", "error", "invalid", "missing")}

units = []
for uid, u in inputs.items():
    g = gold.get(uid, {})
    p = pred.get(uid, {})
    ev = []
    for e in g.get("evidence", []):
        for f in e.get("visible_facts", []):
            ev.append({
                "mid": e["material_id"], "page": e["page_index"],
                "fact": f.get("text", ""), "bbox": f.get("bbox"),
                "readable": f.get("readable", True),
            })
    mats = [{
        "mid": m["material_id"], "role": m["role"], "page": m["page_index"],
        "path": REL + os.path.basename(m["relative_path"]),
        "mime": m["media_type"],
    } for m in u["materials"]]
    md = u.get("metadata", {})
    units.append({
        "uid": uid,
        "sample": u["sample_id"],
        "rule": u["rule_id"],
        "version": u["rule_version"],
        "date": u["review_date"],
        "metadata": md,
        "meta": {
            "market": md.get("market"), "category": md.get("category"),
            "power": md.get("power_mode"), "model": md.get("declared_model"),
            "edge": md.get("package_longest_edge_mm"),
        },
        "mats": mats,
        "gold": {"label": g.get("label"), "app": g.get("applicability"), "reason": g.get("reason", "")},
        "pred": {"label": p.get("label"), "app": p.get("applicability"), "reason": p.get("reason", "")},
        "ours": ({"label": ours[uid].get("label"), "app": ours[uid].get("applicability"),
                  "reason": ours[uid].get("reason", ""), "code": ours[uid].get("reason_code"),
                  "status": ours[uid].get("execution_status"),
                  "error": ours[uid].get("error_code"),
                  "artifact": ours[uid].get("artifact_version"),
                  "trace": ours[uid].get("trace_id"),
                  "latency": ours[uid].get("latency_ms"),
                  "cost": ours[uid].get("cost_units"),
                  "ev": [{"mid": e.get("material_id"), "page": e.get("page_index"),
                          "fact": e.get("fact", ""), "bbox": e.get("bbox"),
                          "rule_quote": e.get("rule_quote")}
                         for e in (ours[uid].get("evidence") or [])]}
                 if uid in ours else None),
        "evidence": ev,
        "case": g.get("case_name", ""),
    })
units.sort(key=lambda x: (x["rule"] != "B001", x["rule"], x["version"]))

pairs = []
for uid in inputs:
    if inputs[uid]["rule_id"] != "B001":
        continue
    edge = inputs[uid]["metadata"].get("package_longest_edge_mm")
    if edge in (79, 90):
        pairs.append({"uid": uid, "edge": edge, "version": inputs[uid]["rule_version"],
                      "label": gold[uid]["label"], "reason": gold[uid]["reason"]})

# ---- SOP/policy 可执行样板摘要（给「SOP 样板」与「审核工作台」用）----
# 主目录是 policy/；老快照 sop/ 只作回退。只收人工逐条核对过的样板。
POLICY_DIR = next((d for d in (ROOT / "policy", ROOT / "sop") if d.is_dir()), ROOT / "policy")
KEEP = {"B001@3.0", "B001@3.1", "R001@3.0", "R022@3.0", "R055@3.0"}
policies = []
for f in sorted(glob.glob(os.path.join(str(POLICY_DIR), "*.json"))):
    d = json.load(open(f, encoding="utf-8"))
    if d.get("template_only") is not False:
        continue  # 跳过空模板
    if (d.get("rule_id", "") + "@" + str(d.get("rule_version", ""))) not in KEEP:
        continue  # 只展示逐条核对过的样板，其余 57 条走通用判定器
    policies.append({
        "rule": d["rule_id"], "version": d["rule_version"], "title": d.get("title", ""),
        "artifact": d.get("artifact", {}).get("version"),
        "decision_type": d.get("policy_params", {}).get("decision_type", "dedicated"),
        "params": d.get("policy_params", {}),
        "sop_keys": list(d.get("sop", {}).keys()),
        "label_conditions": d.get("sop", {}).get("label_conditions"),
        "diff": d.get("diff_from_previous"),
        "quotes": d.get("source_quotes"),
    })
# 每条样板的验证状态（来自 sop/tests 实跑记录，手填为常量）
VERIFIED = {
    "B001@3.0": {"b001": "20/20", "note": "官方真题对拍全对"},
    "B001@3.1": {"b001": "20/20", "note": "官方真题对拍全对，含 90mm 版本反转"},
    "R001@3.0": {"generic": "27 项", "note": "材料齐备判定器覆盖"},
    "R022@3.0": {"generic": "27 项", "note": "尺寸分支判定器覆盖"},
    "R055@3.0": {"generic": "27 项", "note": "条件触发判定器覆盖"},
}
for p in policies:
    p["verified"] = VERIFIED.get(p["rule"] + "@" + p["version"], {})

data = {"rules": rules, "units": units, "pairs": pairs, "policies": policies, "run": run_meta,
        "meta": {"units": len(units), "rules": len(rules), "policies": len(policies),
                 "ours": sum(1 for u in units if u["ours"])}}

print("rules", len(rules), "units", len(units), "pairs", len(pairs))


# ---------- index11.html 的数据（正式前端，放仓库根；材料路径相对仓库根） ----------
idx_units = []
for u in units:
    v = dict(u)
    v["mats"] = [dict(m, path="产品审核台/assets/" + os.path.basename(m["path"])) for m in u["mats"]]
    idx_units.append(v)

# 构建产物里不存规则原文，原文统一从规则包取（按 rule@version 对齐）
RULE_TEXT = {f"{r['id']}@{r['version']}": r for r in rules}

idx_policies = []
for f in sorted(glob.glob(os.path.join(str(POLICY_DIR), "*.json"))):
    d = json.load(open(f, encoding="utf-8"))
    if d.get("template_only") is not False:
        continue
    src = RULE_TEXT.get(f"{d['rule_id']}@{d['rule_version']}", {})
    idx_policies.append({
        "rule": d["rule_id"], "version": str(d["rule_version"]),
        "title": d.get("title") or src.get("title", ""),
        "family": d.get("rule_family") or src.get("family") or "",
        "text": d.get("rule_text") or src.get("text", ""),
        "sop": d.get("sop", {}), "params": d.get("policy_params", {}),
        "file": os.path.basename(f),
    })

idx_rules = [{"id": r["id"], "version": r["version"], "title": r["title"],
              "family": r["family"], "text": r["text"]} for r in rules]

idx = {"rules": idx_rules, "policies": idx_policies, "units": idx_units,
       "pairs": pairs, "run": run_meta,
       "meta": {"units": len(idx_units), "rules": len(idx_rules),
                "policies": len(idx_policies),
                "ours": sum(1 for u in idx_units if u["ours"])}}
IDX_OUT = str(ROOT / "index11-data.js")
with open(IDX_OUT, "w", encoding="utf-8") as f:
    f.write("window.DATA = ")
    json.dump(idx, f, ensure_ascii=False, separators=(",", ":"))
    f.write(";\n")
print("index11:", len(idx_policies), "policies /", len(idx_units), "units ->",
      os.path.relpath(IDX_OUT, str(ROOT)),
      "%.0f KB" % (os.path.getsize(IDX_OUT) / 1024))
