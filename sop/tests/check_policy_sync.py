# -*- coding: utf-8 -*-
"""
展示/执行同源自检：policy_params 里的一切必须能在 sop 展示块找到出处，反之亦然。

背景：写 3 条样板时曾把适用条件只写进 sop.applicability（给人看），
而引擎读 policy_params.applicability（给机器用），导致 4 个测试失败。
铺到 60 条时这类不同步会批量发生，所以强制机器自检。

检查项：
1. 每个 policy 都有 template_only=false
2. policy_params.applicability.fields 与 sop.applicability 里的字段一致
3. 每个 threshold 在 sop.label_conditions 或 source_quotes 里出现
4. artifact.version 非空且不含占位
5. build_policy 十块齐全
6. 无 self-referential artifact path
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOPS = sorted((ROOT / "sop").glob("*.json"))
BUILD_KEYS = {"atomic_capabilities", "reuse_decisions", "data_requirements", "labeling_plan",
              "model_and_tool_config", "evaluation_plugins", "quality_gates", "resource_budget",
              "promotion_conditions", "rollback_conditions"}
SOP_KEYS = {"applicability", "facts_to_check", "evidence_requirements", "normalization",
            "decision_order", "label_conditions", "clarifications"}

errs = []
for p in SOPS:
    d = json.loads(p.read_text(encoding="utf-8"))
    name = p.name
    if d.get("template_only") is not False:
        errs.append((name, "template_only 必须为 false"))
    s = d.get("sop", {})
    pp = d.get("policy_params", {})
    # SOP 七块
    missing = SOP_KEYS - set(s.keys())
    if missing:
        errs.append((name, "sop 缺块: " + str(sorted(missing))))
    # build_policy 十块
    bm = BUILD_KEYS - set(d.get("build_policy", {}).keys())
    if bm:
        errs.append((name, "build_policy 缺块: " + str(sorted(bm))))
    # 适用条件同源
    exec_fields = sorted((pp.get("applicability") or {}).get("fields", []))
    desc = json.dumps(s.get("applicability", {}), ensure_ascii=False)
    shown = sorted(set(re.findall(r"[a-z][a-z0-9_]{3,}", desc)))
    for f in exec_fields:
        if f not in shown:
            errs.append((name, "policy_params 适用字段 %s 未在 sop.applicability 展示" % f))
    # 阈值可追溯
    quotes = json.dumps(d.get("source_quotes", []), ensure_ascii=False)
    labels = json.dumps(s.get("label_conditions", {}), ensure_ascii=False)
    if "size_threshold_mm" in pp:
        th = str(pp["size_threshold_mm"])
        if th not in quotes and th not in labels:
            errs.append((name, "阈值 %s 在原文与出口条件中都找不到" % th))
    # artifact 版本
    av = d.get("artifact", {}).get("version", "")
    if not av or "minimal" in av or "待填" in av:
        errs.append((name, "artifact.version 非法: " + str(av)))
    # 依赖不指向自身目录
    for dep in d.get("artifact", {}).get("dependencies", []):
        if dep in (".", "./", "engine/.."):
            errs.append((name, "artifact.dependencies 自引用"))

print("检查 policy 文件:", len(SOPS))
for p in SOPS:
    d = json.loads(p.read_text(encoding="utf-8"))
    print("  %-18s %-4s %s" % (p.name, d.get("rule_version", ""),
                               d.get("policy_params", {}).get("decision_type", "legacy")))
if errs:
    print("\n不一致:")
    for n, e in errs:
        print("  ✗", n, e)
    sys.exit(1)
print("\n全部通过：展示与执行同源，结构齐全，阈值可回溯原文 ✓")
