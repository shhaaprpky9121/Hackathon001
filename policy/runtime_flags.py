# -*- coding: utf-8 -*-
"""运行期能力开关：插件市场里的内置连接器真的能被审核链路读到。

只读 registry/platform.json 的 enabled 标志，不做额外缓存；
文件很小，按每次识图读一次不会成为瓶颈。
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLATFORM_FILE = ROOT / "registry" / "platform.json"


def _entries():
    try:
        payload = json.loads(PLATFORM_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = payload.get("plugins") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {}
    return {str(row.get("plugin_id")): row for row in rows if isinstance(row, dict)}


def enabled(plugin_id, default=True):
    """平台内置能力是否启用；注册中心读不到时按默认启用，不阻塞审核。"""
    row = _entries().get(plugin_id)
    if row is None:
        return bool(default)
    return bool(row.get("enabled", default))


def describe():
    rows = _entries()
    return {
        pid: {"enabled": bool(row.get("enabled", True)),
              "display_name": row.get("display_name") or pid}
        for pid, row in rows.items()
    }
