"""Run one evaluation plugin in a fresh process with a deadline."""

import hashlib
import importlib
import json
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
IDENTITY = ("plugin_id", "plugin_version", "input_schema_version")


def _digest(obj):
    data = json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _valid_report(report, manifest):
    return (
        isinstance(report, dict)
        and all(isinstance(report.get(key), str) and report[key].strip() for key in IDENTITY)
        and (manifest is None or all(report[key] == manifest[key] for key in IDENTITY))
        and isinstance(report.get("metrics"), dict)
        and isinstance(report.get("diagnostics"), list)
        and all(isinstance(diagnostic, dict) for diagnostic in report["diagnostics"])
        and isinstance(report.get("errors"), list)
        and all(isinstance(error, dict) and isinstance(error.get("code"), str)
                and error["code"].strip() for error in report["errors"])
    )


def run_plugin(entry, inputs, outputs, references, context, timeout=None, cwd=None,
               extra_path=None, plugin_dir=None, manifest=None):
    """Return the report and telemetry. The worker only receives serialized copies."""
    payload = {
        "entry": entry, "plugin_dir": plugin_dir, "inputs": inputs, "outputs": outputs,
        "references": references, "context": context,
    }
    cmd = [sys.executable, "-B", os.path.join(HERE, "runner.py"), "--worker"]
    env = os.environ.copy()
    if extra_path:
        env["PYTHONPATH"] = extra_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    started = time.monotonic()

    def meta(code=None, readonly_ok=True):
        return {"invocations": 1, "duration_ms": round((time.monotonic() - started) * 1000, 1),
                "error_code": code, "readonly_ok": readonly_ok}

    def fail(code, detail=None, readonly_ok=None):
        error = {"code": code}
        if detail:
            error["detail"] = detail
        identity = {key: manifest[key] for key in IDENTITY} if manifest else {}
        return ({**identity, "metrics": {}, "diagnostics": [], "errors": [error]},
                meta(code, readonly_ok))

    try:
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, encoding="utf-8",
                              errors="replace", cwd=cwd or HERE, env=env,
                              start_new_session=os.name == "posix") as proc:
            try:
                stdout, stderr = proc.communicate(json.dumps(payload, ensure_ascii=False), timeout=timeout)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    proc.kill()
                proc.communicate()
                return fail("plugin_timeout")
    except OSError as error:
        return fail("plugin_failed", type(error).__name__)

    if proc.returncode:
        tail = stderr.strip().splitlines()[-1:] or [""]
        return fail("plugin_failed", tail[0][:300])
    try:
        result = json.loads(stdout)
        if not isinstance(result, dict):
            return fail("plugin_invalid_output")
        json.dumps(result, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return fail("plugin_invalid_output")
    if result.get("error_code") == "readonly_input_violated":
        return fail("readonly_input_violated", "插件修改了传入的只读输入对象，本次结果作废", False)
    report = result.get("report")
    if not _valid_report(report, manifest):
        return fail("plugin_invalid_output")
    return report, meta()


def worker():
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    payload = json.load(sys.stdin)
    if payload.get("plugin_dir"):
        sys.path.insert(0, payload["plugin_dir"])
    module_name, func_name = payload["entry"].rsplit(":", 1)
    fn = getattr(importlib.import_module(module_name), func_name)

    args = [payload[k] for k in ("inputs", "outputs", "references", "context")]
    before = _digest(args)
    result = fn(*args)
    try:
        readonly_ok = _digest(args) == before
    except (TypeError, ValueError, RecursionError):
        readonly_ok = False
    if not readonly_ok:
        print(json.dumps({"error_code": "readonly_input_violated"}))
        return
    try:
        print(json.dumps({"report": result}, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, RecursionError):
        print(json.dumps({"error_code": "plugin_invalid_output"}))


if __name__ == "__main__":
    if "--worker" in sys.argv:
        worker()
    else:
        sys.exit("这是子进程入口，请通过 evaluate_cli.py 调用")
