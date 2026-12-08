# -*- coding: utf-8 -*-
"""把真实评估报告压成网页可读的 report_data.js（index11 前端用）。

四种插件开关组合各跑一次 plugins/evaluate_cli.py（真进程、真插件），
评测对象是本引擎的真实跑测结果（output/runs/ 里最新一轮），不是官方参考答案。

    python3 产品审核台/gen_report_data.py

输出：仓库根 report_data.js（index11.html 与它同目录）
"""
import argparse
import json
import pathlib
import subprocess
import sys
import tempfile
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUG = ROOT / "plugins" / "evaluate_cli.py"
DATA = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集"
RUNS = ROOT / "output" / "runs"

INPUTS = DATA / "inputs" / "audit_inputs.jsonl"
REFERENCES = DATA / "references" / "audit_gold.jsonl"
ASSETS = DATA / "inputs"

# --disable 收的是 REGISTRY 里的短名（quality / evidence），不是 o2.* 全名
CONFIGS = {
    "full": [],
    "no_evidence": ["--disable", "evidence"],
    "no_quality": ["--disable", "quality"],
    "none": ["--disable", "quality,evidence"],
}

PLUGIN_IDS = {"quality": "o2.quality", "evidence": "o2.evidence"}


def newest_run():
    """本引擎最新一轮公开集预测；找不到才回退官方参考（并在页面如实标注）。

    只认跑满整个批次的文件：调试留下的局部跑测（gaps 之类）单元数不够，不能当评测依据。
    """
    cands = [p for p in RUNS.glob("公开集64单元_*.jsonl") if "评分" not in p.name]
    cands.sort(key=lambda x: x.stat().st_mtime, reverse=True)
    want = len([line for line in open(INPUTS, encoding="utf-8") if line.strip()])
    p = None
    for cand in cands:
        rows = [line for line in open(cand, encoding="utf-8") if line.strip()]
        if len(rows) == want:
            p = cand
            break
    if p is None:
        return DATA / "reference_predictions.jsonl", "官方参考预测（未找到本引擎跑测）"
    when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    return p, f"本引擎真实跑测 · {p.name} · {when}"


def run(disable, outputs, out_path):
    cmd = [sys.executable, "-B", str(PLUG), "--plugin", "all",
           "--inputs", str(INPUTS), "--outputs", str(outputs),
           "--references", str(REFERENCES), "--assets-root", str(ASSETS),
           "--out", str(out_path)]
    cmd += disable
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit("评估失败：\n" + (proc.stderr or proc.stdout))
    return json.loads(pathlib.Path(out_path).read_text(encoding="utf-8"))


def slim(rep):
    summary = {}
    for short, item in (rep.get("summary") or {}).items():
        pid = PLUGIN_IDS.get(short, short)
        summary[pid] = {"plugin_id": pid,
                        "plugin_version": (rep.get("plugins", {}).get(short, {})
                                           .get("report", {}).get("plugin_version")),
                        "metrics": item.get("metrics", {})}
    meta = (rep.get("plugins") or {})
    readonly = all((meta.get(k, {}).get("meta") or {}).get("readonly_ok", True) for k in meta)
    return {
        "readonly_ok": readonly,
        "counts": (rep.get("inputs") or {}).get("counts", {}),
        "registry": {"discovered": {pid: summary[pid] for pid in summary}, "broken": []},
        "summary": summary,
        "disabled": rep.get("disabled") or {},
        "generated_at": rep.get("generated_at"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs", default="", help="可选：指定评测对象 JSONL")
    a = ap.parse_args()

    outputs, source = (pathlib.Path(a.outputs), a.outputs) if a.outputs else newest_run()

    data, reports = {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        for key, disable in CONFIGS.items():
            rep = run(disable, outputs, pathlib.Path(tmp) / (key + ".json"))
            reports[key] = rep
            data[key] = slim(rep)

    data["_note"] = ("报告由 plugins/evaluate_cli.py 在独立进程中生成；"
                     "页面按当前开关展示对应那份，不在浏览器里重新计算。")
    data["_source"] = {"outputs": outputs.name, "label": source,
                       "references": REFERENCES.name}

    text = "window.EVAL_REPORTS = " + json.dumps(data, ensure_ascii=False) + ";\n"
    for target in (ROOT / "report_data.js",):
        target.write_text(text, encoding="utf-8")

    q = (data["full"]["summary"].get("o2.quality") or {}).get("metrics") or {}
    print("评测对象：", source)
    print("A = %.4f  U = %.4f  Q = %.4f  正确 %s/%s" % (
        q.get("accuracy", 0), q.get("correct_decisive_coverage", 0), q.get("quality", 0),
        (q.get("counts") or {}).get("correct"), (q.get("counts") or {}).get("all")))
    print("已写入 report_data.js")


if __name__ == "__main__":
    main()