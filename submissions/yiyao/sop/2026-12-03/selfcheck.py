# -*- coding: utf-8 -*-
"""五命令端到端自检：不联网、不读参考答案（evaluate 除外）。

    python3 selfcheck.py [--rules RULES_JSONL] [--config CONFIG_JSON]

检查项：
  1 build   产出 62 条 policy，rule_text 与 --rules 逐字一致
  2 infer   对公开集 64 单元输出，且 100% 通过协议校验（无 facts 时全 error 也合法）
  3 iterate base -> candidate 的 no_change 与 changed 两条路径
  4 evaluate 能调起插件并给出报告（无插件目录则跳过）
  5 回归   test_policies.py 189 条事实层断言
"""
import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import artifact_hash  # noqa: E402
import app  # noqa: E402
import build as build_mod  # noqa: E402
import infer as infer_mod  # noqa: E402
from contracts import prediction_errors, read_rows  # noqa: E402

def _pkg_root():
    try:
        return HERE.parents[3] / "O2_AI商品审核官_资料包"
    except IndexError:
        return HERE / "_no_pkg_"


PKG = _pkg_root()
DEFAULT_RULES = PKG / "04_最小对接样例" / "rules.jsonl"
DEFAULT_CONFIG = PKG / "04_最小对接样例" / "config.json"
PUBLIC_INPUTS = PKG / "03_公开开发集" / "inputs" / "audit_inputs.jsonl"
PUBLIC_REFS = PKG / "03_公开开发集" / "reference_predictions.jsonl"

ok, fail = [], []


def check(name, cond, detail=""):
    (ok if cond else fail).append(name)
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rules", default=str(DEFAULT_RULES))
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        build_dir = tmp / "build"

        print("\n1) build")
        rules = build_mod.load_rules(args.rules)
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        manifest = build_mod.build(build_dir, rules=rules, config=cfg)
        check("build 产出 62 条", len(manifest["entries"]) == 62,
              f"{len(manifest['entries'])} 条")
        policies = app.load_policy(build_dir)
        bad_text = [k for k, v in policies.items()
                    if v.get("rule_text", "").strip() != rules.get(k, "").strip()]
        check("rule_text 与 --rules 逐字一致", not bad_text, f"{len(bad_text)} 条不一致")
        bad_hash = [k for k, v in policies.items()
                    if v["artifact"]["source_hash"]
                    != hashlib.sha256(rules[k].encode("utf-8")).hexdigest()]
        check("source_hash 等于原文摘要", not bad_hash, f"{len(bad_hash)} 条不一致")

        print("\n2) infer（无 facts，预期全部 error 但必须合法）")
        preds_path = tmp / "preds.jsonl"
        rows = infer_mod.run(build_dir, PUBLIC_INPUTS, preds_path)
        check("infer 覆盖全部输入", len(rows) == len(read_rows(PUBLIC_INPUTS)),
              f"{len(rows)} 条")
        tasks = {t["audit_unit_id"]: t for t in read_rows(PUBLIC_INPUTS)}
        illegal = [(r["audit_unit_id"], prediction_errors(r, tasks[r["audit_unit_id"]]))
                   for r in rows]
        illegal = [x for x in illegal if x[1]]
        check("预测 100% 通过协议校验", not illegal, f"{len(illegal)} 条不合法")

        print("\n3) iterate（no_change / changed）")
        fb = {
            "schema_version": "1.3.1", "feedback_id": "selfcheck",
            "base_artifact_sha256": artifact_hash.path_digest(build_dir),
            "items": [
                {"packet_id": "p-noop", "audit_unit_id": rows[0]["audit_unit_id"],
                 "teacher_proposal": "仅演示接口，不改口径", "teacher_source": "selfcheck"},
                {"packet_id": "p-accept", "audit_unit_id": rows[0]["audit_unit_id"],
                 "teacher_proposal": "修订 policy 参数", "teacher_source": "selfcheck"},
            ],
        }
        fb_path = tmp / "feedback.json"
        fb_path.write_text(json.dumps(fb, ensure_ascii=False), encoding="utf-8")
        empty = tmp / "repair_empty.jsonl"
        empty.write_text("", encoding="utf-8")

        cand1 = tmp / "cand_noop"
        rc1 = app.main(["iterate", "--base", str(build_dir), "--feedback", str(fb_path),
                        "--input", str(empty), "--out", str(cand1)])
        rep1 = json.loads((cand1 / "iteration_report.json").read_text(encoding="utf-8"))
        check("no_change 路径", rc1 == 0 and rep1["action"] == "no_change")

        repair = tmp / "repair_accept.jsonl"
        repair.write_text(json.dumps({
            "packet_id": "p-accept", "audit_unit_id": rows[0]["audit_unit_id"],
            "decision": "accept",
            "policy_patch": {"rule_id": rows[0]["rule_id"],
                             "rule_version": rows[0]["rule_version"],
                             "set": {"artifact.revision_note": "selfcheck"}},
            "reason": "selfcheck", "rule_citations": [],
        }, ensure_ascii=False) + "\n", encoding="utf-8")
        cand2 = tmp / "cand_changed"
        rc2 = app.main(["iterate", "--base", str(build_dir), "--feedback", str(fb_path),
                        "--input", str(repair), "--out", str(cand2)])
        rep2 = json.loads((cand2 / "iteration_report.json").read_text(encoding="utf-8"))
        check("changed 路径", rc2 == 0 and rep2["action"] == "changed")
        check("candidate 新哈希且可再跑 infer",
              rep2["candidate_artifact_sha256"] != rep2["base_artifact_sha256"]
              and len(infer_mod.run(cand2, PUBLIC_INPUTS, tmp / "p2.jsonl"))
              == len(read_rows(PUBLIC_INPUTS)))

        print("\n4) evaluate")
        plugins = app.find_plugins_dir()
        if plugins is None:
            check("evaluate（插件目录缺失，跳过）", True)
        else:
            repo = tmp / "report.json"
            rc = app.main(["evaluate", "--plugin", "quality",
                           "--inputs", str(PUBLIC_INPUTS), "--outputs", str(preds_path),
                           "--references", str(PUBLIC_REFS), "--out", str(repo)])
            check("evaluate 产出报告", rc == 0 and repo.is_file())

        print("\n5) policy 回归")
        proc = subprocess.run([sys.executable, "test_policies.py"], cwd=HERE,
                              capture_output=True, text=True)
        check("test_policies 全绿", proc.returncode == 0,
              proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "")

    print(f"\n结果：{len(ok)} 通过 / {len(fail)} 失败")
    if fail:
        print("失败项：" + ", ".join(fail))
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
