#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""插件注册表测试（L-STRUCT-01：无需修改主流程即可增删插件）。

    python3 plugins/tests/test_registry.py

断言四件事：
1. 放进一个插件目录就被发现，移走就消失；
2. 增删插件不改动任何主流程文件（evaluate_cli.py / loader.py / runner.py 哈希不变）；
3. 坏 manifest 只影响它自己，不拖垮其他插件；
4. 同一 plugin_id 出现两次会被拒绝，而不是静默覆盖。
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGINS = os.path.dirname(HERE)
sys.path.insert(0, PLUGINS)

import loader  # noqa: E402

CORE = ["evaluate_cli.py", "loader.py", "runner.py"]
ok, bad = [], []


def check(name, cond, detail=""):
    (ok if cond else bad).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + (("　" + detail) if detail and not cond else ""))


def core_hash():
    h = {}
    for f in CORE:
        with open(os.path.join(PLUGINS, f), "rb") as fh:
            h[f] = hashlib.sha256(fh.read()).hexdigest()
    return h


def make_plugin(root, pid, version="1.0.0", broken=False, dup_id=None):
    d = os.path.join(root, pid)
    os.makedirs(d, exist_ok=True)
    man = {
        "plugin_id": dup_id or pid, "plugin_version": version,
        "input_schema_version": "1.3.1", "module": "plugin", "function": "evaluate",
        "timeout_seconds": 5,
    }
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        f.write("{ 这不是 json " if broken else json.dumps(man, ensure_ascii=False))
    with open(os.path.join(d, "plugin.py"), "w", encoding="utf-8") as f:
        f.write("def evaluate(i, o, r, c):\n    return {'metrics': {}}\n")


def main():
    before = core_hash()
    tmp = tempfile.mkdtemp(prefix="plugin-reg-")

    print("[1] 放入即发现，移走即消失")
    make_plugin(tmp, "alpha")
    reg = loader.registry(tmp)
    check("发现 alpha", "alpha" in reg["plugins"], str(reg["plugins"].keys()))
    item = reg["plugins"].get("alpha", {})
    check("entry 指向包内模块", item.get("entry") == "plugin:evaluate", str(item.get("entry")))
    check("timeout 从 manifest 取", item.get("timeout") == 5, str(item.get("timeout")))
    shutil.rmtree(os.path.join(tmp, "alpha"))
    reg = loader.registry(tmp)
    check("移除后不再发现", "alpha" not in reg["plugins"], str(reg["plugins"].keys()))

    print("[2] 增删插件不改主流程文件")
    make_plugin(tmp, "beta")
    loader.registry(tmp)
    after = core_hash()
    check("三个主流程文件哈希不变", before == after,
          str({k: (before[k] == after[k]) for k in before}))

    print("[3] 坏 manifest 只影响自己")
    make_plugin(tmp, "broken_one", broken=True)
    make_plugin(tmp, "gamma")
    reg = loader.registry(tmp)
    check("好的仍被发现（beta、gamma）", {"beta", "gamma"} <= set(reg["plugins"]))
    check("坏的被单独记进 broken", len(reg["broken"]) == 1, str(reg["broken"]))
    check("broken 里带错误原因", "error" in (reg["broken"][0] if reg["broken"] else {}))

    print("[4] plugin_id 重复要拒绝")
    make_plugin(tmp, "dup_dir", dup_id="beta")
    reg = loader.registry(tmp)
    check("重复 id 不覆盖已有条目", reg["plugins"].get("beta", {}).get("dir", "").endswith("beta"),
          str(reg["plugins"].get("beta", {}).get("dir")))
    check("重复 id 记为 broken", any("重复" in b["error"] for b in reg["broken"]),
          str(reg["broken"]))

    print("[5] 仓库真实目录可被解析")
    real = loader.registry()
    check("至少两个插件", len(real["plugins"]) >= 2, str(list(real["plugins"])))
    for pid in ("o2.quality", "o2.evidence"):
        check("存在 %s" % pid, pid in real["plugins"])
    check("manifest 字段齐全", all(
        it["manifest"].get(k) for it in real["plugins"].values()
        for k in ("plugin_id", "plugin_version", "input_schema_version")))

    shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + "=" * 60)
    print("通过 %d 项，失败 %d 项" % (len(ok), len(bad)))
    if bad:
        print("失败项：" + "、".join(bad))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
