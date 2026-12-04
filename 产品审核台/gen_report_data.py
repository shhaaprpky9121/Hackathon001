# -*- coding: utf-8 -*-
"""把真实评估报告压成网页可读的 report_data.js。

四种开关组合各跑一次 plugins/evaluate_cli.py（真进程、真插件），
并附带一次版本比较（基线 = 公开参考输出）。

    python3 产品审核台/gen_report_data.py
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PLUG = ROOT / "plugins" / "evaluate_cli.py"
DATA = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集"

INPUTS = DATA / "inputs" / "audit_inputs.jsonl"
OUTPUTS = DATA / "reference_predictions.jsonl"
REFS = DATA / "references" / "audit_gold.jsonl"
ASSETS = DATA / "inputs"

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
           "--compare", str(OUTPUTS), "--out", str(out_path)]
    cmd += disable
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("评估失败：\n" + (r.stderr or r.stdout))
    return json.loads(Path(out_path).read_text(encoding="utf-8"))


def slim(rep):
    discovered = (rep.get("registry") or {}).get("discovered") or {}

    def pick(pid, item):
        if not item:
            return None
        return {"plugin_id": (discovered.get(pid) or {}).get("plugin_id", pid),
                "metrics": item.get("metrics", {}),
                "errors": item.get("errors", [])}

    return {
        "readonly_ok": rep.get("inputs", {}).get("readonly_ok"),
        "counts": rep.get("inputs", {}).get("counts", {}),
        "registry": rep.get("registry", {}),
        "summary": {pid: pick(pid, item)
                    for pid, item in rep.get("summary", {}).items()},
        "disabled": rep.get("disabled", {}),
        "comparison": rep.get("comparison"),
    }


def main():
    data = {}
    with tempfile.TemporaryDirectory() as tmp:
        for key, disable in CONFIGS.items():
            data[key] = slim(run(disable, Path(tmp) / (key + ".json")))
    data["_note"] = ("报告由 plugins/evaluate_cli.py 在独立进程中生成；"
                     "页面按当前开关展示对应那份，不在浏览器里重新计算。")
    (HERE / "report_data.js").write_text(
        "window.EVAL_REPORTS = " + json.dumps(data, ensure_ascii=False) + ";\n",
        encoding="utf-8")
    print("已生成", HERE / "report_data.js")
    print("插件：", ", ".join(data["full"]["registry"].get("discovered", {})))


if __name__ == "__main__":
    main()
