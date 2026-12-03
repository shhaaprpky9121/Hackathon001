# -*- coding: utf-8 -*-
"""把 evaluate_cli.py 生成的四份真实报告压成网页可读取的 report_data.js。

四种开关组合各跑一次，页面按当前开关显示对应那份报告：
  full / no_evidence / no_quality / none
数据来自真实插件进程，不是浏览器里自己算的。
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = ROOT / "output"

FILES = {
    "full": "plugin_report_full.json",
    "no_evidence": "plugin_report_no_evidence.json",
    "no_quality": "plugin_report_no_quality.json",
    "none": "plugin_report_none.json",
}


def slim(report):
    return {
        "readonly_ok": report.get("inputs", {}).get("readonly_ok"),
        "counts": report.get("inputs", {}).get("counts", {}),
        "summary": {
            pid: {
                "plugin_id": report.get("plugins", {})
                                     .get(pid, {})
                                     .get("report", {})
                                     .get("plugin_id"),
                "metrics": item.get("metrics", {}),
                "errors": item.get("errors", []),
            }
            for pid, item in report.get("summary", {}).items()
        },
        "disabled": report.get("disabled", {}),
    }


def main():
    data = {key: slim(json.loads((OUT / name).read_text(encoding="utf-8")))
            for key, name in FILES.items()}
    data["_note"] = ("由 plugins/evaluate_cli.py 在隔离进程中生成；"
                     "“运行评估”按当前开关展示对应报告，不在浏览器内重新计算。")
    js = "window.EVAL_REPORTS = " + json.dumps(data, ensure_ascii=False) + ";\n"
    (HERE / "report_data.js").write_text(js, encoding="utf-8")
    print("已生成", HERE / "report_data.js")


if __name__ == "__main__":
    main()
