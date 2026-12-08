#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
与官方 quality.py 对拍：证明我们的指标实现「语义一致」。

做法：随机生成大量畸形数据集（含缺失、重复、error、非法标签、错版本、额外单元），
分别喂给我们的 metric_core.metric 与官方 quality.metric，逐字段比对。
只要有一处不一致就失败——这比人工读代码可靠。

    python3 plugins/tests/check_parity.py [轮数]
"""
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(HERE)
ROOT = os.path.dirname(PLUGINS)
SAMPLE = os.path.join(ROOT, "O2_AI商品审核官_资料包", "04_最小对接样例")

sys.path.insert(0, os.path.join(PLUGINS, "o2.quality"))
sys.path.insert(0, os.path.join(PLUGINS, "o2.evidence"))

import metric_core  # noqa: E402

if not os.path.exists(os.path.join(SAMPLE, "quality.py")):
    print("找不到官方 quality.py，跳过对拍")
    sys.exit(0)

sys.path.insert(0, SAMPLE)
import quality as official  # noqa: E402

FIELDS = ["all", "correct", "invalid", "missing", "error", "extraneous",
          "binary_truth", "binary_correct", "accuracy", "machine_review_rate",
          "machine_accuracy", "applicability_accuracy", "quality",
          "correct_decisive_coverage", "label_only_accuracy", "unidentified_invalid_records",
          "outcomes", "issues", "correct_ids"]

LABELS = ["pass", "reject", "ambiguous"]
APPS = ["applicable", "not_applicable", "unknown"]


def make_case(rng, n):
    tasks, refs, preds = [], [], []
    for i in range(n):
        rid = rng.choice(["R001", "R002", "B001"])
        ver = "3.1" if rid == "B001" and rng.random() < 0.3 else "3.0"
        uid = f"u{i}"
        tasks.append({"audit_unit_id": uid, "sample_id": "s" + uid, "rule_id": rid,
                      "rule_version": ver, "review_date": "2026-12-01",
                      "metadata": {}, "materials": []})

        truth = rng.choice(LABELS)
        # not_applicable 必须配 pass，保证参考本身合法
        if truth == "pass" and rng.random() < 0.2:
            app = "not_applicable"
        elif truth == "ambiguous" and rng.random() < 0.2:
            app = "unknown"
        else:
            app = rng.choice(["applicable", "applicable", "applicable", "unknown"])
        if truth == "ambiguous" and app == "unknown":
            pass
        elif app == "unknown":
            truth = "ambiguous"
        refs.append({"audit_unit_id": uid, "rule_id": rid, "rule_version": ver,
                     "label": truth, "applicability": app})

        r = rng.random()
        if r < 0.08:
            continue  # 缺失
        times = 2 if r < 0.14 else 1  # 重复输出
        for _ in range(times):
            p = {
                "audit_unit_id": uid, "rule_id": rid, "rule_version": ver,
                "execution_status": "completed", "label": truth, "applicability": app,
                "reason_code": "rule_not_applicable" if app == "not_applicable" else "x",
                "reason": "t", "evidence": [], "artifact_version": "art-v1",
                "trace_id": "t" + uid, "latency_ms": 10, "cost_units": None,
            }
            if rng.random() < 0.25:  # 判错
                p["label"] = rng.choice([l for l in LABELS if l != truth])
                if p["applicability"] == "unknown":
                    p["label"] = "ambiguous"
                if p["applicability"] == "not_applicable":
                    p["label"] = "pass"
            if rng.random() < 0.08:  # 执行错误
                p["execution_status"] = "error"
                p["label"] = None
                p["error_code"] = "boom"
            if rng.random() < 0.06:  # 非法标签
                p["label"] = "maybe"
            if rng.random() < 0.06:  # 错版本
                p["rule_version"] = "9.9"
            if rng.random() < 0.05:  # 缺字段
                p.pop("trace_id", None)
            preds.append(p)

    if rng.random() < 0.3:  # 额外单元
        preds.append({"audit_unit_id": "uXYZ", "rule_id": "R001", "rule_version": "3.0",
                      "execution_status": "completed", "label": "pass",
                      "applicability": "applicable", "reason_code": "x", "reason": "e",
                      "evidence": [], "artifact_version": "art-v1", "trace_id": "t",
                      "latency_ms": 1, "cost_units": None})
    return tasks, refs, preds


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    rng = random.Random(20261203)
    bad = 0
    checked = 0

    for i in range(rounds):
        n = rng.choice([0, 1, 3, 5, 8, 13])
        tasks, refs, preds = make_case(rng, n)
        versions = None
        if i % 2:
            versions = {f"{t['rule_id']}@{t['rule_version']}": rng.choice(["art-v1", "wrong"])
                        for t in tasks if rng.random() < 0.6}
        if i % 3 == 0:
            preds.append(None)
        try:
            mine = metric_core.metric(refs, preds, tasks, versions)
        except Exception as e:  # noqa: BLE001
            mine = {"__error__": repr(e)}
        try:
            theirs = official.metric(refs, preds, tasks, versions)
        except Exception as e:  # noqa: BLE001
            theirs = {"__error__": repr(e)}

        if "__error__" in mine or "__error__" in theirs:
            # 两边都拒收算一致；只有一边拒收才算不一致
            if ("__error__" in mine) != ("__error__" in theirs):
                bad += 1
                print(f"[{i}] 一方拒收：ours={mine.get('__error__')} / official={theirs.get('__error__')}")
            continue

        checked += 1
        for f in FIELDS:
            a, b = mine.get(f), theirs.get(f)
            same = (a is None and b is None) or (
                isinstance(a, (int, float)) and isinstance(b, (int, float))
                and not isinstance(a, bool) and not isinstance(b, bool)
                and abs(float(a) - float(b)) <= 1e-12
            ) or a == b
            if not same:
                bad += 1
                print(f"[{i}] 字段 {f} 不一致：ours={a!r} official={b!r}")

    print("=" * 60)
    print(f"对拍轮数 {rounds}，可比对 {checked} 组，不一致 {bad} 处")
    if bad:
        print("实现与官方口径有偏差，必须修正后才能交付")
        return 1
    print("一致：指标实现与官方 quality.py 语义相同")
    return 0


if __name__ == "__main__":
    sys.exit(main())
