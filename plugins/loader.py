# -*- coding: utf-8 -*-
"""插件注册表：扫描 plugins/*/manifest.json 自动发现。

设计目标（对应 L-STRUCT-01）：**新增或移除插件不需要改任何主流程代码**。
把一个插件目录放进来就出现，移走就消失；禁用只影响调用次数，不影响其他插件。

    from loader import registry
    reg = registry()          # {"o2.quality": {...}, "o2.evidence": {...}}
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

REQUIRED = ("plugin_id", "plugin_version", "input_schema_version", "module", "function")


def _read_manifest(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    missing = [k for k in REQUIRED if not d.get(k)]
    if missing:
        raise ValueError("%s 缺少字段：%s" % (path, ", ".join(missing)))
    return d


def registry(base=None):
    """返回 {plugin_id: 描述}；坏 manifest 不静默吞掉，记在 broken 里。"""
    base = base or HERE
    reg, broken = {}, []
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return {"plugins": {}, "broken": [{"path": base, "error": "目录不可读"}]}

    for name in entries:
        pdir = os.path.join(base, name)
        man = os.path.join(pdir, "manifest.json")
        if not os.path.isdir(pdir) or not os.path.isfile(man):
            continue
        try:
            d = _read_manifest(man)
        except (ValueError, json.JSONDecodeError) as e:
            broken.append({"path": man, "error": str(e)})
            continue
        if d["plugin_id"] in reg:
            broken.append({"path": man, "error": "plugin_id 重复：%s" % d["plugin_id"]})
            continue
        reg[d["plugin_id"]] = {
            "dir": pdir,
            "manifest": d,
            "timeout": d.get("timeout_seconds"),
            "entry": "%s:%s" % (d["module"], d["function"]),
        }
    return {"plugins": reg, "broken": broken}
