#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
隔离行为测试（L-FUNC-13 ~ 15、L-STRUCT-01 ~ 04）。

验证的是「框架」而不是「插件」：
  - 插件崩溃 → 记 plugin_failed，审核结果不变，其他插件照常出报告
  - 插件超时 → 记 plugin_timeout，不卡死、不伪造业务标签
  - 插件禁用 → 0 次调用，其他插件仍有报告
  - 输入只读 → 运行前后哈希一致；插件篡改输入会被判违规
  - 版本进入报告 → plugin_id / version / schema_version 与 manifest 一致

    python3 plugins/tests/test_isolation.py
"""
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(HERE)
ROOT = os.path.dirname(PLUGINS)
sys.path.insert(0, PLUGINS)

import runner  # noqa: E402

_passed, _failed = [], []


def check(name, cond, detail=""):
    (_passed if cond else _failed).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"   ← {detail}"))


def unit(uid="u1"):
    task = {
        "audit_unit_id": uid, "sample_id": "s" + uid, "rule_id": "R001",
        "rule_version": "3.0", "review_date": "2026-12-01", "metadata": {},
        "materials": [],
    }
    ref = {"audit_unit_id": uid, "rule_id": "R001", "rule_version": "3.0",
           "label": "pass", "applicability": "applicable"}
    return [task], [ref]


def case_crash():
    print("\n[L-FUNC-13] 插件崩溃：记录异常，审核输出不改，健康插件继续")
    tasks, refs = unit()
    rep, meta = runner.run_plugin("_probe:crash", tasks, [], refs,
                                  {"schema_version": "1.3.1"}, timeout=10,
                                  extra_path=HERE)
    codes = [e.get("code") for e in rep.get("errors", [])]
    check("错误码为 plugin_failed", codes == ["plugin_failed"], codes)
    check("没有伪造业务指标", rep.get("metrics") == {}, rep.get("metrics"))

    healthy, _ = runner.run_plugin("_probe:healthy", tasks, [], refs,
                                   {"schema_version": "1.3.1"}, timeout=10,
                                   extra_path=HERE)
    check("健康插件仍能出报告", healthy.get("metrics", {}).get("accuracy") == 0.5,
          healthy.get("metrics"))


def case_timeout():
    print("\n[L-FUNC-14] 插件超时：记 plugin_timeout，不卡死")
    tasks, refs = unit()
    rep, meta = runner.run_plugin("_probe:hang", tasks, [], refs,
                                  {"schema_version": "1.3.1"}, timeout=1.0,
                                  extra_path=HERE)
    codes = [e.get("code") for e in rep.get("errors", [])]
    check("错误码为 plugin_timeout", codes == ["plugin_timeout"], codes)
    check("超时不产出业务标签", rep.get("metrics") == {}, rep.get("metrics"))


def case_readonly():
    print("\n[L-STRUCT-03] 输入只读：插件篡改输入必须被判违规")
    tasks, refs = unit()
    before = hashlib.sha256(json.dumps(refs, sort_keys=True).encode()).hexdigest()
    rep, meta = runner.run_plugin("_probe:mutate", tasks, [], refs,
                                  {"schema_version": "1.3.1"}, timeout=10,
                                  extra_path=HERE)
    after = hashlib.sha256(json.dumps(refs, sort_keys=True).encode()).hexdigest()
    codes = [e.get("code") for e in rep.get("errors", [])]
    check("篡改被记为 readonly_input_violated", "readonly_input_violated" in codes, codes)
    check("篡改后指标作废", rep.get("metrics") == {}, rep.get("metrics"))
    check("父进程侧输入哈希未变", before == after, "输入被改动")


def case_manifest():
    print("\n[L-STRUCT-02] 版本进入报告：plugin_id / version / schema_version 与 manifest 一致")
    import importlib
    import loader
    reg = loader.registry()["plugins"]
    for pid in ("o2.quality", "o2.evidence"):
        item = reg.get(pid)
        check(f"{pid}: 已注册", item is not None, str(list(reg)))
        if not item:
            continue
        man = item["manifest"]
        sys.path.insert(0, item["dir"])
        report = getattr(importlib.import_module(man["module"]), man["function"])(
            [], [], [], {"schema_version": "1.3.1"})
        check(f"{pid}: plugin_id 一致", report.get("plugin_id") == man["plugin_id"],
              report.get("plugin_id"))
        check(f"{pid}: version 一致", report.get("plugin_version") == man["plugin_version"],
              report.get("plugin_version"))
        check(f"{pid}: schema_version=1.3.1",
              report.get("input_schema_version") == "1.3.1",
              report.get("input_schema_version"))
        check(f"{pid}: metrics 是字典", isinstance(report.get("metrics"), dict),
              type(report.get("metrics")))
        check(f"{pid}: diagnostics 是数组", isinstance(report.get("diagnostics"), list),
              type(report.get("diagnostics")))
        check(f"{pid}: errors 是数组", isinstance(report.get("errors"), list),
              type(report.get("errors")))


def case_readonly_files():
    print("\n[L-STRUCT-03] 端到端：运行前后三个输入文件的 sha256 不变")
    data = os.path.join(ROOT, "O2_AI商品审核官_资料包", "03_公开开发集")
    inp = os.path.join(data, "inputs", "audit_inputs.jsonl")
    rp = os.path.join(data, "reference_predictions.jsonl")
    gold = os.path.join(data, "references", "audit_gold.jsonl")
    if not all(os.path.exists(p) for p in (inp, rp, gold)):
        print("  - 跳过（找不到公开开发集）")
        return

    def sha(p):
        h = hashlib.sha256()
        h.update(open(p, "rb").read())
        return h.hexdigest()

    before = {p: sha(p) for p in (inp, rp, gold)}
    import subprocess
    out = os.path.join("/tmp", "iso_report.json")
    r = subprocess.run(
        [sys.executable, os.path.join(PLUGINS, "evaluate_cli.py"), "--plugin", "all",
         "--inputs", inp, "--outputs", rp, "--references", gold,
         "--assets-root", os.path.join(data, "inputs"), "--out", out, "--timeout", "60"],
        capture_output=True, text=True)
    after = {p: sha(p) for p in (inp, rp, gold)}
    check("evaluate 正常退出", r.returncode == 0, r.stderr[-300:])
    check("三个输入文件哈希不变", before == after, "文件被改动")
    if os.path.exists(out):
        rep = json.load(open(out, encoding="utf-8"))
        check("报告声明 readonly_ok", rep["inputs"]["readonly_ok"] is True, rep["inputs"])
        check("两份插件都产出了报告", set(rep["plugins"]) == {"o2.quality", "o2.evidence"},
              list(rep["plugins"]))


def case_disable():
    print("\n[L-FUNC-15 / P-TASK-15] 禁用插件：0 次调用，其他插件仍有报告")
    data = os.path.join(ROOT, "O2_AI商品审核官_资料包", "03_公开开发集")
    inp = os.path.join(data, "inputs", "audit_inputs.jsonl")
    rp = os.path.join(data, "reference_predictions.jsonl")
    gold = os.path.join(data, "references", "audit_gold.jsonl")
    if not all(os.path.exists(p) for p in (inp, rp, gold)):
        print("  - 跳过（找不到公开开发集）")
        return
    out = "/tmp/disable_report.json"
    import subprocess
    subprocess.run(
        [sys.executable, os.path.join(PLUGINS, "evaluate_cli.py"), "--plugin", "all",
         "--inputs", inp, "--outputs", rp, "--references", gold,
         "--out", out, "--disable", "o2.evidence", "--timeout", "60"],
        capture_output=True, text=True)
    rep = json.load(open(out, encoding="utf-8"))
    check("被禁用插件不在结果里", "o2.evidence" not in rep["plugins"], list(rep["plugins"]))
    check("禁用记录 invocations=0",
          rep["disabled"].get("o2.evidence", {}).get("invocations") == 0, rep["disabled"])
    check("另一个插件照常出报告",
          rep["plugins"].get("o2.quality", {}).get("report", {}).get("metrics", {}).get("quality") == 1.0,
          rep["plugins"].get("o2.quality", {}).get("report", {}).get("metrics"))


def main():
    print("=" * 70)
    print("插件隔离测试 · 协议 1.3.1")
    print("=" * 70)
    case_crash()
    case_timeout()
    case_readonly()
    case_manifest()
    case_readonly_files()
    case_disable()

    print("\n" + "=" * 70)
    print(f"通过 {len(_passed)} 项，失败 {len(_failed)} 项")
    if _failed:
        for f in _failed:
            print("  • " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
