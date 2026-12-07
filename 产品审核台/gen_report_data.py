# -*- coding: utf-8 -*-
"""把真实评估报告压成网页可读的 report_data.js。

四种开关组合各跑一次 plugins/evaluate_cli.py（真进程、真插件），
并附带一次版本比较（基线 = 上一版预测产物）。

    python3 产品审核台/gen_report_data.py

数据源默认用 output/runs 里的真实跑测结果；换数据改下面的常量或用环境变量覆盖：
    O2_OUTPUTS=<预测 jsonl>  O2_BASELINE=<基线 jsonl>  python3 产品审核台/gen_report_data.py
"""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PLUG = ROOT / "plugins" / "evaluate_cli.py"
DATA = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集"

INPUTS = DATA / "inputs" / "audit_inputs.jsonl"
REFS = DATA / "references" / "audit_gold.jsonl"
ASSETS = DATA / "inputs"

# 真实推理输出（不是官方参考答案，否则永远是满分）
OUTPUTS = Path(os.environ.get(
    "O2_OUTPUTS", ROOT / "output" / "runs" / "公开集64单元_deepseek-flash_预测.jsonl"))
# 版本比较的基线：上一版产物（无密钥回放轮）
BASELINE = Path(os.environ.get(
    "O2_BASELINE", ROOT / "output" / "runs" / "公开集64单元_无密钥回放_预测.jsonl"))

CONFIGS = {
    "full": [],
    "no_evidence": ["--disable", "o2.evidence"],
    "no_quality": ["--disable", "o2.quality"],
    "none": ["--disable", "o2.quality,o2.evidence"],
}


def run(disable, out_path):
    cmd = [sys.executable, str(PLUG), "--plugin", "all",
           "--inputs", str(INPUTS), "--outputs", str(OUTPUTS),
           "--references", str(REFS), "--assets-root", str(ASSETS),
           "--out", str(out_path)]
    if BASELINE.is_file():
        cmd += ["--compare", str(BASELINE)]
    cmd += disable
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("评估失败：\n" + (r.stderr or r.stdout))
    return json.loads(Path(out_path).read_text(encoding="utf-8"))


def slim(rep):
    """压成前端要的形状：summary 用 quality / evidence 短键。"""
    discovered = (rep.get("registry") or {}).get("discovered") or {}
    summary = rep.get("summary") or {}

    def pick(short, full):
        item = summary.get(full)
        if not item:
            return None
        return {"plugin_id": (discovered.get(full) or {}).get("plugin_id", full),
                "metrics": item.get("metrics", {}),
                "errors": item.get("errors", [])}

    # comparison 可能在顶层（--plugin all）或 summary 里（单插件）
    cmp_obj = rep.get("comparison") or summary.get("comparison") or {}
    return {
        "readonly_ok": (rep.get("inputs") or {}).get("readonly_ok"),
        "counts": (rep.get("inputs") or {}).get("counts", {}),
        "disabled": rep.get("disabled", {}),
        "summary": {"quality": pick("quality", "o2.quality"),
                    "evidence": pick("evidence", "o2.evidence")},
        "comparison": {
            "available": bool(cmp_obj.get("available")),
            "counts": cmp_obj.get("counts", {}),
            "groups": cmp_obj.get("groups", {}),
            "baseline_file": BASELINE.name if BASELINE.is_file() else None,
        },
    }


def main():
    tmp = HERE / ".report_tmp.json"
    out = {}
    for name, disable in CONFIGS.items():
        out[name] = slim(run(disable, tmp))
        print("%-12s ok" % name)
    tmp.unlink(missing_ok=True)

    out["_note"] = "outputs=%s　baseline=%s" % (OUTPUTS.name, BASELINE.name)
    js = "window.EVAL_REPORTS = " + json.dumps(out, ensure_ascii=False, indent=1) + ";\n"
    dest = HERE / "report_data.js"
    dest.write_text(js, encoding="utf-8")
    print("written", dest, len(js), "bytes")


if __name__ == "__main__":
    main()
