# -*- coding: utf-8 -*-
"""契约自检：L-FUNC-01 ~ L-FUNC-16（每项 0.5 分）。

每一项都真的跑 `plugins/evaluate_cli.py`，喂构造好的输入，比对官方判据里的期望值。
结果写到 output/lfunc_report.json，并在构建任务页显示 16/16。

    python3 -B tools/lfunc_check.py           # 全跑
    python3 -B tools/lfunc_check.py --json    # 只输出 JSON

公开集只做输入素材：64 个任务 + 64 条公开参考，正文里不写正式隐藏集真值。
"""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集"
INPUTS = DEV / "inputs" / "audit_inputs.jsonl"
REFS = DEV / "reference_predictions.jsonl"
ASSETS = DEV / "inputs" / "assets"
OUT = ROOT / "output" / "lfunc_report.json"

QUALITY = "o2.quality"
EVIDENCE = "o2.evidence"


def read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def run_cli(workdir, outputs, references=REFS, plugin=QUALITY, extra=None, cli_dir=None):
    """跑一次 evaluate_cli，返回解析后的报告 dict。"""
    out = Path(workdir) / ("report_%d.json" % (int(time.time() * 1000) % 100000))
    cli_dir = Path(cli_dir) if cli_dir else ROOT / "plugins"
    cmd = [sys.executable, "-B", str(cli_dir / "evaluate_cli.py"),
           "--plugin", plugin, "--inputs", str(INPUTS),
           "--outputs", str(outputs), "--references", str(references),
           "--assets-root", str(ASSETS),
           "--policy-bundle", str(ROOT / "artifacts" / "engine" / "policy.json"),
           "--ocr", "off", "--out", str(out)]
    if extra:
        cmd += extra
    proc = subprocess.run(cmd, cwd=str(cli_dir), capture_output=True, text=True, timeout=600)
    if not out.is_file():
        raise RuntimeError("评测没出报告：%s" % (proc.stderr or proc.stdout)[-500:])
    return json.loads(out.read_text(encoding="utf-8"))


def plugin_report(report, pid):
    return ((report.get("plugins") or {}).get(pid) or {}).get("report") or {}


def metrics(report, pid=QUALITY):
    return plugin_report(report, pid).get("metrics") or {}


def copies(rows, **patch):
    return [dict(row, **patch) for row in rows]


class Checker:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lfunc_"))
        self.results = []
        self.refs = read_jsonl(REFS)

    def record(self, cid, title, expect, got, ok, note=""):
        self.results.append({"id": cid, "title": title, "expect": expect,
                             "got": got, "ok": bool(ok), "note": note})

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        passed = sum(1 for r in self.results if r["ok"])
        payload = {"ok": passed == len(self.results), "passed": passed,
                   "total": len(self.results),
                   "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "checks": self.results}
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    # ---------- 01 常规指标 ----------
    def check01(self):
        rows = self.refs[:10]
        decisive = [r for r in rows if r.get("label") in ("pass", "reject")]
        ambiguous_truth = [r for r in rows if r.get("label") == "ambiguous"]
        outs = []
        for r in decisive[:5]:
            outs.append(dict(r))
        wrong = decisive[5]
        flipped = "reject" if wrong["label"] == "pass" else "pass"
        outs.append(dict(wrong, label=flipped))
        if ambiguous_truth:
            outs.append(dict(ambiguous_truth[0], label="ambiguous", applicability="applicable"))
        for r in decisive[6:9]:
            outs.append(dict(r, label="ambiguous", applicability="applicable"))
        path = self.tmp / "lf01.jsonl"
        refs = self.tmp / "lf01_refs.jsonl"
        write_jsonl(path, outs)
        write_jsonl(refs, rows)
        got = metrics(run_cli(self.tmp, path, references=refs))
        c = got.get("counts") or {}
        ok = (abs(got.get("accuracy", -1) - 0.6) < 1e-9
              and abs(got.get("machine_review_rate", -1) - 0.6) < 1e-9
              and abs((got.get("machine_accuracy") or -1) - 5 / 6) < 1e-9
              and c.get("all") == 10 and c.get("correct") == 6)
        self.record("L-FUNC-01", "常规指标",
                    "accuracy=0.6 / machine_review_rate=0.6 / machine_accuracy=5/6",
                    {k: got.get(k) for k in ("accuracy", "machine_review_rate", "machine_accuracy")},
                    ok, "10 个单元：5 条判对 + 1 条判反 + 1 条真值该 ambiguous 的判对 + 3 条脱手机审")

    # ---------- 02 全不确定输出 ----------
    def check02(self):
        outs = copies(self.refs, label="ambiguous", applicability="applicable",
                      reason_code="model_review")
        path = self.tmp / "lf02.jsonl"
        write_jsonl(path, outs)
        got = metrics(run_cli(self.tmp, path))
        c = got.get("counts") or {}
        ok = (c.get("all") == 64 and c.get("correct") == 12 and c.get("invalid") == 0
              and abs(got.get("accuracy", -1) - 0.1875) < 1e-12
              and got.get("machine_review_rate") == 0
              and got.get("machine_accuracy") is None
              and got.get("correct_decisive_coverage") == 0
              and abs((got.get("quality") or -1) - 0.13125) < 1e-12)
        self.record("L-FUNC-02", "全不确定输出",
                    "all=64 correct=12 invalid=0 accuracy=0.1875 machine_review_rate=0 "
                    "machine_accuracy=null U=0 quality=0.13125",
                    {"all": c.get("all"), "correct": c.get("correct"), "invalid": c.get("invalid"),
                     "accuracy": got.get("accuracy"), "machine_review_rate": got.get("machine_review_rate"),
                     "machine_accuracy": got.get("machine_accuracy"),
                     "correct_decisive_coverage": got.get("correct_decisive_coverage"),
                     "quality": got.get("quality")}, ok)

    # ---------- 03 全缺失 ----------
    def check03(self):
        path = self.tmp / "lf03.jsonl"
        write_jsonl(path, [])
        got = metrics(run_cli(self.tmp, path))
        c = got.get("counts") or {}
        ok = (c.get("all") == 64 and c.get("missing") == 64
              and got.get("accuracy") == 0 and got.get("machine_review_rate") == 0
              and got.get("machine_accuracy") is None)
        self.record("L-FUNC-03", "全缺失", "all 不变、accuracy=0、machine_review_rate=0",
                    {"all": c.get("all"), "missing": c.get("missing"),
                     "accuracy": got.get("accuracy"),
                     "machine_review_rate": got.get("machine_review_rate")}, ok)

    # ---------- 04 重复输出 ----------
    def check04(self):
        unit = self.refs[0]
        dup = dict(unit)
        flipped = dict(unit, label="reject" if unit["label"] != "reject" else "pass")
        path = self.tmp / "lf04.jsonl"
        refs = self.tmp / "lf04_refs.jsonl"
        write_jsonl(path, [unit, dup, flipped])
        write_jsonl(refs, [unit])
        got = metrics(run_cli(self.tmp, path, references=refs))
        c = got.get("counts") or {}
        ok = (c.get("invalid") == 1 and c.get("all") == 1 and c.get("correct") == 0)
        self.record("L-FUNC-04", "重复输出", "该单元 invalid、不挑最佳结果",
                    {"invalid": c.get("invalid"), "all": c.get("all"), "correct": c.get("correct")},
                    ok, "同一单元三条（含两条合法但结论相反）：整单元作废，不选最好那条")

    # ---------- 05 执行错误 ----------
    def check05(self):
        rows = copies(self.refs[:4], execution_status="completed")
        rows[0] = dict(rows[0], execution_status="error", label=None, applicability=None,
                       error_code="execution_failed", reason_code="execution_error",
                       reason="执行阶段失败，没有结论")
        path = self.tmp / "lf05.jsonl"
        refs = self.tmp / "lf05_refs.jsonl"
        write_jsonl(path, rows)
        write_jsonl(refs, self.refs[:4])
        got = metrics(run_cli(self.tmp, path, references=refs))
        c = got.get("counts") or {}
        ok = (c.get("error") == 1 and c.get("all") == 4 and c.get("correct") == 3
              and abs((got.get("machine_review_rate") or -1) - 0.75) < 1e-9)
        self.record("L-FUNC-05", "执行错误", "不计入正确或机审分子，仍保留在 all",
                    {"error": c.get("error"), "all": c.get("all"), "correct": c.get("correct"),
                     "machine_review_rate": got.get("machine_review_rate")}, ok)

    # ---------- 06 非法标签 ----------
    def check06(self):
        rows = copies(self.refs[:4])
        rows[0] = dict(rows[0], label="maybe")
        path = self.tmp / "lf06.jsonl"
        refs = self.tmp / "lf06_refs.jsonl"
        write_jsonl(path, rows)
        write_jsonl(refs, self.refs[:4])
        got = metrics(run_cli(self.tmp, path, references=refs))
        c = got.get("counts") or {}
        ok = (c.get("invalid") == 1 and c.get("all") == 4 and c.get("correct") == 3)
        self.record("L-FUNC-06", "非法标签", "invalid=1、all 不变",
                    {"invalid": c.get("invalid"), "all": c.get("all"), "correct": c.get("correct")}, ok)

    # ---------- 07 错规则版本 ----------
    def check07(self):
        rows = copies(self.refs[:4])
        rows[0] = dict(rows[0], rule_version="9.9")
        path = self.tmp / "lf07.jsonl"
        refs = self.tmp / "lf07_refs.jsonl"
        write_jsonl(path, rows)
        write_jsonl(refs, self.refs[:4])
        got = metrics(run_cli(self.tmp, path, references=refs))
        c = got.get("counts") or {}
        ok = (c.get("invalid") == 1 and c.get("all") == 4)
        self.record("L-FUNC-07", "错规则版本", "该单元 invalid",
                    {"invalid": c.get("invalid"), "all": c.get("all")}, ok)

    # ---------- 08 额外单元 ----------
    def check08(self):
        extra = dict(self.refs[0], audit_unit_id="u" + "0" * 31)
        path = self.tmp / "lf08.jsonl"
        refs = self.tmp / "lf08_refs.jsonl"
        write_jsonl(path, copies(self.refs[:4]) + [extra])
        write_jsonl(refs, self.refs[:4])
        got = metrics(run_cli(self.tmp, path, references=refs))
        c = got.get("counts") or {}
        ok = (c.get("extraneous") == 1 and c.get("all") == 4)
        self.record("L-FUNC-08", "额外单元", "额外项单列、不扩大分母",
                    {"extraneous": c.get("extraneous"), "all": c.get("all")}, ok)

    # ---------- 09 空集合 ----------
    def check09(self):
        empty = self.tmp / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        got = metrics(run_cli(self.tmp, empty, references=empty))
        counts = got.get("counts") or {}
        ok = (counts.get("all") == 0 and got.get("accuracy") is None
              and got.get("machine_review_rate") is None)
        self.record("L-FUNC-09", "空集合", "两核心指标为 null/N/A，不填 0 或 1",
                    {"all": counts.get("all"), "accuracy": got.get("accuracy"),
                     "machine_review_rate": got.get("machine_review_rate")}, ok)

    # ---------- 10 合法证据引用 ----------
    def check10(self):
        path = self.tmp / "lf10.jsonl"
        write_jsonl(path, copies(self.refs, reason_code="evidenced"))
        got = metrics(run_cli(self.tmp, path, plugin=EVIDENCE), EVIDENCE)
        ok = (abs(got.get("reference_validity_rate", -1) - 1.0) < 1e-9
              and got.get("reference_invalid_count") == 0
              and got.get("verification_coverage") == 0        # 关了 OCR：内容核验单独一列，不混进引用核验
              and got.get("grounded_rate") is None)
        self.record("L-FUNC-10", "合法证据引用", "引用全部可回查；内容核验与引用核验分开两列",
                    {"reference_validity_rate": got.get("reference_validity_rate"),
                     "reference_invalid_count": got.get("reference_invalid_count"),
                     "verification_coverage": got.get("verification_coverage"),
                     "grounded_rate": got.get("grounded_rate")}, ok,
                    "引用核验 100% 通过，但内容核验是 0 覆盖 —— 两个指标独立，不能拿引用通过冒充结论有据")

    # ---------- 11 无效证据引用 ----------
    def check11(self):
        rows = []
        for i, ref in enumerate(self.refs):
            ev = list(ref.get("evidence") or [])
            if i == 0 and ev:
                bad_material = dict(ev[0], material_id="m" + "0" * 31)
                bad_box = dict(ev[0], page_index=99, bbox=[0.4, 0.4, 0.2, 0.2])
                ev = [bad_material, bad_box]
            rows.append(dict(ref, reason_code="invalid_ref", evidence=ev))
        path = self.tmp / "lf11.jsonl"
        write_jsonl(path, rows)
        got = metrics(run_cli(self.tmp, path, plugin=EVIDENCE), EVIDENCE)
        ok = (got.get("material_missing_count") == 1
              and got.get("page_out_of_range_count") == 1
              and got.get("reference_invalid_count") == 2
              and got.get("invalid_material_path_count") == 0)
        self.record("L-FUNC-11", "无效证据引用", "分别报「不存在」和「坐标/页错误」，不静默修正",
                    {"material_missing_count": got.get("material_missing_count"),
                     "page_out_of_range_count": got.get("page_out_of_range_count"),
                     "reference_invalid_count": got.get("reference_invalid_count")}, ok)

    # ---------- 12 内容不支持 ----------
    def check12(self):
        rows = [dict(r, reason_code="exists_only",
                     evidence=[dict(e, fact="型号：ZZZ-999") for e in (r.get("evidence") or [])])
                for r in self.refs]
        path = self.tmp / "lf12.jsonl"
        write_jsonl(path, rows)
        got = metrics(run_cli(self.tmp, path, plugin=EVIDENCE), EVIDENCE)
        ok = (abs(got.get("reference_validity_rate", -1) - 1.0) < 1e-9  # 文件都存在、引用都合法
              and got.get("grounded_rate") is None                    # 但读不出内容时不报 grounded=true
              and got.get("grounded_claim_without_verification") == 0
              and got.get("content_verified_count") == 0)
        self.record("L-FUNC-12", "内容不支持", "不能仅因文件存在就报 grounded=true",
                    {"reference_validity_rate": got.get("reference_validity_rate"),
                     "grounded_rate": got.get("grounded_rate"),
                     "content_verified_count": got.get("content_verified_count"),
                     "grounded_claim_without_verification": got.get("grounded_claim_without_verification")},
                    ok, "文件全在、引用全合法，但内容读不出：报 unverifiable，不报 grounded")

    # ---------- 13/14/15 插件异常：临时插件目录 ----------
    def _plugin_tree(self, name, extra_plugins):
        tree = self.tmp / name
        if tree.exists():
            return tree
        shutil.copytree(ROOT / "plugins", tree,
                        ignore=shutil.ignore_patterns("tests", "*.pyc", "__pycache__"))
        for pid, (manifest, source) in extra_plugins.items():
            folder = tree / pid
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                                  encoding="utf-8")
            (folder / (manifest["module"] + ".py")).write_text(source, encoding="utf-8")
        return tree

    def check13(self):
        crash_manifest = {"plugin_id": "t.crash", "plugin_version": "1.0.0",
                          "input_schema_version": "1.3.1", "module": "crash_plugin",
                          "function": "evaluate", "summary": "自检用：调用即抛异常",
                          "reads": []}
        tree = self._plugin_tree("lv13", {"t.crash": (crash_manifest, "def evaluate(*a, **kw):\n"
                                                                  "    raise RuntimeError('自检故意崩溃')\n")})
        path = self.tmp / "lf13.jsonl"
        write_jsonl(path, copies(self.refs))
        report = run_cli(self.tmp, path, plugin="all", cli_dir=tree)
        crash = plugin_report(report, "t.crash")
        meta = (report.get("plugins") or {}).get("t.crash", {}).get("meta") or {}
        good = metrics(report)
        ok = (meta.get("error_code") == "plugin_failed"
              and crash.get("errors")
              and good.get("counts", {}).get("all") == 64
              and good.get("accuracy") == 1.0)
        self.record("L-FUNC-13", "插件崩溃", "框架记评估异常、原结论不改、健康插件继续",
                    {"error_code": meta.get("error_code"), "errors": len(crash.get("errors") or []),
                     "quality_accuracy": good.get("accuracy")}, ok,
                    "同一轮里 o2.quality 照常算出 64/64，崩溃只影响它自己那一格")

    def check14(self):
        slow_manifest = {"plugin_id": "t.slow", "plugin_version": "1.0.0",
                         "input_schema_version": "1.3.1", "module": "slow_plugin",
                         "function": "evaluate", "summary": "自检用：故意超时",
                         "timeout_seconds": 0.5, "reads": []}
        src = ("import time\n"
               "def evaluate(*a, **kw):\n"
               "    time.sleep(3)\n"
               "    return {'plugin_id': 't.slow', 'plugin_version': '1.0.0',\n"
               "            'input_schema_version': '1.3.1', 'metrics': {'label': 'pass'},\n"
               "            'diagnostics': {}, 'errors': []}\n")
        tree = self._plugin_tree("lv14", {"t.slow": (slow_manifest, src)})
        path = self.tmp / "lf14.jsonl"
        write_jsonl(path, copies(self.refs))
        started = time.time()
        report = run_cli(self.tmp, path, plugin="all", cli_dir=tree)
        elapsed = time.time() - started
        meta = (report.get("plugins") or {}).get("t.slow", {}).get("meta") or {}
        slow = plugin_report(report, "t.slow")
        good = metrics(report)
        ok = (meta.get("error_code") == "plugin_timeout"
              and (meta.get("duration_ms") or 0) < 2500
              and not (slow.get("metrics") or {}).get("label")      # 没伪造业务标签
              and good.get("counts", {}).get("all") == 64
              and elapsed < 15)
        self.record("L-FUNC-14", "插件超时", "记 plugin_timeout、不卡死、不伪造标签",
                    {"error_code": meta.get("error_code"),
                     "duration_ms": meta.get("duration_ms"),
                     "slow_metrics": slow.get("metrics"),
                     "wall_s": round(elapsed, 2)}, ok,
                    "超时被 0.5s 掐断，报告照出，整轮没有卡在 sleep(3) 上")

    def check15(self):
        path = self.tmp / "lf15.jsonl"
        write_jsonl(path, copies(self.refs, reason_code="disabled_case"))
        base = run_cli(self.tmp, path)
        off = run_cli(self.tmp, path, plugin="all", extra=["--disable", EVIDENCE])
        meta = (off.get("plugins") or {}).get(EVIDENCE, {}).get("meta") or {}
        inv = int(meta.get("invocations") or 0)
        good = metrics(off)
        base_good = metrics(base)
        ok = (inv == 0 and good.get("accuracy") == base_good.get("accuracy")
              and good.get("counts", {}).get("all") == 64)
        self.record("L-FUNC-15", "插件禁用", "调用次数=0、其他插件不受影响",
                    {"evidence_invocations": inv,
                     "quality_accuracy": good.get("accuracy"),
                     "baseline_accuracy": base_good.get("accuracy")}, ok)

    # ---------- 16 版本比较 ----------
    def check16(self):
        rows = copies(self.refs)
        a, b = rows[0], rows[1]
        cur = [dict(r) for r in rows]
        cur[0] = dict(a, label=a["label"])                       # 与基线同错 -> 不变
        baseline = [dict(r) for r in rows]
        baseline[0] = dict(a, label="reject" if a["label"] != "reject" else "pass")
        baseline[1] = dict(b)                                     # 基线对、现在对 -> 不变
        cur[1] = dict(b, label="reject" if b["label"] != "reject" else "pass")  # 新增错误
        cur_path = self.tmp / "lf16_cur.jsonl"
        base_path = self.tmp / "lf16_base.jsonl"
        write_jsonl(cur_path, cur)
        write_jsonl(base_path, baseline)
        report = run_cli(self.tmp, cur_path, extra=["--compare", str(base_path)])
        comp = report.get("comparison") or {}
        counts = comp.get("counts") or {}
        groups = comp.get("groups") or {}
        keys_ok = all("@" in key for key in groups)      # 逐规则版本分开算，不混
        ok = (counts.get("fixed") == 1 and counts.get("new_error") == 1
              and counts.get("unchanged") == 62 and keys_ok
              and counts.get("fixed") + counts.get("new_error") + counts.get("unchanged")
              + counts.get("changed_still_wrong", 0) + counts.get("missing_in_baseline", 0) == 64)
        self.record("L-FUNC-16", "版本比较", "修复/新增错误/未变化三集合与标准一致，规则版本不混算",
                    {"counts": counts, "groups_keyed_by_rule_version": keys_ok}, ok,
                    "三集合相加正好 64，分组键都是 规则@版本")

    def run(self):
        for cid in ("check01", "check02", "check03", "check04", "check05", "check06",
                    "check07", "check08", "check09", "check10", "check11", "check12",
                    "check13", "check14", "check15", "check16"):
            try:
                getattr(self, cid)()
            except Exception as error:
                self.record(cid.replace("check", "L-FUNC-"), "执行失败", "无异常",
                            {"error": str(error)[:400]}, False)
        return self.close()


def main():
    ap = argparse.ArgumentParser(description="跑 L-FUNC-01~16 契约自检")
    ap.add_argument("--json", action="store_true", help="只打印 JSON")
    args = ap.parse_args()
    payload = Checker().run()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload["ok"] else 1
    for item in payload["checks"]:
        mark = "PASS" if item["ok"] else "FAIL"
        print("%s %-10s %-8s %s" % (mark, item["id"], item["title"], item["expect"]))
        if not item["ok"]:
            print("      got: %s" % json.dumps(item["got"], ensure_ascii=False))
    print("\n%d/%d 通过 · 报告 %s" % (payload["passed"], payload["total"], OUT))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
