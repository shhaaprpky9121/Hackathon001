#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""实验：事实层类型归一能把 Q 从 0.9556 抬到多少（不改引擎，只做离线对照）。

背景：公开集 64 单元里有 2 条误判，根因不是规则理解错，而是**识图产出的事实类型
与判定器期望的类型不一致**：
  R041  front_weight/back_weight 有时是 {"raw","value","unit"} 字典，
        而 checks.normalize_unit 只接受 [value, unit] 列表 → TypeError → 判 False → reject；
  R005  unobscured_same_field 有时是 {"exists":true,...} 字典，
        而 check 期望布尔 true → eq(dict,true)=False → reject。

本脚本从观察缓存取出 64 单元事实，只做两处类型归一（字典→列表 / 字典→布尔），
其余事实一字不改，再跑一次 infer 并算分，用来量化「修类型契约」值多少分。
不写回缓存、不改 policy、不改引擎。

用法：
    python3 -B output/experiment_fact_type_norm.py --artifacts artifacts
"""
import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
PUB = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集"


def normalize(value):
    """只归一这两种已确认的形态，不做任何语义猜测。"""
    if isinstance(value, dict):
        if "value" in value and "unit" in value:
            return [value["value"], value["unit"]]
        if isinstance(value.get("exists"), bool):
            return value["exists"]
    return value


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifacts", default=str(ROOT / "artifacts"))
    ap.add_argument("--inputs", default=str(PUB / "inputs" / "audit_inputs.jsonl"))
    ap.add_argument("--references", default=str(PUB / "reference_predictions.jsonl"))
    a = ap.parse_args()

    art = pathlib.Path(a.artifacts).resolve()
    inputs = pathlib.Path(a.inputs).resolve()

    # 1. 从缓存取事实（清空网关变量，确保这一步不联网）
    for key in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "O2_MODEL"):
        os.environ.pop(key, None)
    os.environ["O2_OBSERVE_CACHE"] = str(art / ".observe_cache")
    sys.path.insert(0, str(ROOT / "policy"))
    from engine import observe  # noqa: E402

    policy = json.loads((art / "engine" / "policy.json").read_text(encoding="utf-8"))
    units = [json.loads(l) for l in inputs.read_text(encoding="utf-8").splitlines() if l.strip()]

    work = pathlib.Path(tempfile.mkdtemp(prefix="o2-typenorm-"))
    raw_rows, norm_rows, changed = [], [], []
    for u in units:
        p = policy[f"{u['rule_id']}@{u['rule_version']}"]
        rec = observe.observe(u, p, inputs.parent, None)
        facts = rec.get("facts") or {}
        raw_rows.append({"audit_unit_id": u["audit_unit_id"], "facts": facts,
                         "evidence": rec.get("evidence") or []})
        new = {}
        for k, v in facts.items():
            nv = normalize(v)
            if nv != v:
                changed.append((u["audit_unit_id"], u["rule_id"], k,
                                type(v).__name__, json.dumps(v, ensure_ascii=False)[:80]))
            new[k] = nv
        norm_rows.append({"audit_unit_id": u["audit_unit_id"], "facts": new,
                          "evidence": rec.get("evidence") or []})

    print(f"事实取自缓存：{len(raw_rows)} 单元；类型归一改动 {len(changed)} 处")
    for c in changed:
        print("  ", c[0][:12], c[1], c[2], c[3], "->", c[4])

    def run(rows, tag):
        f = work / f"facts_{tag}.jsonl"
        f.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        out = work / f"pred_{tag}.jsonl"
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "policy" / "app.py"), "infer",
             "--input", str(inputs), "--artifacts", str(art), "--facts", str(f), "--out", str(out)],
            cwd=str(ROOT), capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit(proc.stderr or proc.stdout)
        score = subprocess.run(
            [sys.executable, "-B", "metric_reference.py", "--inputs", "inputs/audit_inputs.jsonl",
             "--references", pathlib.Path(a.references).name, "--predictions", str(out)],
            cwd=str(PUB), capture_output=True, text=True)
        if score.returncode != 0:
            raise SystemExit(score.stderr or score.stdout)
        return json.loads(score.stdout)

    before, after = run(raw_rows, "raw"), run(norm_rows, "norm")
    print("\n指标            归一前      归一后")
    for k in ("correct", "accuracy", "quality", "correct_decisive_coverage", "machine_review_rate"):
        print(f"{k:<26}{before[k]:<12.6g}{after[k]:.6g}")
    print(f"\nQ 提升 {after['quality'] - before['quality']:+.4f}")
    print("说明：这是离线对照实验，只改事实类型，不改规则、阈值或判定逻辑。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())