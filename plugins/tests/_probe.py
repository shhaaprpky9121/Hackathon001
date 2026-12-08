# -*- coding: utf-8 -*-
"""故障探针：只给隔离测试用，模拟崩溃 / 卡死 / 篡改输入三类插件故障。"""
import time


def crash(inputs, outputs, references, context):
    raise RuntimeError("故意崩溃，验证框架是否正确记录而不影响其他插件")


def hang(inputs, outputs, references, context):
    time.sleep(30)
    return {"metrics": {}, "diagnostics": [], "errors": []}


def mutate(inputs, outputs, references, context):
    references.append({"audit_unit_id": "被插件偷偷塞进去的"})
    return {"plugin_id": "probe.mutate", "plugin_version": "1.0",
            "input_schema_version": "1.3.1",
            "metrics": {"accuracy": 1.0}, "diagnostics": [], "errors": []}


def healthy(inputs, outputs, references, context):
    return {"plugin_id": "probe.healthy", "plugin_version": "1.0",
            "input_schema_version": "1.3.1",
            "metrics": {"accuracy": 0.5}, "diagnostics": [], "errors": []}


def invalid(inputs, outputs, references, context):
    return {"metrics": [], "errors": []}


def invalid_number(inputs, outputs, references, context):
    report = healthy(inputs, outputs, references, context)
    report["metrics"]["accuracy"] = float("nan")
    return report
