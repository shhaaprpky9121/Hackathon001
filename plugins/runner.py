# -*- coding: utf-8 -*-
"""
插件隔离运行器（L-STRUCT-01 ~ 04）。

每次调用都是**新进程**，输入以序列化副本传入，进程内检测对象是否被修改；
超时直接终止并记 plugin_timeout；一个插件失败不影响其他插件。

注意：本运行器提供进程隔离与超时，不声称具备容器网络隔离。
"""
import hashlib
import importlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def run_plugin(entry, inputs, outputs, references, context, timeout=None, cwd=None,
               extra_path=None, plugin_dir=None):
    """
    entry 形如 "module:function"。
    plugin_dir：插件自己所在的目录，子进程会把它放到 sys.path 最前面，
    这样每个插件包可以带自己的模块，互不干扰（同名模块也不会串）。
    返回 (report, meta)。meta 含 invocations / duration_ms / mutated / error_code。
    """
    payload = {
        "entry": entry,
        "plugin_dir": plugin_dir,
        "inputs": inputs,
        "outputs": outputs,
        "references": references,
        "context": context,
    }
    before = _digest(payload["references"])
    cmd = [sys.executable, "-B", os.path.join(HERE, "runner.py"), "--worker"]
    env = os.environ.copy()
    if extra_path:
        # 允许插件放在仓库任意位置，而不必挤进 plugins/ 目录
        env["PYTHONPATH"] = extra_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    try:
        r = subprocess.run(
            cmd,
            input=json.dumps(payload, ensure_ascii=False),
            text=True, encoding="utf-8",
            capture_output=True, timeout=timeout,
            cwd=cwd or HERE, env=env,
        )
    except subprocess.TimeoutExpired:
        return (
            {"metrics": {}, "diagnostics": [], "errors": [{"code": "plugin_timeout"}]},
            {"invocations": 1, "error_code": "plugin_timeout"},
        )

    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()[-1:] or [""]
        return (
            {"metrics": {}, "diagnostics": [],
             "errors": [{"code": "plugin_failed", "detail": tail[0][:300]}]},
            {"invocations": 1, "error_code": "plugin_failed"},
        )

    try:
        obj = json.loads(r.stdout)
        if not isinstance(obj, dict) or not isinstance(obj.get("metrics"), dict):
            raise ValueError("report shape")
    except (ValueError, json.JSONDecodeError):
        return (
            {"metrics": {}, "diagnostics": [], "errors": [{"code": "plugin_invalid_output"}]},
            {"invocations": 1, "error_code": "plugin_invalid_output"},
        )

    # 只读校验：插件进程不得改动传入的参考集
    mutated = _digest(payload["references"]) != before
    if mutated:
        obj.setdefault("errors", []).append({
            "code": "readonly_input_violated",
            "detail": "插件修改了输入对象，本次结果作废",
        })
        obj["metrics"] = {}
    return obj, {"invocations": 1, "error_code": None, "readonly_ok": not mutated}


def worker():
    """子进程入口：读 stdin → 调插件 → 校验未改动输入 → 打印报告。"""
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, HERE)

    payload = json.load(sys.stdin)
    pdir = payload.get("plugin_dir")
    if pdir:
        # 插件包自带模块优先，避免不同包的同名模块互相覆盖
        sys.path.insert(0, pdir)
    module_name, func_name = payload["entry"].rsplit(":", 1)
    fn = getattr(importlib.import_module(module_name), func_name)

    args = [payload[k] for k in ("inputs", "outputs", "references", "context")]
    before = _digest(args)
    result = fn(*args)
    if _digest(args) != before:
        # 结构化上报，让调用方能区分「插件崩了」与「插件试图篡改输入」
        print(json.dumps({
            "metrics": {},
            "diagnostics": [],
            "errors": [{
                "code": "readonly_input_violated",
                "detail": "插件修改了传入的只读输入对象，本次结果作废",
            }],
        }, ensure_ascii=False, allow_nan=False))
        return

    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    if "--worker" in sys.argv:
        worker()
    else:
        print("这是子进程入口，请通过 evaluate_cli.py 调用", file=sys.stderr)
        sys.exit(2)
