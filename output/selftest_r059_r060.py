#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R059 / R060 语义缺口分支自测（台账最终版口径）。

这两条是「规则本身有缺口」的代表：
  R059 同级两要求冲突（所有练习盒须有空心圆 / 蓝盒不得有空心圆），未给优先级；
  R060 「较小」未定义尺寸范围，不得借用 B001/R022 的 100/80mm。

纪律：缺口不得自行消解，也不得自补阈值；只执行不依赖缺口的通过/拒绝分支。
本脚本用事实层输入验证 12 个分支，不需要模型网关。

用法：
    python3 -B output/selftest_r059_r060.py --artifacts artifacts
"""
import argparse
import json
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent

# 1x1 透明 PNG：事实层回归不需要真实图像内容，只需要材料存在且页码合法。
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)

# (rule_id, metadata.scenario, facts, 期望 label, 期望 applicability, 说明)
CASES = [
    ("R059", {"is_practice_box": True}, {"box_is_blue": True, "front_hollow_circle": True},
     "ambiguous", "applicable", "蓝盒有圆：同级冲突，不得任选一边"),
    ("R059", {"is_practice_box": True}, {"box_is_blue": True, "front_hollow_circle": False},
     "ambiguous", "applicable", "蓝盒无圆：同样冲突，不得判通过"),
    ("R059", {"is_practice_box": True}, {"box_is_blue": False, "front_hollow_circle": True},
     "pass", "applicable", "非蓝有圆：不依赖缺口的通过分支"),
    ("R059", {"is_practice_box": True}, {"box_is_blue": False, "front_hollow_circle": False},
     "reject", "applicable", "非蓝缺圆：不依赖缺口的拒绝分支"),
    ("R059", {"is_practice_box": True}, {"box_is_blue": None, "front_hollow_circle": True},
     "ambiguous", "applicable", "颜色不可辨：规则内证据不足"),
    ("R059", {"is_practice_box": False}, {"box_is_blue": True, "front_hollow_circle": False},
     "pass", "not_applicable", "明确非练习盒：不适用统一 pass"),
    ("R059", {}, {"box_is_blue": True, "front_hollow_circle": True},
     "ambiguous", "unknown", "练习盒身份未知：applicability=unknown"),
    ("R060", {"is_practice_box": True}, {"outer_model_visible": True, "tag_model_visible": False},
     "pass", "applicable", "外包装有型号：无需依赖小尺寸许可"),
    ("R060", {"is_practice_box": True}, {"outer_model_visible": False, "tag_model_visible": True},
     "ambiguous", "applicable", "仅附签有型号：较小未定义，不得自补阈值"),
    ("R060", {"is_practice_box": True}, {"outer_model_visible": False, "tag_model_visible": False},
     "reject", "applicable", "两处都确认无型号：两分支都不满足"),
    ("R060", {"is_practice_box": True}, {"outer_model_visible": None, "tag_model_visible": True},
     "ambiguous", "applicable", "外包装状态未知：证据缺口"),
    ("R060", {"is_practice_box": False}, {"outer_model_visible": False, "tag_model_visible": False},
     "pass", "not_applicable", "明确非练习盒：不适用统一 pass"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifacts", required=True)
    ap.add_argument("--out", default="", help="可选：把预测 JSONL 另存到该路径")
    a = ap.parse_args()

    work = pathlib.Path(tempfile.mkdtemp(prefix="o2-r5960-"))
    (work / "m.png").write_bytes(PNG)

    inputs, facts = [], []
    for i, (rid, scen, f, _label, _app, note) in enumerate(CASES):
        uid = f"u5960{i:02d}"
        inputs.append({
            "audit_unit_id": uid, "sample_id": note, "rule_id": rid, "rule_version": "3.0",
            "review_date": "2029-07-12", "metadata": {"scenario": scen},
            "materials": [{"material_id": "m1", "page_index": 1, "role": "package_photos",
                           "relative_path": "m.png", "media_type": "image/png"}],
        })
        facts.append({"audit_unit_id": uid, "facts": f,
                      "evidence": [{"material_id": "m1", "page_index": 1, "fact": note}]})

    (work / "inputs.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in inputs), encoding="utf-8")
    (work / "facts.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in facts), encoding="utf-8")

    out = work / "pred.jsonl"
    proc = subprocess.run(
        [sys.executable, "-B", str(ROOT / "policy" / "app.py"), "infer",
         "--input", str(work / "inputs.jsonl"), "--artifacts", str(pathlib.Path(a.artifacts).resolve()),
         "--facts", str(work / "facts.jsonl"), "--out", str(out)],
        cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stderr or proc.stdout)
        return 1

    pred = {r["audit_unit_id"]: r for r in map(json.loads, out.read_text(encoding="utf-8").splitlines())}
    ok = 0
    for i, (rid, _scen, _f, label, app, note) in enumerate(CASES):
        p = pred[f"u5960{i:02d}"]
        good = p["label"] == label and p["applicability"] == app
        ok += good
        print(("✓" if good else "✗"), rid, note,
              "| 期望", label, app, "| 实际", p["label"], p["applicability"], p.get("reason_code"))

    print(f"\nR059/R060 分支验证 {ok}/{len(CASES)}")
    if a.out:
        pathlib.Path(a.out).write_text(out.read_text(encoding="utf-8"), encoding="utf-8")
        print("预测 ->", a.out)
    return 0 if ok == len(CASES) else 1


if __name__ == "__main__":
    raise SystemExit(main())