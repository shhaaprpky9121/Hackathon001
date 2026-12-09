# -*- coding: utf-8 -*-
"""插件注册中心：平台库与商家本地库，物理隔离、互不联动。

目录布局（生成物，已进 .gitignore）：
    registry/platform.json            平台库 + 上架申请单
    registry/tenants/<tenant>/registry.json   商家本地库（开关覆盖 + 本地插件）
    registry/tenants/<tenant>/uploads/<plugin>/<version>/   本地插件文件

隔离规则（页面与接口都按这条走）：
- 商家只能改自己的 override 与本地插件，写不进 platform.json，也碰不到 artifacts；
- 平台改上下架只影响 platform.json，商家已装的本地副本不受影响；
- 商家上传默认 local_only；申请上架后进 pending，由平台审。
"""
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REG_ROOT = HERE / "registry"
PLATFORM_FILE = REG_ROOT / "platform.json"
DEFAULT_TENANT = "demo-merchant"

KINDS = ("plugin", "connector", "skill")
ALLOWED_PERMISSIONS = {
    "read:artifacts", "read:task", "read:outputs", "read:references",
    "read:memory:own", "write:prefill", "write:diagnostics", "write:report",
}
REDLINE_FIELDS = {"label", "applicability", "policy_params"}
PLUGIN_ID = re.compile(r"[a-z][a-z0-9]*(\.[a-z][a-z0-9_-]*)+$")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+$")
EVALUATION_PLUGIN_IDS = ("o2.quality", "o2.evidence")
_EVALUATION_ALIASES = {"quality": "o2.quality", "evidence": "o2.evidence"}

BUILTIN = [
    {"plugin_id": "o2.gateway.openai", "kind": "connector", "display_name": "模型网关",
     "summary": "OpenAI 兼容 /chat/completions，图片走 base64，密钥只在服务端环境变量里。",
     "plugin_version": "1.0.0", "permissions": ["read:task"],
     "capabilities": ["vision", "text"]},
    {"plugin_id": "o2.cache.observe", "kind": "connector", "display_name": "观察缓存",
     "summary": "按图片字节 + 规则版本做指纹回放；没密钥时结论与在线识图一致。",
     "plugin_version": "1.0.0", "permissions": ["read:artifacts"],
     "capabilities": ["offline_replay"]},
    {"plugin_id": "o2.render.pdf", "kind": "connector", "display_name": "PDF 单页渲染",
     "summary": "pdftoppm 把证明材料按页渲成位图，交给识图。",
     "plugin_version": "1.0.0", "permissions": ["read:task"],
     "capabilities": ["pdf"]},
    {"plugin_id": "o2.skill.diff", "kind": "skill", "display_name": "版本对比",
     "summary": "同一份材料换版本再判一次，看结论有没有翻。",
     "plugin_version": "1.0.0", "permissions": ["read:artifacts", "read:task"],
     "capabilities": ["version_diff"]},
    {"plugin_id": "o2.skill.gap", "kind": "skill", "display_name": "缺证追问",
     "summary": "从判定轨迹派生「还差什么、补什么能解开」，不改结论。",
     "plugin_version": "1.0.0", "permissions": ["read:outputs"],
     "capabilities": ["gap_question"]},
]


# ------------------------------------------------------------------ 存储
def tenant_dir(tenant=DEFAULT_TENANT):
    return REG_ROOT / "tenants" / tenant


def _read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _plugin_entries_from_repo():
    """把 plugins/*/manifest.json 收进平台库，保持既有插件包就是平台版。"""
    entries = []
    for manifest_path in sorted((HERE / "plugins").glob("*/manifest.json")):
        manifest = _read(manifest_path, None)
        if not isinstance(manifest, dict) or not manifest.get("plugin_id"):
            continue
        entries.append({
            "plugin_id": manifest["plugin_id"],
            "plugin_version": manifest.get("plugin_version") or "1.0.0",
            "kind": "plugin",
            "display_name": manifest.get("display_name") or manifest["plugin_id"],
            "summary": manifest.get("summary") or "",
            "publisher": "platform",
            "status": "listed",
            "installed": True,
            "enabled": True,
            "capabilities": manifest.get("capabilities") or [],
            "permissions": manifest.get("reads") or [],
            "manifest_sha256": hashlib.sha256(
                manifest_path.read_bytes()).hexdigest(),
            "source": "repo",
            "review": {"decision": "listed", "at": None, "reason": "仓库内置"},
            "files": [],
        })
    return entries


def ensure():
    platform = _read(PLATFORM_FILE, None)
    if not isinstance(platform, dict) or "plugins" not in platform:
        platform = {"schema": "registry-1.0", "plugins": [], "applications": [],
                    "updated_at": _now()}
    known = {p["plugin_id"] for p in platform["plugins"]}
    for entry in _plugin_entries_from_repo():
        if entry["plugin_id"] not in known:
            platform["plugins"].append(entry)
    for entry in BUILTIN:
        if entry["plugin_id"] in known:
            continue
        platform["plugins"].append({
            **entry, "publisher": "builtin", "status": "listed",
            "installed": True, "enabled": True, "source": "builtin",
            "manifest_sha256": None, "files": [],
            "review": {"decision": "listed", "at": None, "reason": "内置能力"},
        })
    _write(PLATFORM_FILE, platform)

    tenant = tenant_dir()
    local_file = tenant / "registry.json"
    local = _read(local_file, None)
    if not isinstance(local, dict):
        local = {"schema": "tenant-registry-1.0", "tenant_id": DEFAULT_TENANT,
                 "overrides": {}, "local_plugins": [], "updated_at": _now()}
        _write(local_file, local)
    return platform, local


# ------------------------------------------------------------------ 读
def snapshot(role="platform", tenant=DEFAULT_TENANT):
    platform, local = ensure()
    platform_plugins = [dict(p, scope="platform") for p in platform["plugins"]]
    local_plugins = [dict(p, scope="local") for p in local.get("local_plugins", [])]
    overrides = local.get("overrides") or {}
    for item in platform_plugins:
        if role == "merchant":
            item["local_enabled"] = bool(overrides.get(item["plugin_id"], {}).get("enabled", True))
        item["editable"] = role == "platform"
    merchant_view = {
        "tenant": local.get("tenant_id") or tenant,
        "overrides": overrides,
        "local_plugins": local_plugins,
        "applications": [a for a in platform["applications"]
                         if a.get("tenant") == (local.get("tenant_id") or tenant)],
    }
    return {
        "platform": platform_plugins,
        "merchant": merchant_view,
        "platform_applications": platform["applications"] if role == "platform" else [],
    }


# ------------------------------------------------------------------ 校验
def validate_manifest(manifest):
    errors, warnings = [], []
    if not isinstance(manifest, dict):
        return ["manifest 不是 JSON 对象"], warnings
    pid = manifest.get("plugin_id")
    if not isinstance(pid, str) or not PLUGIN_ID.match(pid):
        errors.append("plugin_id 须为命名空间式小写，如 o2.merchant.prefill")
    kind = manifest.get("kind")
    if kind not in KINDS:
        errors.append("kind 只能是 plugin / connector / skill")
    if not isinstance(manifest.get("plugin_version"), str) or not VERSION.match(
            str(manifest.get("plugin_version"))):
        errors.append("plugin_version 须为 x.y.z")
    for field, limit in (("display_name", 40), ("summary", 120)):
        value = manifest.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{field} 不能为空")
        elif len(value) > limit:
            errors.append(f"{field} 超过 {limit} 字")
    permissions = manifest.get("permissions") or []
    if not isinstance(permissions, list) or not all(isinstance(p, str) for p in permissions):
        errors.append("permissions 必须是字符串数组")
    else:
        unknown = [p for p in permissions if p not in ALLOWED_PERMISSIONS]
        if unknown:
            errors.append("未授权的能力声明：" + ",".join(unknown))
    for field in ("reads", "writes", "outputs"):
        value = manifest.get(field)
        if value is None:
            continue
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            errors.append(f"{field} 必须是字符串数组")
            continue
        hit = REDLINE_FIELDS & {x.split(".")[0].split(":")[0] for x in value}
        if hit:
            errors.append(f"{field} 触碰红线字段：" + ",".join(sorted(hit)))
    if kind == "plugin":
        entry = manifest.get("entry")
        if not isinstance(entry, str) or ":" not in entry:
            errors.append("plugin 必须声明 entry，形如 module:function")
    if not manifest.get("scope") in (None, "merchant", "platform"):
        errors.append("scope 只能是 merchant / platform")
    if not errors and not warnings:
        warnings.append("P0 只校验声明与权限，不执行插件代码（试运行未接入）")
    return errors, warnings


# ------------------------------------------------------------------ 写
def evaluation_switches(body):
    """校验本次审核或评估的开关，并应用对应角色的注册表状态。"""
    flags = body.get("plugins", {})
    if not isinstance(flags, dict):
        raise ValueError("插件开关必须是对象")
    switches = {}
    for pid, value in flags.items():
        name = _EVALUATION_ALIASES.get(pid, pid)
        if name not in EVALUATION_PLUGIN_IDS or type(value) is not bool or name in switches:
            raise ValueError(f"无效的插件开关：{pid}")
        switches[name] = value
    role = body.get("plugin_role", "platform")
    if role not in ("platform", "merchant"):
        raise ValueError("插件角色无效")
    field = "local_enabled" if role == "merchant" else "enabled"
    for item in snapshot(role)["platform"]:
        pid = item["plugin_id"]
        if pid in EVALUATION_PLUGIN_IDS and not item.get(field, True):
            switches[pid] = False
    return switches


def toggle(role, plugin_id, enabled, tenant=DEFAULT_TENANT):
    platform, local = ensure()
    if role == "merchant":
        local_plugin = next((p for p in local.get("local_plugins", [])
                             if p["plugin_id"] == plugin_id), None)
        if local_plugin is not None:
            local_plugin["enabled"] = bool(enabled)
        else:
            local.setdefault("overrides", {})[plugin_id] = {"enabled": bool(enabled),
                                                            "at": _now()}
        local["updated_at"] = _now()
        _write(tenant_dir(tenant) / "registry.json", local)
        return {"ok": True, "where": "tenant", "plugin_id": plugin_id,
                "enabled": bool(enabled)}
    for item in platform["plugins"]:
        if item["plugin_id"] == plugin_id:
            item["enabled"] = bool(enabled)
            platform["updated_at"] = _now()
            _write(PLATFORM_FILE, platform)
            return {"ok": True, "where": "platform", "plugin_id": plugin_id,
                    "enabled": bool(enabled)}
    raise KeyError(plugin_id)


def save_upload(manifest, files, tenant=DEFAULT_TENANT):
    errors, warnings = validate_manifest(manifest)
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings}
    platform, local = ensure()
    pid = manifest["plugin_id"]
    version = str(manifest["plugin_version"])
    if any(p["plugin_id"] == pid and p.get("plugin_version") == version
           for p in platform["plugins"] if p.get("status") == "listed"):
        return {"ok": False, "errors": [f"平台库已有 {pid}@{version}，换个版本号再传"]}
    dest = tenant_dir(tenant) / "uploads" / pid / version
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8")
    (dest / "manifest.json").write_bytes(payload)
    written = []
    for item in files or []:
        name = os.path.basename(str(item.get("name") or ""))
        if not name or "/" in name:
            continue
        raw = item.get("text")
        if raw is None:
            continue
        (dest / name).write_text(str(raw), encoding="utf-8")
        written.append(name)
    if manifest.get("kind") == "plugin" and not written:
        warnings.append("未附入口文件：本次只登记声明，插件跑不起来（试运行前需补入口）")
    record = {
        "plugin_id": pid, "plugin_version": version, "kind": manifest["kind"],
        "display_name": manifest["display_name"], "summary": manifest["summary"],
        "publisher": "merchant:" + (local.get("tenant_id") or tenant),
        "status": "local_only", "installed": True, "enabled": True,
        "capabilities": manifest.get("capabilities") or [],
        "permissions": manifest.get("permissions") or [],
        "manifest_sha256": hashlib.sha256(payload).hexdigest(),
        "source": "upload", "files": written,
        "review": {"decision": "local_only", "at": _now(),
                   "reason": "本地自用，未申请上架"},
        "uploaded_at": _now(),
    }
    local.setdefault("local_plugins", [])
    local["local_plugins"] = [p for p in local["local_plugins"]
                              if p["plugin_id"] != pid or p["plugin_version"] != version]
    local["local_plugins"].append(record)
    local["updated_at"] = _now()
    _write(tenant_dir(tenant) / "registry.json", local)
    return {"ok": True, "plugin": record, "warnings": warnings}


def apply_listing(plugin_id, tenant=DEFAULT_TENANT):
    platform, local = ensure()
    tenant_id = local.get("tenant_id") or tenant
    target = next((p for p in local.get("local_plugins", [])
                   if p["plugin_id"] == plugin_id), None)
    if target is None:
        raise KeyError(plugin_id)
    if target.get("status") == "pending":
        return {"ok": True, "status": "pending", "already": True}
    target["status"] = "pending"
    target["review"] = {"decision": "pending", "at": _now(),
                        "reason": "已提交上架申请，等待平台审核"}
    platform["applications"] = [a for a in platform["applications"]
                                if not (a["plugin_id"] == plugin_id
                                        and a.get("tenant") == tenant_id)]
    platform["applications"].append({
        "plugin_id": plugin_id, "plugin_version": target["plugin_version"],
        "display_name": target["display_name"], "tenant": tenant_id,
        "status": "pending", "at": _now(), "reason": "",
        "manifest_sha256": target.get("manifest_sha256"),
    })
    platform["updated_at"] = _now()
    local["updated_at"] = _now()
    _write(PLATFORM_FILE, platform)
    _write(tenant_dir(tenant_id) / "registry.json", local)
    return {"ok": True, "status": "pending"}


def review(plugin_id, decision, reason="", tenant=DEFAULT_TENANT):
    if decision not in ("listed", "rejected"):
        raise ValueError("decision 只能是 listed / rejected")
    platform, local = ensure()
    tenant_id = local.get("tenant_id") or tenant
    target = next((p for p in local.get("local_plugins", [])
                   if p["plugin_id"] == plugin_id), None)
    if decision == "listed":
        if target is None:
            raise KeyError(plugin_id)
        platform["plugins"] = [p for p in platform["plugins"]
                               if p["plugin_id"] != plugin_id]
        platform["plugins"].append({
            "plugin_id": plugin_id, "plugin_version": target["plugin_version"],
            "kind": target["kind"], "display_name": target["display_name"],
            "summary": target["summary"], "publisher": "merchant:" + tenant_id,
            "status": "listed", "installed": True, "enabled": True,
            "capabilities": target.get("capabilities") or [],
            "permissions": target.get("permissions") or [],
            "manifest_sha256": target.get("manifest_sha256"),
            "source": "upload", "files": target.get("files") or [],
            "review": {"decision": "listed", "at": _now(),
                       "reason": reason or "平台审核通过"},
        })
        if target is not None:
            target["status"] = "listed"
            target["review"] = {"decision": "listed", "at": _now(),
                                "reason": reason or "平台审核通过"}
    else:
        if target is not None:
            target["status"] = "rejected"
            target["review"] = {"decision": "rejected", "at": _now(),
                                "reason": reason or "未通过平台审核"}
    for item in platform["applications"]:
        if item["plugin_id"] == plugin_id and item.get("tenant") == tenant_id:
            item["status"] = decision
            item["reason"] = reason or ("平台审核通过" if decision == "listed" else "未通过")
            item["decided_at"] = _now()
    platform["updated_at"] = _now()
    local["updated_at"] = _now()
    _write(PLATFORM_FILE, platform)
    _write(tenant_dir(tenant_id) / "registry.json", local)
    return {"ok": True, "status": decision, "plugin_id": plugin_id}


def unlist(plugin_id, tenant=DEFAULT_TENANT):
    """平台下架：只动 platform.json，商家本地副本保留；申请单一起清掉。"""
    platform, local = ensure()
    before = len(platform["plugins"])
    platform["plugins"] = [p for p in platform["plugins"]
                           if p["plugin_id"] != plugin_id]
    if len(platform["plugins"]) == before:
        raise KeyError(plugin_id)
    platform["applications"] = [a for a in platform.get("applications", [])
                                if a["plugin_id"] != plugin_id]
    for rec in local.get("local_plugins", []):
        if rec["plugin_id"] == plugin_id and rec.get("status") == "listed":
            rec["status"] = "local_only"
            rec["review"] = {"decision": "unlisted", "at": _now(),
                             "reason": "平台已下架，本地副本保留"}
    platform["updated_at"] = _now()
    local["updated_at"] = _now()
    _write(PLATFORM_FILE, platform)
    _write(tenant_dir(tenant) / "registry.json", local)
    return {"ok": True, "unlisted": plugin_id}


def remove_local(plugin_id, tenant=DEFAULT_TENANT):
    _, local = ensure()
    before = len(local.get("local_plugins", []))
    local["local_plugins"] = [p for p in local.get("local_plugins", [])
                              if p["plugin_id"] != plugin_id]
    if len(local["local_plugins"]) == before:
        raise KeyError(plugin_id)
    local["updated_at"] = _now()
    _write(tenant_dir(tenant) / "registry.json", local)
    return {"ok": True, "removed": plugin_id}
