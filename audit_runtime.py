"""读取规则产物和活动版本，按申报信息确定规则适用性。"""

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import model_settings

ROOT = Path(__file__).resolve().parent
POLICY = ROOT / "policy"
sys.path.insert(0, str(POLICY / "engine"))


def find_artifacts():
    env = os.environ.get("O2_ARTIFACTS")
    if env and (Path(env) / "engine" / "policy.json").is_file():
        return Path(env).resolve()
    for candidate in (ROOT / "artifacts", ROOT / "build_out", POLICY / "build_out"):
        if (candidate / "engine" / "policy.json").is_file():
            return candidate
    raise SystemExit("找不到构建产物：先 cd policy && python3 -B app.py build --out ../artifacts")


ARTIFACTS = find_artifacts()
try:
    import checks as policy_checks       # 规则路由复用引擎同一套适用性求值
except Exception as _error:
    policy_checks = None
    sys.stderr.write("规则路由不可用：%s\n" % _error)
POLICIES = json.loads((ARTIFACTS / "engine" / "policy.json").read_text(encoding="utf-8"))
CACHE_DIR = ARTIFACTS / ".observe_cache"


def canon(obj):
    """与前端 canonJson 同样的规范化：键排序、无空格、保留中文。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


ACT_FILE = ROOT / "state" / "activation.json"


def load_activation():
    try:
        return json.loads(ACT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_activation(state):
    ACT_FILE.parent.mkdir(parents=True, exist_ok=True)
    ACT_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def rule_versions():
    out = {}
    for key in POLICIES:
        rid, ver = key.split("@", 1)
        out.setdefault(rid, []).append(ver)
    return {rid: sorted(vers) for rid, vers in out.items()}


def active_versions():
    """读激活状态：每条规则当前活动版本。没写过状态就取最低版本（线上件）。"""
    state = load_activation()
    active = state.get("active") or {}
    out = {}
    for rid, vers in rule_versions().items():
        out[rid] = (active.get(rid) or {}).get("version") or vers[0]
    return out


def build_entry(key):
    policy = POLICIES.get(key)
    if not policy:
        return None
    return {"version": key.split("@", 1)[1],
            "sha256": sha256_text(canon(policy)),
            "artifact_version": (policy.get("artifact") or {}).get("version")}


OVERLAY_FILE = ROOT / "state" / "engine_overlay.json"


def _overlay():
    try:
        return json.loads(OVERLAY_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def live_policies():
    """规则包 62 版 + 导入并已构建的规则（覆盖层）。"""
    merged = dict(POLICIES)
    merged.update(_overlay())
    return merged


def publish_rule_overlay(rid, ver, rule, cond):
    cond = json.loads(json.dumps(cond, ensure_ascii=False))
    if isinstance(cond, dict) and cond.get("decision_type") == "fact_checks":
        cond.setdefault("facts", {})   # 纯元数据判定不需要识图字段，但不能缺这个空档
    overlay = _overlay()
    overlay["%s@%s" % (rid, ver)] = {
        "template_only": False, "rule_id": rid, "rule_version": ver,
        "source_quotes": [],
        "sop": {"steps": [], "applicability": rule.get("title") or "",
                "normalization": "按申报字段原值比较"},
        "build_policy": {"built_from": "imported", "title": rule.get("title"),
                         "at": time.strftime("%Y-%m-%dT%H:%M:%S")},
        "artifact": {"version": "%s-%s-imported-v1" % (rid.lower(), ver)},
        "policy_params": cond,
    }
    OVERLAY_FILE.parent.mkdir(parents=True, exist_ok=True)
    OVERLAY_FILE.write_text(json.dumps(overlay, ensure_ascii=False, indent=2), encoding="utf-8")
    return overlay


def overlay_artifacts_dir(target=None):
    """把覆盖层合进一份 artifacts 目录，供引擎子进程使用（不动规则包产物）。"""
    overlay = _overlay()
    if not overlay:
        return ARTIFACTS
    target = target or ROOT / "state" / "artifacts_imported"
    engine_src = ARTIFACTS / "engine"
    engine_dst = target / "engine"
    engine_dst.mkdir(parents=True, exist_ok=True)
    for item in engine_src.glob("*"):
        if item.is_file() and item.name != "policy.json":
            (engine_dst / item.name).write_bytes(item.read_bytes())
    merged = dict(POLICIES)
    merged.update(overlay)
    (engine_dst / "policy.json").write_text(json.dumps(merged, ensure_ascii=False, sort_keys=True),
                                             encoding="utf-8")
    manifest = ARTIFACTS / "artifact_manifest.json"
    if manifest.is_file():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        entries = [e for e in data.get("entries", [])
                   if "%s@%s" % (e.get("rule_id"), e.get("rule_version")) not in overlay]
        for key, policy in overlay.items():
            entries.append({"rule_id": policy["rule_id"], "rule_version": policy["rule_version"],
                            "artifact_version": policy["artifact"]["version"],
                            "path": "engine",
                            "sha256": sha256_text(json.dumps(policy, ensure_ascii=False,
                                                             sort_keys=True))})
        data["entries"] = entries
        (target / "artifact_manifest.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def build_manifest():
    builds = {}
    for key, policy in POLICIES.items():
        builds[key] = {
            "sha256": sha256_text(canon(policy)),
            "path": "artifacts/engine/policy.json",
            "artifact_version": (policy.get("artifact") or {}).get("version"),
        }
    inventory = {k: builds[k]["sha256"] for k in sorted(builds)}
    gateway = bool(os.environ.get("OPENAI_BASE_URL") and os.environ.get("OPENAI_API_KEY"))
    cached = CACHE_DIR.is_dir() and any(CACHE_DIR.glob("*.json"))
    kind = model_settings._kind(os.environ.get("OPENAI_BASE_URL") or "",
                                os.environ.get("O2_MODEL") or "")
    if gateway and kind == "mock":
        mode = "gateway_mock"     # 连上了，但对面不识别图片：不能叫“在线识图”
    elif gateway:
        mode = "gateway"
    else:
        mode = "cache" if cached else "none"
    return {
        "builds": builds,
        "manifest_sha256": sha256_text(canon(inventory)),
        "automatic": mode in ("gateway", "cache"),
        "observe_mode": mode,
        "counts": {"policies": len(builds),
                   "cache_files": len(list(CACHE_DIR.glob("*.json"))) if CACHE_DIR.is_dir() else 0},
    }


def find_package():
    """公开开发集所在目录：交付包里也要找得到，找不到就报清楚。"""
    for candidate in (ROOT / "O2_AI商品审核官_资料包", ROOT / "O2_提交包" / "O2_AI商品审核官_资料包"):
        if (candidate / "03_公开开发集" / "inputs" / "audit_inputs.jsonl").is_file():
            return candidate
    for candidate in sorted(ROOT.glob("O2_*资料包")):
        if (candidate / "03_公开开发集" / "inputs" / "audit_inputs.jsonl").is_file():
            return candidate
    return None


def route_rules(declaration, rule_ids=None, pack_version=None):
    """按申报条件路由，可选商家版正式规则包。"""
    active = active_versions()
    policies = live_policies()
    if pack_version is not None:
        # 版本按钮切换 B001；60 条正式进阶规则共用，额外导入的规则由平台管理。
        active["B001"] = pack_version
        policies = {key: policy for key, policy in policies.items()
                    if key.split("@", 1)[0] in active
                    and (not key.startswith("B001@") or key == f"B001@{pack_version}")}
    selected = None
    if rule_ids:
        # 既接受 "B001@3.0" 精确版本，也接受 "B001" 表示可用版本。
        selected = {key for key in policies if key in rule_ids or key.split("@", 1)[0] in rule_ids}
    rows = []
    for key, policy in sorted(policies.items()):
        if selected is not None and key not in selected:
            continue
        rid = policy.get("rule_id")
        if selected is None and active.get(rid) and key.split("@", 1)[1] != active[rid]:
            # 同一规则有多版本时，只跑活动指针指向的那一版（激活/回滚直接影响推理）
            continue
        state = applies(policy, declaration or {})
        rows.append({"key": key, "rule_id": rid,
                     "rule_version": str(policy.get("rule_version")), "state": state})
    return rows


def applies(policy, declaration):
    p = policy.get("policy_params") or {}
    md = declaration or {}
    if p.get("applies_when") is not None:
        try:
            value = policy_checks.evaluate(p["applies_when"],
                                           {"task": {"metadata": md}, "facts": {}})
        except Exception:
            value = None
        return "applicable" if value is True else ("unknown" if value is None else "not_applicable")
    fields = p.get("applicability_fields") or (p.get("applicability") or {}).get("fields") or []
    values = p.get("applicability_values") or (p.get("applicability") or {}).get("values") or {}
    if not fields:
        return "applicable"
    unknown, false_hit = [], False
    for name in fields:
        got, want = md.get(name), values.get(name)
        if got is None:
            unknown.append(name)
        elif str(got) != str(want):
            false_hit = True
    if false_hit:
        return "not_applicable"
    return "unknown" if unknown else "applicable"


def read_jsonl(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]
