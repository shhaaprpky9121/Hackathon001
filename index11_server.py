#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""index11 审核台的本地服务：静态页面 + 五命令引擎（协议 1.3.1）。

    python3 index11_server.py              # 默认 127.0.0.1:8770
    python3 index11_server.py --port 9000

页面只用两个接口（其余都是静态文件）：
    GET  /api/policy/builds    62 条规则版本的产物清单 + 每条 policy 的 SHA-256
    GET  /api/registry         ?role=platform|merchant → 平台库 + 本地库 + 申请单
    GET  /api/metrics          看板数据（64 单元实测的结论/规则/缺口/耗时聚合）
    POST /api/precheck         材料（base64）+ 申报信息 → 材料体检 + 待办（不判标签）
    POST /api/policy/audit     材料（base64）+ 申报信息（可选事实）→ 一条完整预测
    POST /api/registry/toggle | /api/plugins/upload | /api/plugins/apply
         /api/plugins/review | /api/plugins/unlist | /api/registry/remove   插件市场
    GET  /api/model            模型网关配置状态（密钥只回尾号）+ token 用量汇总 + 额度/最近探测
    POST /api/model/config     保存 base_url / model / api_key（写 config.local.json）
    POST /api/model/test       发一次最小请求验证连通性（用量同账本，结果落 var/model_probe.json）
    POST /api/model/budget     记套餐额度（tokens/月，写 var/token_budget.json；留空即清除）
    POST /api/model/usage/clear  清空本地用量账本

设计边界：识图只在服务端发生，页面不碰模型密钥。没有密钥时自动回放仓库里的
观察缓存（公开集 64 单元都能命中），结论与在线识图一致。
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
import zipfile
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from xml.etree.ElementTree import ParseError

HERE = Path(__file__).resolve().parent
ROOT = HERE
sys.path.insert(0, str(ROOT))
import case_store
import shot_guide
import gap_ledger
import dashboard
import ingest
import plugin_registry as registry
import model_settings
try:
    model_settings.apply()   # 进程启动就把 config.local.json 里的网关写进环境，子进程/体检也能用
except Exception as _err:  # noqa: BLE001
    sys.stderr.write("读取本地网关配置失败：%s\n" % _err)
import precheck
from plugins.loader import registry as load_evaluators
from plugins.runner import run_plugin
POLICY = ROOT / "policy"
sys.path.insert(0, str(POLICY / "engine"))
MIME_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}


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
MANIFEST = {}          # main() 里填充；handle_audit 用它回报识图来源
POLICIES = json.loads((ARTIFACTS / "engine" / "policy.json").read_text(encoding="utf-8"))
CACHE_DIR = ARTIFACTS / ".observe_cache"
MODEL_CONFIG = {}
_cfg = ARTIFACTS / "engine" / "model_config.json"
if _cfg.is_file():
    MODEL_CONFIG = json.loads(_cfg.read_text(encoding="utf-8"))


def canon(obj):
    """与前端 canonJson 同样的规范化：键排序、无空格、保留中文。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()



# ---------- 激活与回滚：活动指针 / 候选 / 回滚点 ----------
ACT_FILE = ROOT / "state" / "activation.json"


def _vkey(ver):
    try:
        return tuple(int(x) for x in str(ver).split("."))
    except Exception:
        return (0,)


def _act_load():
    try:
        return json.loads(ACT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _act_save(state):
    ACT_FILE.parent.mkdir(parents=True, exist_ok=True)
    ACT_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _rule_versions():
    out = {}
    for key in POLICIES:
        rid, ver = key.split("@", 1)
        out.setdefault(rid, []).append(ver)
    return {rid: sorted(vers) for rid, vers in out.items()}


def _active_versions():
    """读激活状态：每条规则当前活动版本。没写过状态就取最低版本（线上件）。"""
    state = _act_load()
    active = state.get("active") or {}
    out = {}
    for rid, vers in _rule_versions().items():
        out[rid] = (active.get(rid) or {}).get("version") or vers[0]
    return out


def _build_entry(key):
    policy = POLICIES.get(key)
    if not policy:
        return None
    return {"version": key.split("@", 1)[1],
            "sha256": sha256_text(canon(policy)),
            "artifact_version": (policy.get("artifact") or {}).get("version")}


REGRESSION_DIR = ROOT / "state" / "regression"
REGRESSION_LIMIT = 8


def _regression_test_set():
    """固定回归集：同一批材料 + 申报，取件库里最早的前 N 组（内容签名去重）。"""
    picked, seen = [], set()
    for path in sorted((ROOT / "cases").glob("*/case.json")):
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        shas = [m.get("sha256") for m in (case.get("materials") or []) if m.get("sha256")]
        if not shas:
            continue
        decl = case.get("declaration") or {}
        sig = sha256_text(canon({"materials": sorted(shas), "declaration": decl}))
        if sig in seen:
            continue
        seen.add(sig)
        picked.append({"case_id": case.get("case_id"), "materials": sorted(shas),
                       "declaration": decl, "sig": sig})
        if len(picked) >= REGRESSION_LIMIT:
            break
    return {"cases": picked,
            "signature": sha256_text(canon([x["sig"] for x in picked])) if picked else ""}


def _routing_states(rid, ver, cases):
    policy = POLICIES.get("%s@%s" % (rid, ver))
    if not policy:
        return None
    return [{"case_id": c["case_id"], "materials": c["materials"],
             "state": _applies(policy, c["declaration"])} for c in cases]


def _regression_path(rid, ver):
    return REGRESSION_DIR / ("%s@%s.json" % (rid, ver))


PUBLIC_INPUTS = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集" / "inputs"


def _public_tasks(rid, ver, limit=10):
    path = PUBLIC_INPUTS / "audit_inputs.jsonl"
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            task = json.loads(line)
        except ValueError:
            continue
        if task.get("rule_id") == rid and str(task.get("rule_version")) == str(ver):
            out.append(task)
        if len(out) >= limit:
            break
    return out


def _run_engine(inputs, out, gaps, obs=None, facts=None):
    cmd = [sys.executable, "-B", str(POLICY / "app.py"), "infer",
           "--input", str(inputs), "--artifacts", str(overlay_artifacts_dir()),
           "--out", str(out), "--gaps", str(gaps)]
    if obs is not None:
        cmd += ["--obs", str(obs)]
    if facts is not None:
        cmd += ["--facts", str(facts)]
    proc = subprocess.run(cmd, cwd=str(POLICY), capture_output=True, text=True, timeout=600)
    if proc.returncode != 0 or not Path(out).is_file():
        raise RuntimeError((proc.stderr or proc.stdout or "regression infer 失败").strip()[-600:])
    rows = {}
    for line in Path(out).read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            rows[row["audit_unit_id"]] = row
    return rows


def _label_regression(rid, base_ver, cand_ver):
    """结论级回归：同一批材料、同一次观察，换候选规则重判。公开集 10 个单元。

    基线跑一遍拿到 facts（缓存回放），候选只换规则、喂同一份 facts，不重新看图。
    跑不通就返回 None，由路由回归单独兜底，并在报告里写明未覆盖。
    """
    tasks = _public_tasks(rid, base_ver)
    if not tasks:
        return None
    tag = "%s_%s" % (rid, uuid.uuid4().hex[:8])
    base_in = PUBLIC_INPUTS / ("_reg_%s_base.jsonl" % tag)
    cand_in = PUBLIC_INPUTS / ("_reg_%s_cand.jsonl" % tag)
    work = Path(tempfile.mkdtemp(prefix="o2reg_"))
    try:
        base_in.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in tasks),
                           encoding="utf-8")
        cand_tasks = [dict(t, rule_version=cand_ver) for t in tasks]
        cand_in.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in cand_tasks),
                           encoding="utf-8")
        base_rows = _run_engine(base_in, work / "base_out.jsonl", work / "base_gaps.jsonl",
                                obs=work / "base_obs.jsonl")
        obs = []
        if (work / "base_obs.jsonl").is_file():
            obs = [json.loads(x) for x in (work / "base_obs.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        if not obs or not all(o.get("facts") for o in obs):
            return None
        (work / "facts.jsonl").write_text("".join(json.dumps(
            {"audit_unit_id": o["audit_unit_id"], "facts": o.get("facts") or {},
             "evidence": o.get("evidence") or []}, ensure_ascii=False) + "\n" for o in obs),
            encoding="utf-8")
        cand_rows = _run_engine(cand_in, work / "cand_out.jsonl", work / "cand_gaps.jsonl",
                                facts=work / "facts.jsonl")
        flips = []
        for uid, b in base_rows.items():
            c = cand_rows.get(uid) or {}
            if b.get("label") != c.get("label"):
                flips.append({"unit": uid[:12], "from": b.get("label"), "to": c.get("label"),
                              "reason": (c.get("reason") or "")[:60]})
        return {"set": "公开开发集 · 同材料同观察", "size": len(base_rows),
                "flips": len(flips), "deltas": flips,
                "ran_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    except Exception as err:  # noqa: BLE001
        sys.stderr.write("label regression 跳过：%s\n" % str(err)[:200])
        return None
    finally:
        for path in (base_in, cand_in):
            try:
                path.unlink()
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)


def _regression_build(rid, base_ver, cand_ver):
    test_set = _regression_test_set()
    base = _routing_states(rid, base_ver, test_set["cases"])
    cand = _routing_states(rid, cand_ver, test_set["cases"])
    if base is None or cand is None:
        raise ValueError("没有这个规则版本：%s@%s / %s@%s" % (rid, base_ver, rid, cand_ver))
    deltas = [{"case_id": b["case_id"], "materials": b["materials"][:1],
               "from": b["state"], "to": c["state"]}
              for b, c in zip(base, cand) if b["state"] != c["state"]]
    label = _label_regression(rid, base_ver, cand_ver)
    all_deltas = list(deltas)
    if label:
        all_deltas += [{"kind": "label", **d} for d in label.get("deltas") or []]
    report = {
        "schema": "regression-1",
        "rule": rid,
        "baseline_version": str(base_ver),
        "candidate_version": str(cand_ver),
        "baseline_sha": (_build_entry("%s@%s" % (rid, base_ver)) or {}).get("sha256"),
        "candidate_sha": (_build_entry("%s@%s" % (rid, cand_ver)) or {}).get("sha256"),
        "coverage": "routing+label" if label else "routing",
        "coverage_note": ("同一批材料与申报：路由判定 + 公开集 %d 个单元同观察换规则重判的结论" % label["size"])
                         if label else
                         "只比同一批材料与申报的路由判定（适用/不适用/条件未知）；结论级回归本次未能回放",
        "set": {"signature": test_set["signature"],
                "cases": [c["case_id"] for c in test_set["cases"]],
                "size": len(test_set["cases"]),
                "materials": len({m for c in test_set["cases"] for m in c["materials"]})},
        "rows": [{"case_id": b["case_id"], "from": b["state"], "to": c["state"]} for b, c in zip(base, cand)],
        "routing": {"deltas": deltas, "regressions": len(deltas)},
        "label": label,
        "deltas": all_deltas,
        "regressions": len(all_deltas),
        "ran_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "by": "server",
    }
    REGRESSION_DIR.mkdir(parents=True, exist_ok=True)
    _regression_path(rid, cand_ver).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _regression_ensure(rid, base_ver, cand_ver):
    """有可用报告就复用（sha 与集合签名都对得上），否则现算一份。"""
    report = None
    path = _regression_path(rid, cand_ver)
    if path.is_file():
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = None
    if report:
        set_sig = _regression_test_set()["signature"]
        cur_sha = (_build_entry("%s@%s" % (rid, cand_ver)) or {}).get("sha256")
        if (report.get("candidate_sha") == cur_sha
                and (report.get("set") or {}).get("signature") == set_sig
                and report.get("baseline_version") == str(base_ver)):
            return report
    return _regression_build(rid, base_ver, cand_ver)


def _regression_lazy(rid, base_ver, cand_ver):
    """打开页面时就算一次回归，免得候选显示“未跑”、点了激活才知道。"""
    try:
        _regression_ensure(rid, base_ver, cand_ver)
    except (ValueError, RuntimeError, OSError):
        return None
    return _regression_summary(rid, cand_ver)


def _regression_summary(rid, ver):
    path = _regression_path(rid, ver)
    if not path.is_file():
        return None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    lab = report.get("label") or None
    return {"regressions": report.get("regressions"),
            "size": (report.get("set") or {}).get("size"),
            "materials": (report.get("set") or {}).get("materials"),
            "coverage": report.get("coverage"), "ran_at": report.get("ran_at"),
            "baseline_version": report.get("baseline_version"),
            "label": {"size": lab.get("size"), "flips": lab.get("flips")} if lab else None,
            "deltas": report.get("deltas") or []}


def handle_regression(body):
    rid = str(body.get("rule") or "")
    ver = str(body.get("version") or "")
    baseline = str(body.get("baseline") or (_active_versions().get(rid) or ""))
    if rid not in _rule_versions() or ver not in _rule_versions()[rid]:
        return 400, {"ok": False, "error": "没有这个规则版本：%s@%s" % (rid, ver)}
    try:
        report = _regression_ensure(rid, baseline, ver) if not body.get("fresh") else _regression_build(rid, baseline, ver)
    except ValueError as err:
        return 400, {"ok": False, "error": str(err)}
    return 200, {"ok": True, "report": report}


def activation_payload():
    state = _act_load()
    rv = _rule_versions()
    active = state.get("active") or {}
    baseline = state.get("baseline") or {}
    rows = []
    if not active:
        for rid, vers in rv.items():
            active[rid] = {"version": vers[0], "at": None, "by": "initial"}
            baseline.setdefault(rid, vers[0])
    for rid in sorted(rv):
        cur = active.get(rid) or {"version": rv[rid][0]}
        cur_entry = _build_entry(rid + "@" + cur["version"]) or {}
        cands = []
        for ver in reversed(rv[rid]):
            if ver == cur["version"] or _vkey(ver) <= _vkey(cur["version"]):
                continue  # 只把“比活动版本更新”的算候选；旧的留给回滚点
            e = _build_entry(rid + "@" + ver) or {}
            e["version"] = ver
            e["regression"] = _regression_summary(rid, ver) or _regression_lazy(rid, cur["version"], ver)
            cands.append(e)
        rows.append({"rule": rid, "versions": rv[rid],
                     "active": {"version": cur["version"], "at": cur.get("at"),
                                "by": cur.get("by"),
                                "sha256": cur_entry.get("sha256"),
                                "artifact_version": cur_entry.get("artifact_version")},
                     "baseline": baseline.get(rid) or rv[rid][0],
                     "candidates": cands})
    history = (state.get("history") or [])[-60:]
    return {"ok": True, "rows": rows, "history": history,
            "active_count": len(rows),
            "candidate_count": sum(len(r["candidates"]) for r in rows),
            "manifest_sha256": build_manifest().get("manifest_sha256")}


def activation_activate(body):
    rid = str(body.get("rule") or "")
    ver = str(body.get("version") or "")
    rv = _rule_versions()
    if rid not in rv or ver not in rv[rid]:
        return 400, {"ok": False, "error": "没有这个规则版本：%s@%s" % (rid, ver)}
    state = _act_load()
    active = state.get("active") or {}
    baseline = state.get("baseline") or {}
    if not active:
        for r, vers in rv.items():
            active[r] = {"version": vers[0], "at": None, "by": "initial"}
            baseline.setdefault(r, vers[0])
    before = active.get(rid) or {"version": rv[rid][0]}
    if before["version"] == ver:
        return 409, {"ok": False, "error": "这个版本已经是活动版本"}
    entry = _build_entry(rid + "@" + ver) or {}
    try:
        report = _regression_ensure(rid, before["version"], ver)
    except ValueError as err:
        return 500, {"ok": False, "error": "回归报告算不出来：%s" % err}
    force = bool(body.get("force"))
    if report.get("regressions") and not force:
        lab = report.get("label") or {}
        return 409, {"ok": False, "gate": "regression",
                     "error": "同一批材料有 %s 项差异%s，未切指针"
                              % (report.get("regressions"),
                                 ("（含结论级 %s 处翻盘）" % lab.get("flips")) if lab.get("flips") else ""),
                     "regression": report}
    active[rid] = {"version": ver, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "by": body.get("by") or "platform"}
    state["active"] = active
    state["baseline"] = baseline
    hist = state.get("history") or []
    hist.append({"action": "activate", "rule": rid, "from": before["version"], "to": ver,
                 "from_sha": (_build_entry(rid + "@" + before["version"]) or {}).get("sha256"),
                 "to_sha": entry.get("sha256"),
                 "at": active[rid]["at"], "by": body.get("by") or "platform",
                 "force": force, "reason": body.get("reason") or "",
                 "regression": {"size": (report.get("set") or {}).get("size"),
                                "materials": (report.get("set") or {}).get("materials"),
                                "regressions": report.get("regressions"),
                                "coverage": report.get("coverage"),
                                "label": ({"size": (report.get("label") or {}).get("size"),
                                           "flips": (report.get("label") or {}).get("flips")}
                                          if report.get("label") else None),
                                "set_signature": (report.get("set") or {}).get("signature")}})
    state["history"] = hist[-200:]
    _act_save(state)
    return 200, {"ok": True, "rule": rid, "from": before["version"], "to": ver,
                 "sha256": entry.get("sha256"),
                 "from_sha": (_build_entry("%s@%s" % (rid, before["version"])) or {}).get("sha256"),
                 "regression": {"size": (report.get("set") or {}).get("size"),
                                "materials": (report.get("set") or {}).get("materials"),
                                "regressions": report.get("regressions"),
                                "coverage": report.get("coverage")},
                 "force": force, "payload": activation_payload()}


def activation_rollback(body):
    rid = str(body.get("rule") or "")
    state = _act_load()
    active = state.get("active") or {}
    baseline = state.get("baseline") or {}
    hist = state.get("history") or []
    rv = _rule_versions()
    if not rid:
        last = next((h for h in reversed(hist) if h.get("action") == "activate" or h.get("action") == "rollback"), None)
        rid = last["rule"] if last else sorted(active)[0]
    if rid not in rv:
        return 400, {"ok": False, "error": "没有这条规则：%s" % rid}
    cur = active.get(rid) or {"version": rv[rid][0]}
    # 一键退回：优先退到上一次激活前的版本，没有就回 baseline
    target = None
    for h in reversed(hist):
        if h.get("rule") == rid and h.get("action") == "activate" and h.get("to") == cur["version"]:
            target = h.get("from")
            break
    if not target:
        target = baseline.get(rid) or rv[rid][0]
    if target == cur["version"]:
        return 409, {"ok": False, "error": "已经在回滚点，无需再退"}
    entry = _build_entry(rid + "@" + target) or {}
    active[rid] = {"version": target, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "by": body.get("by") or "platform"}
    state["active"] = active
    hist.append({"action": "rollback", "rule": rid, "from": cur["version"], "to": target,
                 "gate": "bypass (回滚不受门禁限制)",
                 "from_sha": (_build_entry(rid + "@" + cur["version"]) or {}).get("sha256"),
                 "to_sha": entry.get("sha256"), "at": active[rid]["at"],
                 "by": body.get("by") or "platform", "reason": body.get("reason") or ""})
    state["history"] = hist[-200:]
    _act_save(state)
    return 200, {"ok": True, "rule": rid, "from": cur["version"], "to": target,
                 "sha256": entry.get("sha256"), "payload": activation_payload()}

BUILD_JOBS = Path(os.environ.get("O2_BUILD_JOBS_DIR") or ROOT / "var" / "build-jobs")


def run_rule_build(rule_key):
    if rule_key not in POLICIES:
        return 400, {"ok": False, "error": "请选择已登记的规则版本"}
    demo = find_package() / "04_最小对接样例"
    job_id = "B-" + uuid.uuid4().hex[:12]
    home = BUILD_JOBS / job_id
    home.mkdir(parents=True)
    out = home / "artifact"
    args = [sys.executable, "-B", str(POLICY / "app.py"), "build", "--rules", str(demo / "rules.jsonl"),
            "--config", str(demo / "config.json"), "--out", str(out), "--only-rule", rule_key]
    job = {"job_id": job_id, "rule_key": rule_key, "command": shlex.join(args),
           "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "status": "failed"}
    started = time.monotonic()
    log = home / "build.log"
    try:
        with log.open("w", encoding="utf-8") as stream:
            proc = subprocess.run(args, stdout=stream, stderr=subprocess.STDOUT, timeout=60)
        job["exit_code"] = proc.returncode
        if proc.returncode:
            raise ValueError("构建进程失败，请查看日志")
        manifest_path = out / "artifact_manifest.json"
        entries = json.loads(manifest_path.read_text(encoding="utf-8"))["entries"]
        if len(entries) != 1 or f"{entries[0]['rule_id']}@{entries[0]['rule_version']}" != rule_key:
            raise ValueError("产物清单与本次规则版本不一致")
        entry = entries[0]
        from policy.artifact_hash import path_digest
        if path_digest(out / entry["path"]) != entry["sha256"]:
            raise ValueError("构建产物与清单 SHA-256 不一致")
        job.update(status="completed", artifact=entry, manifest=str(manifest_path))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        job["error"] = "构建超时" if isinstance(error, subprocess.TimeoutExpired) else str(error)
    job["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    job["log"] = log.read_text(encoding="utf-8", errors="replace")[-6000:] if log.is_file() else ""
    receipt = home / "job.tmp"
    receipt.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    receipt.replace(home / "job.json")
    return 200, {"ok": True, "job": job}



# ---------- 契约自检 L-FUNC-01~16 ----------
LFUNC_OUT = ROOT / "output" / "lfunc_report.json"
LFUNC_CLI = ROOT / "tools" / "lfunc_check.py"


def lfunc_payload(run=False):
    """读自检报告；没有、太旧或要求重跑时现场跑一遍（约 3 秒）。"""
    fresh = LFUNC_OUT.is_file() and (time.time() - LFUNC_OUT.stat().st_mtime) < 300
    if run or not fresh:
        proc = subprocess.run([sys.executable, "-B", str(LFUNC_CLI), "--json"],
                              cwd=str(ROOT), capture_output=True, text=True, timeout=300)
        if not LFUNC_OUT.is_file():
            return {"ok": False, "error": "自检没出报告：%s"
                    % (proc.stderr or proc.stdout or "")[-400:]}
    try:
        return json.loads(LFUNC_OUT.read_text(encoding="utf-8"))
    except ValueError:
        return {"ok": False, "error": "自检报告不是合法 JSON"}



# ---------- 规则导入 / 构建 / 异常演练（P-UX-01、P-UX-03） ----------
RULE_STATE = ROOT / "state" / "rules.json"
RULE_PACK = ROOT / "O2_AI商品审核官_资料包" / "01_规则包"
DEV_PACK = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集"
RULE_ID = re.compile(r"^[A-Z]\d{3}$")
RULE_VER = re.compile(r"^\d+\.\d+$")


def _rule_state():
    try:
        return json.loads(RULE_STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"imported": {}, "builds": {}, "runs": []}


def _rule_save(state):
    RULE_STATE.parent.mkdir(parents=True, exist_ok=True)
    RULE_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def validate_rule(row, line=None):
    """导入校验：只查“能不能成为一条规则”，口径完整度留给构建阶段。"""
    errs = []
    if not isinstance(row, dict):
        return ["不是 JSON 对象"]
    rid = str(row.get("rule_id") or row.get("rule") or "").strip()
    ver = str(row.get("version") or row.get("rule_version") or "").strip()
    if not rid:
        errs.append("缺规则 ID")
    elif not RULE_ID.match(rid):
        errs.append("规则 ID 格式不对：%s" % rid)
    if not ver:
        errs.append("缺版本")
    elif not RULE_VER.match(ver):
        errs.append("版本号格式不对：%s" % ver)
    if not str(row.get("title") or "").strip():
        errs.append("缺标题")
    if not str(row.get("rule_text") or row.get("text") or "").strip():
        errs.append("缺规则原文")
    return errs


def rules_import(body):
    """按行导入：逐行给行号和原因，合法的照常入库，一条坏行不连坐。"""
    text = body.get("text")
    source = body.get("source") or "手工粘贴"
    if body.get("catalog"):
        text = rules_catalog_text()
        source = "规则包 · 进阶规则60条 + 基础规则 B001"
    lines = [ln for ln in str(text or "").splitlines() if ln.strip()]
    if not lines:
        return 400, {"ok": False, "error": "没有内容"}
    state = _rule_state()
    imported = state.get("imported") or {}
    rows, okn, bad = [], 0, 0
    for i, line in enumerate(lines, 1):
        try:
            row = json.loads(line)
        except ValueError:
            rows.append({"line": i, "rule": None, "ok": False, "errors": ["不是合法 JSON"]})
            bad += 1
            continue
        errs = validate_rule(row)
        rid = str(row.get("rule_id") or row.get("rule") or "").strip()
        ver = str(row.get("version") or row.get("rule_version") or "").strip()
        key = "%s@%s" % (rid, ver)
        note = None
        if not errs and key in POLICIES:
            note = "成活 · 规则包同版本，登记不覆盖"
        if not errs:
            imported[key] = {"rule_id": rid, "version": ver,
                             "title": str(row.get("title") or ""),
                             "rule_text": str(row.get("rule_text") or row.get("text") or ""),
                             "family": row.get("rule_family") or row.get("family") or "",
                             "conditions": row.get("conditions") or row.get("policy_params") or None,
                             "no_conditions": bool(row.get("no_conditions")),
                             "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": source}
            okn += 1
        else:
            bad += 1
        rows.append({"line": i, "rule": rid or None, "ok": not errs, "errors": errs,
                     "note": note})
    state["imported"] = imported
    state["runs"] = (state.get("runs") or [])[-100:] + [{
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "import", "source": source,
        "lines": len(lines), "ok": okn, "failed": bad}]
    _rule_save(state)
    return 200, {"ok": True, "lines": len(lines), "imported": okn, "failed": bad,
                 "rows": rows, "head": rows[:24]}


def rules_catalog_text():
    parts = []
    adv = RULE_PACK / "进阶规则60条.jsonl"
    if adv.is_file():
        parts.append(adv.read_text(encoding="utf-8").strip())
    for name in ("基础规则B001_3.0.json", "基础规则B001_3.1.json"):
        path = RULE_PACK / name
        if path.is_file():
            parts.append(json.dumps(json.loads(path.read_text(encoding="utf-8")),
                                    ensure_ascii=False))
    return "\n".join(p for p in parts if p)


def _conditions_of(rule):
    for field in ("conditions", "policy_params", "thresholds", "pass_condition", "reject"):
        if rule.get(field):
            return rule[field]
    if rule.get("no_conditions"):
        return None
    # 导入规则只带原文时，口径按同键已构建产物对齐（构建 = 原文 + 口径）
    policy = POLICIES.get("%s@%s" % (rule.get("rule_id"), rule.get("version"))) or {}
    return policy.get("policy_params")


def rules_build(body):
    """编译一条导入规则：分步记状态，失败停在具体那一步。"""
    rid = str(body.get("rule_id") or body.get("rule") or "")
    ver = str(body.get("version") or body.get("rule_version") or "")
    state = _rule_state()
    rule = (state.get("imported") or {}).get("%s@%s" % (rid, ver))
    if not rule:
        return 404, {"ok": False, "error": "没有这条导入规则：%s@%s" % (rid, ver)}
    steps = []

    def run_step(name, fn):
        started = time.time()
        try:
            detail = fn()
            steps.append({"step": name, "ok": True, "ms": round((time.time() - started) * 1000, 1),
                          "detail": detail})
            return True
        except ValueError as err:
            steps.append({"step": name, "ok": False, "ms": round((time.time() - started) * 1000, 1),
                          "error": str(err)})
            return False

    def check_fields():
        errs = validate_rule({"rule_id": rid, "version": ver,
                              "title": rule.get("title"), "rule_text": rule.get("rule_text")})
        if errs:
            raise ValueError("字段不全：" + "；".join(errs))
        return "规则 ID / 版本 / 标题 / 原文齐"

    def check_conditions():
        cond = _conditions_of(rule)
        if not cond:
            raise ValueError("没有判定条件，无法编译口径（缺 pass/reject/ambiguous 或 policy_params）")
        return "判定条件 %d 项" % (len(cond) if isinstance(cond, (list, dict)) else 1)

    def compile_artifact():
        payload = {"rule_id": rid, "rule_version": ver, "title": rule.get("title"),
                   "rule_text_sha256": sha256_text(rule.get("rule_text") or ""),
                   "conditions": _conditions_of(rule),
                   "artifact": {"version": "%s-%s-imported-v1" % (rid.lower(), ver)}}
        return payload

    def write_artifact():
        payload = compile_artifact()
        folder = ROOT / "state" / "builds"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / ("%s_%s.json" % (rid, ver))
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        path.write_text(text, encoding="utf-8")
        return {"sha256": sha256_text(text), "path": str(path.relative_to(ROOT)),
                "artifact_version": payload["artifact"]["version"]}

    for name, fn in (("校验字段", check_fields), ("编译口径", check_conditions),
                     ("生成产物", compile_artifact), ("落盘并算摘要", write_artifact)):
        if not run_step(name, fn):
            break
    ok = all(st["ok"] for st in steps) and len(steps) == 4
    key = "%s@%s" % (rid, ver)
    if ok:
        _publish_overlay(rid, ver, rule, _conditions_of(rule))
    build = {"status": "ok" if ok else "error", "steps": steps,
             "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "sha256": steps[-1].get("detail", {}).get("sha256") if ok else None,
             "failed_step": next((st["step"] for st in steps if not st["ok"]), None)}
    builds = state.get("builds") or {}
    builds[key] = build
    state["builds"] = builds
    state["runs"] = (state.get("runs") or [])[-100:] + [{
        "at": build["at"], "kind": "build", "rule": key,
        "status": build["status"], "failed_step": build["failed_step"]}]
    _rule_save(state)
    return 200, {"ok": ok, "rule": key, **build}


def _demo_import_bad():
    """演练：62 行里故意掺 2 条坏行，看行号 + 原因，合法的照常入库。"""
    lines = rules_catalog_text().splitlines()
    good = [ln for ln in lines if ln.strip()]
    bad_title = json.loads(good[7])
    bad_title.pop("title", None)
    bad_ver = json.loads(good[19])
    bad_ver["version"] = "3.x"
    demo = good[:7] + [json.dumps(bad_title, ensure_ascii=False)] + good[7:19] \
        + [json.dumps(bad_ver, ensure_ascii=False)] + good[19:]
    code, payload = rules_import({"text": "\n".join(demo), "source": "演练 · 掺 2 条坏行"})
    return code, {"scenario": "import_bad",
                  "lines": payload["lines"], "imported": payload["imported"],
                  "failed": payload["failed"], "rows": payload["rows"],
                  "head": payload["head"],
                  "failures": [r for r in payload["rows"] if not r["ok"]], "ok": True}


def _demo_build_fail():
    """演练：先少一份判定条件 -> 构建失败停在具体步骤；补齐后重试成功。"""
    rid, ver = "R003", "3.0"
    base = None
    for line in rules_catalog_text().splitlines():
        row = json.loads(line)
        if row.get("rule_id") == rid and str(row.get("version")) == ver:
            base = row
            break
    if base is None:
        return 404, {"ok": False, "error": "规则包里没有 R003@3.0"}
    stripped = {k: v for k, v in base.items()
                if k not in ("conditions", "policy_params", "thresholds", "pass_condition")}
    stripped["no_conditions"] = True
    rules_import({"text": json.dumps(stripped, ensure_ascii=False), "source": "演练 · 故意缺条件"})
    code, first = rules_build({"rule_id": rid, "version": ver})
    rules_import({"text": json.dumps(base, ensure_ascii=False), "source": "演练 · 补齐条件后重导"})
    code2, second = rules_build({"rule_id": rid, "version": ver})
    return 200, {"scenario": "build_fail", "rule": "%s@%s" % (rid, ver),
                 "first": {"ok": first.get("ok"), "steps": first.get("steps"),
                           "failed_step": first.get("failed_step")},
                 "retry": {"ok": second.get("ok"), "steps": second.get("steps"),
                           "sha256": second.get("sha256")}, "ok": bool(second.get("ok"))}


def _demo_plugin_fail():
    """演练：一个插件崩溃，框架记 plugin_error，其余插件照跑、结论不改。"""
    import shutil
    tmp = ROOT / "state" / "demo_plugins"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(ROOT / "plugins", tmp,
                    ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"))
    folder = tmp / "demo.crash"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps({
        "plugin_id": "demo.crash", "plugin_version": "1.0.0",
        "input_schema_version": "1.3.1", "module": "crash_plugin",
        "function": "evaluate", "summary": "演练用：调用即抛异常", "reads": []},
        ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "crash_plugin.py").write_text(
        "def evaluate(*a, **kw):\n    raise RuntimeError('演练：插件内部崩了')\n", encoding="utf-8")
    refs = DEV_PACK / "reference_predictions.jsonl"
    rows = [json.loads(ln) for ln in refs.read_text(encoding="utf-8").splitlines() if ln.strip()][:4]
    work = ROOT / "state" / "demo_runs"
    work.mkdir(parents=True, exist_ok=True)
    outs = work / "plugin_demo_out.jsonl"
    outs.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                    encoding="utf-8")
    small_refs = work / "plugin_demo_ref.jsonl"
    small_refs.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                          encoding="utf-8")
    out_json = work / "plugin_demo_report.json"
    cmd = [sys.executable, "-B", str(tmp / "evaluate_cli.py"), "--plugin", "all",
           "--inputs", str(DEV_PACK / "inputs" / "audit_inputs.jsonl"),
           "--outputs", str(outs), "--references", str(small_refs),
           "--assets-root", str(DEV_PACK / "inputs" / "assets"), "--ocr", "off",
           "--out", str(out_json)]
    proc = subprocess.run(cmd, cwd=str(tmp), capture_output=True, text=True, timeout=180)
    if not out_json.is_file():
        return 500, {"ok": False, "error": (proc.stderr or proc.stdout)[-400:]}
    report = json.loads(out_json.read_text(encoding="utf-8"))
    crash = (report.get("plugins") or {}).get("demo.crash") or {}
    quality = ((report.get("plugins") or {}).get("o2.quality") or {}).get("report") or {}
    return 200, {"scenario": "plugin_fail", "ok": True,
                 "plugin": "demo.crash",
                 "error_code": (crash.get("meta") or {}).get("error_code"),
                 "errors": (crash.get("report") or {}).get("errors"),
                 "quality_accuracy": (quality.get("metrics") or {}).get("accuracy"),
                 "quality_all": ((quality.get("metrics") or {}).get("counts") or {}).get("all"),
                 "others_continue": bool(quality.get("metrics"))}


def demo_scenario(body):
    name = str(body.get("name") or "")
    if name == "import_bad":
        return _demo_import_bad()
    if name == "build_fail":
        return _demo_build_fail()
    if name == "plugin_fail":
        return _demo_plugin_fail()
    return 400, {"ok": False, "error": "不认识的场景：%s" % name}



# ---------- 导入规则接入审核：覆盖层 ----------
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


def _publish_overlay(rid, ver, rule, cond):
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


PACKAGE_DIR = find_package()
BATCHES = {}
if PACKAGE_DIR:
    PUB = PACKAGE_DIR / "03_公开开发集"
    BATCHES["public"] = {
        "label": "公开开发集 64 单元",
        "inputs": PUB / "inputs" / "audit_inputs.jsonl",
        "references": PUB / "references" / "audit_gold.jsonl",
        "assets_root": PUB / "inputs",
        "outputs_prefix": "公开集64单元_当前评估_",
    }
PLUGIN_IDS = ("o2.quality", "o2.evidence")
PLUGIN_ALIAS = {"quality": "o2.quality", "evidence": "o2.evidence"}


def plugin_switches(body):
    flags = body.get("plugins", {})
    if not isinstance(flags, dict):
        raise ValueError("插件开关必须是对象")
    switches = {}
    for pid, value in flags.items():
        name = PLUGIN_ALIAS.get(pid, pid)
        if name not in PLUGIN_IDS or type(value) is not bool or name in switches:
            raise ValueError(f"无效的插件开关：{pid}")
        switches[name] = value
    role = body.get("plugin_role", "platform")
    if role not in ("platform", "merchant"):
        raise ValueError("插件角色无效")
    for item in registry.snapshot(role)["platform"]:
        pid = item["plugin_id"]
        if pid in PLUGIN_IDS:
            field = "local_enabled" if role == "merchant" else "enabled"
            if not item.get(field, True):
                switches[pid] = False
    return switches



def handle_evaluate(body):
    """用当前产物跑一批预测，再把本轮结果交给评分插件。"""
    name = body.get("batch") or "public"
    spec = BATCHES.get(name)
    if not spec:
        return 400, {"ok": False, "error": "没有这个批次：%s" % name,
                     "batches": [{"id": k, "label": v["label"]} for k, v in BATCHES.items()]}
    try:
        disabled = [pid for pid, on in plugin_switches(body).items() if not on]
    except ValueError as error:
        return 400, {"ok": False, "error": str(error)}

    runs_dir = ROOT / "output" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"{datetime.now():%Y%m%d_%H%M%S_%f}_{uuid.uuid4().hex[:12]}"
    outputs = runs_dir / f"{spec['outputs_prefix']}{run_id}.jsonl"
    out = runs_dir / f"插件评测_实时_{run_id}.json"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=runs_dir, prefix=".evaluate-") as tmp:
        work = Path(tmp)
        predictions = work / outputs.name
        report_path = work / out.name
        artifacts = overlay_artifacts_dir(work / "artifacts")
        env = os.environ.copy()
        env.setdefault("O2_OBSERVE_CACHE", str(CACHE_DIR))
        env.setdefault("O2_BBOX_CACHE", str(ARTIFACTS / ".bbox_cache"))
        env.setdefault("O2_OBSERVE_CONCURRENCY", "8")
        infer = [sys.executable, "-B", str(POLICY / "app.py"), "infer",
                 "--input", str(spec["inputs"]), "--artifacts", str(artifacts),
                 "--out", str(predictions)]
        proc = subprocess.run(infer, cwd=POLICY, env=env, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not predictions.is_file():
            return 500, {"ok": False, "error": "当前公开集重跑失败",
                         "stderr": (proc.stderr or proc.stdout).strip()[-800:]}

        cmd = [sys.executable, "-B", str(ROOT / "plugins" / "evaluate_cli.py"),
               "--plugin", "all", "--inputs", str(spec["inputs"]), "--outputs", str(predictions),
               "--references", str(spec["references"]), "--out", str(report_path),
               "--assets-root", str(spec["assets_root"]),
               "--artifact-manifest", str(artifacts / "artifact_manifest.json"),
               "--policy-bundle", str(artifacts / "engine" / "policy.json")]
        if disabled:
            cmd += ["--disable", ",".join(disabled)]
        proc = subprocess.run(cmd, cwd=ROOT / "plugins", capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not report_path.is_file():
            return 500, {"ok": False, "error": "当前公开集评分失败",
                         "stderr": (proc.stderr or proc.stdout).strip()[-800:]}
        report = json.loads(report_path.read_text(encoding="utf-8"))
        predictions.replace(outputs)
        report_path.replace(out)
    duration_ms = round((time.monotonic() - started) * 1000, 1)
    disabled_report = report.get("disabled") or {}
    runs = report.get("plugins") or {}
    invocations = {pid: 0 for pid in report.get("summary", {})}
    for pid, run in runs.items():
        invocations[pid] = int(((run.get("meta") or {}).get("invocations")) or 0)
    for pid, skip in disabled_report.items():
        invocations[pid] = int((skip or {}).get("invocations") or 0)
    warnings = [e.get("code") for item in (report.get("summary") or {}).values()
                for e in item.get("errors") or []]
    for run in runs.values():
        code = (run.get("meta") or {}).get("error_code")
        if code:
            warnings.append(code)
    return 200, {
        "ok": True,
        "batch": {"id": name, "label": spec["label"],
                  "inputs": spec["inputs"].name, "outputs": outputs.name,
                  "units": (report.get("inputs") or {}).get("counts", {}).get("inputs")},
        "duration_ms": duration_ms,
        "report_file": str(out.relative_to(ROOT)),
        "report": report,
        # 每个插件本轮被调了几次：禁用的记 0，不假装跑过
        "invocations": invocations,
        "disabled": {pid: (v or {}).get("reason") for pid, v in disabled_report.items()},
        "unavailable": [pid for pid in PLUGIN_IDS if pid not in runs and pid not in disabled_report],
        "warnings": [w for w in warnings if w],
    }


def write_materials(materials, workdir):
    """前端给的是 base64（不是 data_url），落盘后返回任务材料列表。"""
    out = []
    (workdir / "assets").mkdir(parents=True, exist_ok=True)
    for i, m in enumerate(materials, 1):
        payload = m.get("bytes") or ""
        mime = (m.get("media_type") or "image/png").split(";")[0]
        if not payload:
            raise ValueError("材料缺少字节内容")
        ext = MIME_EXT.get(mime, ".png")
        name = f"m{i}{ext}"
        (workdir / "assets" / name).write_bytes(base64.b64decode(payload))
        out.append({
            "material_id": m.get("id") or ("m" + uuid.uuid4().hex[:12]),
            "role": m.get("role") or "package_photos",
            "relative_path": f"assets/{name}",
            "media_type": mime,
            "page_index": int(m.get("page_index") or 1),
        })
    return out


def attach_context(task, materials):
    """商家上传的图按实拍处理；B001 的「包装实拍图」判定要用。"""
    task["metadata"].setdefault("material_context", {
        m["material_id"]: {"source_type": "photo", "is_standard_front_view": True}
        for m in materials
    })
    return task


def run_infer(task, facts, workdir, evidence=None):
    (workdir / "inputs.jsonl").write_text(json.dumps(task, ensure_ascii=False) + "\n", encoding="utf-8")
    out = workdir / "out.jsonl"
    gaps = workdir / "gaps.jsonl"
    cmd = [sys.executable, "-B", str(POLICY / "app.py"), "infer",
           "--input", str(workdir / "inputs.jsonl"),
           "--artifacts", str(overlay_artifacts_dir()), "--out", str(out),
           "--gaps", str(gaps)]
    if facts:
        facts = dict(facts)                      # 不动机器里的事实字典
        (workdir / "facts.jsonl").write_text(
            json.dumps({"audit_unit_id": task["audit_unit_id"], "facts": facts,
                        "evidence": evidence or []}, ensure_ascii=False) + "\n",
            encoding="utf-8")
        cmd += ["--facts", str(workdir / "facts.jsonl")]
    started = time.time()
    proc = subprocess.run(cmd, cwd=str(POLICY), capture_output=True, text=True, timeout=600)
    elapsed = int((time.time() - started) * 1000)
    if proc.returncode != 0 or not out.is_file():
        raise RuntimeError((proc.stderr or proc.stdout or "infer 失败").strip()[-800:])
    row = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    # 追问是侧车，不进 13 字段预测；读不到就当没有，不影响审核
    if gaps.is_file():
        for line in gaps.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                if item.get("audit_unit_id") == task["audit_unit_id"]:
                    row["gap"] = item.get("gap")
    row["_elapsed_ms"] = elapsed
    return row


def remap_evidence(evidence, materials):
    """压缩包 / PDF 展开后材料编号会变：把指向容器的证据挂到展开后的第一页。

    只改找不到对应材料的那些，能对上的原样保留；页码按实际渲染页回填。
    """
    known = {m["id"]: m for m in materials}
    out = []
    for item in evidence or []:
        mid = str(item.get("material_id") or "")
        page = int(item.get("page_index") or 1)
        if mid not in known:
            candidate = f"{mid}-p{page}"
            if candidate not in known:
                candidate = next((key for key in known if key.startswith(mid + "-")), mid)
            if candidate in known:
                mid = candidate
                page = int(known[candidate].get("page_index") or 1)
        out.append({**item, "material_id": mid, "page_index": page})
    return out


def run_infer_batch(tasks, workdir, case_id=None, run_id=None, prefix="", cache_dir=None,
                    facts=None, evidence=None, plugin_role="platform", plugin_tenant=None,
                    fresh=False):
    """一次子进程跑多条规则：审核件要一张判定矩阵，不能一条条起进程。

    prefix 用来隔开同一次审核里的两轮文件；cache_dir 给第二轮一个独立观察缓存，
    这样“二次意见”才是真的第二次看图，而不是读回自己刚写的那份缓存。
    facts 给定时不调模型，用商家录入/导入的事实做离线判定（--facts）。
    """
    inputs = workdir / f"{prefix}inputs.jsonl"
    inputs.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in tasks),
                      encoding="utf-8")
    out = workdir / f"{prefix}out.jsonl"
    gaps_path = workdir / f"{prefix}gaps.jsonl"
    obs_path = workdir / f"{prefix}observed.jsonl"
    cmd = [sys.executable, "-B", str(POLICY / "app.py"), "infer",
           "--input", str(inputs), "--artifacts", str(overlay_artifacts_dir()),
           "--out", str(out), "--gaps", str(gaps_path), "--obs", str(obs_path)]
    if facts:
        uids = {t["audit_unit_id"] for t in tasks}
        records = []
        if uids & set(facts.keys()):
            records = [{"audit_unit_id": uid, "facts": value,
                        "evidence": evidence or []} for uid, value in facts.items()
                       if uid in uids]
        else:
            records = [{"audit_unit_id": t["audit_unit_id"], "facts": facts,
                        "evidence": evidence or []} for t in tasks]
        facts_path = workdir / f"{prefix}facts.jsonl"
        facts_path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
            encoding="utf-8")
        cmd += ["--facts", str(facts_path)]
    env = dict(os.environ)
    if case_id:
        env["O2_CASE_ID"] = case_id
    if run_id:
        env["O2_RUN_ID"] = run_id
    # 一张审核件的几十条规则共用同一批图片：观察并发取，判定顺序不变。
    # 全量一次跑 60 条规则，单件 8 路、商家端 3 件并跑就是 24 路，网关会限流；
    # 规则越多单路越收，总并发压在 18 路以内，单件墙钟仍在两分钟左右。
    env.setdefault("O2_OBSERVE_CONCURRENCY",
                   "8" if len(tasks) <= 20 else "6")
    # 让引擎把每次识图的用量记进同一本账，才能回答“这次审核花了多少”
    env.setdefault("O2_USAGE_FILE", str(ROOT / "var" / "model_usage.jsonl"))
    env["O2_PLUGIN_ROLE"] = plugin_role
    if plugin_tenant:
        env["O2_PLUGIN_TENANT"] = plugin_tenant
    # 单次识图超时收紧：不能让一条卡住的请求把整单拖到 900s 上限
    # 单次识图超时：实测能成功的调用最慢到过 88s，90s 正好贴在天花板上，
    # 差一点就被判超时、白丢一条规则。放到 120s，代价只是极少数慢调用多等 30s。
    env.setdefault("O2_OBSERVE_TIMEOUT", "120")
    if fresh:
        # 终审不复用任何旧观察：同一张图也重新识一遍
        env["O2_OBSERVE_CACHE"] = "off"
    elif cache_dir is not None:
        # 独立观察缓存：二次意见不许复用第一轮的观察结果
        env["O2_OBSERVE_CACHE"] = str(cache_dir)
    started = time.time()
    # 全量 45 条规则在 4 路并发下可能跑到十几分钟：子进程超时按规则条数放宽，
    # 别让一条慢规则把已经跑完的整单结果整包丢掉。
    budget = 900 if len(tasks) <= 20 else 2400
    proc = subprocess.run(cmd, cwd=str(POLICY), capture_output=True, text=True,
                          timeout=budget, env=env)
    elapsed = int((time.time() - started) * 1000)
    if proc.returncode != 0 or not out.is_file():
        raise RuntimeError((proc.stderr or proc.stdout or "infer 失败").strip()[-800:])
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.strip()]
    gaps = []
    if gaps_path.is_file():
        gaps = [json.loads(x) for x in gaps_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return rows, gaps, elapsed


def _observed_for(case_id, detail):
    """最近一次跑出来的结构化读数：给“AI 读到的，点一下确认”用。"""
    runs = detail.get("runs") or []
    for run in reversed(runs):
        path = case_store.CASES / case_id / "runs" / str(run.get("run_id")) / "observed.jsonl"
        if not path.is_file():
            continue
        rows = []
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        except (OSError, ValueError):
            continue
        if any(r.get("facts") for r in rows):
            return {"run_id": run.get("run_id"), "at": run.get("at"), "rules": rows}
    return {"run_id": None, "rules": []}


def _case_materials(case):
    return [{"material_id": m["material_id"], "role": m["role"],
             "page_index": m["page_index"], "media_type": m["media_type"],
             "relative_path": m["file"]} for m in case["materials"]]


def _usage_for(run_id):
    """这次跑花了多少：按 run_id 回捞同一本用量账。"""
    path = ROOT / "var" / "model_usage.jsonl"
    calls = tokens = 0
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("run_id") != run_id:
                continue
            calls += 1
            tokens += int(entry.get("total_tokens") or 0)
    return {"calls": calls, "tokens": tokens}


BUDGET_FILE = ROOT / "var" / "token_budget.json"
PROBE_FILE = ROOT / "var" / "model_probe.json"


def _month_usage():
    """本自然月的真实消耗：同一本用量账里按 ts 前缀累计，token 为 0 的失败调用照记但不算额度。
    顺手把失败按“状态码 + 错误类型 + 网关回的话”归堆，面板才能回答“为什么失败”。"""
    month = time.strftime("%Y-%m")
    calls = failed = tokens = 0
    groups = {}
    path = ROOT / "var" / "model_usage.jsonl"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict) or str(entry.get("ts") or "")[:7] != month:
                continue
            calls += 1
            tokens += int(entry.get("total_tokens") or 0)
            if entry.get("ok"):
                continue
            failed += 1
            status = entry.get("status")
            reason = str(entry.get("error") or "")
            detail = " ".join(str(entry.get("error_detail") or "").split())[:120]
            key = (str(status or ""), reason, detail)
            row = groups.get(key)
            if row is None:
                row = groups[key] = {"status": status, "error": reason, "detail": detail,
                                     "count": 0, "models": [], "last": ""}
            row["count"] += 1
            model = entry.get("model")
            if model and model not in row["models"] and len(row["models"]) < 3:
                row["models"].append(model)
            ts = str(entry.get("ts") or "")
            if ts > row["last"]:
                row["last"] = ts
    top = sorted(groups.values(), key=lambda g: -g["count"])[:6]
    return {"month": month, "tokens": tokens, "calls": calls, "failed": failed, "failures": top}


def _budget_state(month=None):
    """额度只在两处来：环境变量 O2_TOKEN_BUDGET，或本地面板里填的 var/token_budget.json。
    都没有就不算百分比——不编分母。"""
    tokens, source = 0, None
    env = (os.environ.get("O2_TOKEN_BUDGET") or "").strip()
    if env:
        try:
            tokens, source = int(float(env)), "env"
        except ValueError:
            tokens = 0
    if tokens <= 0:
        try:
            data = json.loads(BUDGET_FILE.read_text(encoding="utf-8"))
            n = int(data.get("tokens") or 0)
            if n > 0:
                tokens, source = n, "file"
        except (OSError, ValueError, TypeError):
            pass
    used = month or _month_usage()
    pct = round(used["tokens"] / tokens * 100, 1) if tokens else None
    return {"tokens": tokens, "source": source, "used": used["tokens"], "month": used["month"],
            "calls": used["calls"], "failed": used["failed"], "pct": pct,
            "remaining": max(0, tokens - used["tokens"]) if tokens else None}


def _set_budget(tokens):
    try:
        n = int(float(tokens or 0))
    except (TypeError, ValueError):
        raise ValueError("额度要填数字（tokens / 月）")
    if n <= 0:
        try:
            BUDGET_FILE.unlink()
        except FileNotFoundError:
            pass
        return
    BUDGET_FILE.parent.mkdir(parents=True, exist_ok=True)
    BUDGET_FILE.write_text(json.dumps({"tokens": n, "updated": time.strftime("%Y-%m-%dT%H:%M:%S")},
                                      ensure_ascii=False, indent=1), encoding="utf-8")


def _probe_state():
    try:
        return json.loads(PROBE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _probe_save(result):
    """把最近一次连通性探测落盘，侧栏小标才有真实依据可显示。"""
    try:
        result.setdefault("ts", time.strftime("%Y-%m-%dT%H:%M:%S"))
        PROBE_FILE.parent.mkdir(parents=True, exist_ok=True)
        PROBE_FILE.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


REQ_FILE = ROOT / "var" / "review_requests.jsonl"
_REQ_LOCK = threading.Lock()
REQ_ASKS = {
    "wrong": "认为结论判错，请求改判",
    "scope": "请平台确认规则口径（我补材料也解不开）",
    "rerun": "材料已补齐 / 已重跑，请复核新结论",
    "other": "其他情况",
}


def _req_rows():
    rows = []
    if not REQ_FILE.is_file():
        return rows
    for line in REQ_FILE.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("id"):
            rows.append(row)
    return rows


def _req_stats(rows=None):
    rows = _req_rows() if rows is None else rows
    open_n = sum(1 for r in rows if (r.get("status") or "open") == "open")
    return {"total": len(rows), "open": open_n, "handled": len(rows) - open_n}


def _req_snapshot(case):
    """件号对应的真实结论快照，平台侧看到的和商家看到的是同一份。"""
    decl = case.get("declaration") or {}
    run, fallback = case_store.effective_run(case)
    verdicts = run.get("verdicts") or {}
    counts = {"pass": 0, "reject": 0, "ambiguous": 0, "none": 0}
    rule_key, reason = "", ""
    for key, val in verdicts.items():
        val = val or {}
        label = val.get("label")
        counts[label if label in counts else "none"] += 1
        if label in ("reject", "ambiguous") and not rule_key:
            rule_key, reason = key, str(val.get("reason") or "")[:200]
    if counts["reject"]:
        label = "reject"
    elif counts["ambiguous"]:
        label = "ambiguous"
    elif counts["pass"] and not counts["none"]:
        label = "pass"
    elif counts["none"]:
        label = "error"
    else:
        label = ""
    return {
        "title": " ".join(x for x in [decl.get("category"), decl.get("declared_model")] if x),
        "owner": case.get("owner") or "",
        "channel": case_store._case_channel(case),
        "label": label, "reason": reason,
        "rule_key": rule_key or next(iter(verdicts.keys()), ""),
        "counts": counts, "verdicts_total": len(verdicts),
        "materials": len(case.get("materials") or []),
        "status": case.get("status") or "",
        "run_at": str(run.get("at") or case.get("created_at") or ""),
        "fallback": bool(fallback),
    }


def _req_add(payload):
    payload = payload or {}
    case_id = str(payload.get("case_id") or "").strip()
    if not case_id:
        raise ValueError("要带件号")
    try:
        case = case_store.detail(case_id)
    except KeyError:
        raise ValueError("这件不在件库里：" + case_id)
    note = " ".join(str(payload.get("note") or "").split())[:600]
    if len(note) < 5:
        raise ValueError("说明至少一句话（5 个字以上），平台才知道要复核什么")
    ask = str(payload.get("ask") or "wrong").strip()
    if ask not in REQ_ASKS:
        ask = "other"
    expect = str(payload.get("expect") or "").strip()
    if expect not in ("", "pass", "reject", "ambiguous"):
        expect = ""
    rows = _req_rows()
    taken = {r["id"] for r in rows}
    new_id = "Q-" + time.strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:4]
    while new_id in taken:
        new_id = "Q-" + time.strftime("%Y%m%d") + "-" + uuid.uuid4().hex[:4]
    row = {
        "id": new_id,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "case_id": case_id,
        "owner": str(payload.get("owner") or case.get("owner") or "")[:40],
        "ask": ask, "ask_text": REQ_ASKS[ask], "expect": expect,
        "note": note,
        "contact": str(payload.get("contact") or "").strip()[:80],
        "status": "open", "reply": "", "handled_at": "", "handled_by": "",
        "snapshot": _req_snapshot(case),
    }
    with _REQ_LOCK:
        REQ_FILE.parent.mkdir(parents=True, exist_ok=True)
        with REQ_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def _req_ack(req_id, payload):
    payload = payload or {}
    reply = " ".join(str(payload.get("reply") or "").split())[:400]
    rows = _req_rows()
    row = next((r for r in rows if r.get("id") == req_id), None)
    if row is None:
        raise KeyError(req_id)
    row["status"] = "handled"
    row["reply"] = reply
    row["handled_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    row["handled_by"] = str(payload.get("by") or "平台运营")[:40]
    with _REQ_LOCK:
        REQ_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = REQ_FILE.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        os.replace(tmp, REQ_FILE)
    return row


def route_rules(declaration, rule_ids=None, pack_version=None):
    """按申报条件路由，可选商家版正式规则包。"""
    active = _active_versions()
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
        state = _applies(policy, declaration or {})
        rows.append({"key": key, "rule_id": rid,
                     "rule_version": str(policy.get("rule_version")), "state": state})
    return rows


def _applies(policy, declaration):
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


def _params_diff(a, b, path=""):
    """逐键比对两版 policy_params：只回真正变了的叶子，供「新规影响」页展示。"""
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            out += _params_diff(a.get(key), b.get(key), f"{path}.{key}".strip("."))
    elif isinstance(a, list) and isinstance(b, list):
        for i in range(max(len(a), len(b))):
            out += _params_diff(a[i] if i < len(a) else None,
                                b[i] if i < len(b) else None, f"{path}[{i}]")
    elif a != b:
        out.append({"path": path or "params", "from": a, "to": b})
    return out


def _dev_units(rule_id):
    """公开开发集里这条规则的单元：案例名 + 申报边长 + 参考答案标签。

    版本之间用的是不同样品（同一份材料只落一个版本），所以「会不会翻」
    只能按同一场景（案例名 + 边长）跨版本对齐，不能按 sample_id 硬配对。
    """
    base = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集"
    inputs = base / "inputs" / "audit_inputs.jsonl"
    gold = base / "references" / "audit_gold.jsonl"
    if not inputs.is_file() or not gold.is_file():
        return []
    gold_by = {}
    for line in gold.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        gold_by[row.get("audit_unit_id")] = row
    units = []
    for line in inputs.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("rule_id") != rule_id:
            continue
        ref = gold_by.get(row.get("audit_unit_id")) or {}
        units.append({"unit_id": row.get("audit_unit_id"), "sample_id": row.get("sample_id"),
                      "rule_version": str(row.get("rule_version")),
                      "case_name": ref.get("case_name") or "",
                      "edge": (row.get("metadata") or {}).get("package_longest_edge_mm"),
                      "label": ref.get("label")})
    return units


def handle_impact(query):
    """GET /api/policy/impact：两版规则到底改了什么、哪些件会翻。

    前端「新规影响」页原来拿不到这个接口，只能靠写死的 100 → 80 常量兜底，
    换一条规则或改一次门槛，页面就跟不上。
    """
    rule_id = str(query.get("rule") or "B001")
    v_from = str(query.get("from") or "3.0")
    v_to = str(query.get("to") or "3.1")
    policies = live_policies()
    key_from, key_to = f"{rule_id}@{v_from}", f"{rule_id}@{v_to}"
    if key_from not in policies or key_to not in policies:
        return 404, {"ok": False, "error": f"没有这两个版本：{key_from} / {key_to}"}
    params_from = (policies[key_from].get("policy_params") or {})
    params_to = (policies[key_to].get("policy_params") or {})
    changes = _params_diff(params_from, params_to)
    # 门槛：取第一条数值变化，且键名像尺寸/阈值的那处
    threshold = None
    for change in changes:
        if not isinstance(change["from"], (int, float)) or not isinstance(change["to"], (int, float)):
            continue
        if any(word in change["path"].lower() for word in ("threshold", "size", "longest", "mm", "edge")):
            threshold = {"from": change["from"], "to": change["to"], "path": change["path"]}
            break
    units = _dev_units(rule_id)
    groups = {}
    for unit in units:
        groups.setdefault((unit["case_name"], unit["edge"]), {}).setdefault(
            unit["rule_version"], []).append(unit)
    flips = []
    for (case_name, edge), by_version in groups.items():
        got_from = by_version.get(v_from) or []
        got_to = by_version.get(v_to) or []
        for a in got_from:
            for b in got_to:
                if a["label"] and b["label"] and a["label"] != b["label"]:
                    flips.append({"case_name": case_name, "edge": edge,
                                  "from_unit": a["unit_id"], "to_unit": b["unit_id"],
                                  "from_label": a["label"], "to_label": b["label"]})
    return 200, {
        "ok": True, "rule_id": rule_id, "from": v_from, "to": v_to,
        "source": "artifacts/engine/policy.json + 公开开发集参考答案",
        "changes": changes[:12], "change_count": len(changes),
        "threshold": threshold,
        "flips": flips, "flip_count": len(flips),
        "dev_units": {"from": sum(1 for u in units if u["rule_version"] == v_from),
                      "to": sum(1 for u in units if u["rule_version"] == v_to)},
    }


def handle_route(body):
    """提交前的规则路由预览：只按申报条件筛规则，不读图、不调模型、不碰参考答案。"""
    declaration = dict(body.get("metadata") or {})
    routed = route_rules(declaration)
    applicable = [r for r in routed if r["state"] == "applicable"]
    # 预览要跟真正跑的口径一致：未知适用性的规则提交后也会读图判定，不能少报。
    keys = [r["key"] for r in routed if r["state"] in ("applicable", "unknown")]
    missing = [f for f in ("market", "category", "power_mode", "declared_model", "package_longest_edge_mm")
               if declaration.get(f) in (None, "")]
    return 200, {
        "ok": True, "schema": "route-1",
        "applicable": len(applicable),
        "not_applicable": sum(1 for r in routed if r["state"] == "not_applicable"),
        "unknown": sum(1 for r in routed if r["state"] == "unknown"),
        "planned": keys,
        "truncated": False,
        "missing": missing,
        "declaration_ready": bool(declaration) and not missing,
    }


STATUS_CN = {
    "need_material": "需要补材料",
    "need_fix": "需要修改商品或包装",
    "need_retry": "系统暂时无法完成",
    "partial": "已完成部分检查",
    "pass": "通过",
}


def _status_view(rows, gaps, coverage, precheck):
    """把矩阵压成一句“现在怎么处理”。四种失败情形分开，别都写成“没过”。"""
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    labels = {r.get("label") for r in rows if r.get("label")}
    errors = [r for r in rows if r.get("execution_status") == "error" or not r.get("label")]
    todo = (precheck or {}).get("tasks") or []
    blocking = [t for t in todo if t.get("blocking")]
    truncated = bool((coverage or {}).get("truncated"))
    unrouted = int((coverage or {}).get("unknown_rules") or 0)
    first = blocking[0] if blocking else (todo[0] if todo else None)
    base = {"counts": {"pass": 0, "reject": 0, "ambiguous": 0, "error": len(errors)},
            "coverage": coverage, "first": first}
    for r in rows:
        if r.get("label") == "pass" and r.get("applicability") == "not_applicable":
            continue
        if r.get("label") in base["counts"]:
            base["counts"][r["label"]] += 1
    if errors and len(errors) == len(rows):
        return {**base, "code": "need_retry", "title": STATUS_CN["need_retry"],
                "action": "材料已保留，点「重试」再跑一次；不用重传。",
                "primary": "retry", "partial": False}
    if errors:
        return {**base, "code": "partial", "title": STATUS_CN["partial"],
                "action": "有 %d 条没跑出结论（系统侧），其余 %d 条已出结果。" % (len(errors), len(rows) - len(errors)),
                "primary": "retry", "partial": True}
    if blocking or (gaps and any((g.get("gap") or {}).get("can_resolve") for g in gaps)):
        item = first or {}
        return {**base, "code": "need_material", "title": STATUS_CN["need_material"],
                "action": ("还差：%s" % (item.get("action") or "补一张能看清关键信息的实拍图")),
                "detail": item.get("hint") or item.get("why") or "",
                "primary": "upload", "partial": truncated}
    if base["counts"]["reject"]:
        return {**base, "code": "need_fix", "title": STATUS_CN["need_fix"],
                "action": "有 %d 条要求没有被满足，按「查看审核依据」里的理由改商品或包装。" % base["counts"]["reject"],
                "primary": "detail", "partial": truncated}
    if truncated or unrouted or base["counts"]["ambiguous"]:
        return {**base, "code": "partial", "title": STATUS_CN["partial"],
                "action": ("这次只跑了首批 %s 条（共 %s 条适用），还有 %s 条没检查。"
                           % ((coverage or {}).get("ran", "?"), (coverage or {}).get("applicable", "?"),
                              max(0, int((coverage or {}).get("applicable") or 0) - int((coverage or {}).get("ran") or 0)) + unrouted)
                          if truncated or unrouted else
                          "有 %d 条证据不足，补齐后可重判。" % base["counts"]["ambiguous"]),
                "primary": "detail", "partial": True}
    return {**base, "code": "pass", "title": STATUS_CN["pass"],
            "action": "全部适用要求满足；如平台要求抽检，直接进入人工复核。",
            "primary": "none", "partial": False}


def handle_case_audit(body):
    """对一张审核件跑判定矩阵：不传 rule_ids 就按申报条件自动路由。"""
    case_id = body.get("case_id")
    if not case_id:
        return 400, {"ok": False, "error": "缺少 case_id"}
    added = []
    if body.get("materials"):
        try:
            mats, notes = ingest.expand_materials(body["materials"])
            added = case_store.append_materials(case_id, mats)
            if added:
                case_store.log_event(case_id, "materials_added",
                                     count=len(added),
                                     role=(added[0].get("role") if added else ""))
        except ValueError as err:
            return 400, {"ok": False, "error": str(err)[:200]}
        except KeyError:
            return 404, {"ok": False, "error": f"没有该审核件：{case_id}"}
    try:
        case, home = case_store.load(case_id)
    except KeyError:
        return 404, {"ok": False, "error": f"没有该审核件：{case_id}"}
    plugin_role = "merchant" if case.get("channel") == "merchant" else "platform"
    try:
        switches = plugin_switches({**body, "plugin_role": plugin_role}) if "plugins" in body else {}
    except ValueError as err:
        return 400, {"ok": False, "error": str(err)}
    requested = body.get("rule_ids")
    previous_coverage = (case.get("latest") or {}).get("coverage") or {}
    pack_version = body.get("rule_pack_version", previous_coverage.get("rule_pack_version"))
    if pack_version not in (None, "3.0", "3.1"):
        return 400, {"ok": False, "error": "规则版本须为 3.0 或 3.1"}
    routed = route_rules(case.get("declaration") or {}, requested, pack_version)
    if requested:
        keys = [r["key"] for r in routed]
    else:
        # 适用性“未知”的规则也要跑：它们看的是申报里没有的场景字段或图上事实
        # （是否多件装、是否练习装、两面证明），只有先读图，引擎才能定出适用/不适用。
        # 不跑就一直挂着“未执行”，状态永远是「检查未完成」。
        keys = [r["key"] for r in routed if r["state"] in ("applicable", "unknown")]
    if not keys:
        return 400, {"ok": False, "error": "没有适用规则：申报条件不全或没有匹配条款",
                     "routes": routed}
    # 默认跑全部适用规则：只查一部分就下结论，件件都会停在「检查未完成」，
    # 商家看不出能不能上架，平台也无法据此放行。要省钱省时的快速抽检显式传 quick=true，
    # 只跑首发包（B001 + 通用包装规则前若干条），返回里标明截断。
    # all=true 保留兼容：现在它就是默认行为。
    quick = bool(body.get("quick")) and not bool(body.get("all"))
    coverage = {"applicable": len(keys), "ran": len(keys), "truncated": False,
                "fresh": bool(body.get("fresh", True) is not False)}
    if pack_version is not None:
        coverage["rule_pack_version"] = pack_version
    if not requested and quick and len(keys) > 12:
        base = [k for k in keys if k.startswith("B001")]
        rest = sorted(k for k in keys if not k.startswith("B001"))
        keys = (base[-1:] if base else []) + rest[:12 - (1 if base else 0)]
        coverage.update({"ran": len(keys), "truncated": True,
                         "note": "快速抽检：只跑首发 12 条（B001 + 通用包装规则），全量去掉 quick 即可"})
    run_id = "R-" + time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
    workdir = case_store.run_dir(case_id, run_id)
    case = case_store.link_assets(case_id, workdir)
    materials = _case_materials(case)
    tasks = []
    for key in keys:
        rid, ver = key.split("@")
        tasks.append({"audit_unit_id": f"{case_id}-{key}", "sample_id": case_id,
                      "rule_id": rid, "rule_version": ver,
                      "review_date": case.get("review_date"),
                      "metadata": case.get("declaration") or {},
                      "materials": materials})
    started = time.time()
    fresh = body.get("fresh", True) is not False
    rows, gaps, elapsed = run_infer_batch(
        tasks, workdir, case_id, run_id, plugin_role=plugin_role, fresh=fresh)
    per_rule = {}
    for row in rows:
        key = f"{row.get('rule_id')}@{row.get('rule_version')}"
        per_rule[key] = row
    # 二次意见：同一批图再独立看一遍，两次标签不一致就不许给结论，降级待补证。
    # 这治的是“同一件复跑会翻”，比提速更要紧；单条审核不做，保持 0.1s 的体验。
    self_check = {"enabled": False, "checked": 0, "unstable": 0, "ms": 0}
    strict = bool(body.get("strict", False)) and len(tasks) > 1
    if strict:
        second_dir = workdir / "obs_pass2"
        rows2, _gaps2, elapsed2 = run_infer_batch(
            tasks, workdir, case_id, run_id, prefix="pass2-", cache_dir=second_dir,
            plugin_role="merchant" if case.get("channel") == "merchant" else "platform",
            fresh=False)
        second = {}
        for row in rows2:
            second[f"{row.get('rule_id')}@{row.get('rule_version')}"] = row
        unstable = 0
        for key, row in per_rule.items():
            other = second.get(key)
            first_label = row.get("label")
            second_label = (other or {}).get("label")
            agree = first_label == second_label
            row["self_check"] = {"pass1": first_label, "pass2": second_label, "agree": agree}
            if agree:
                continue
            if first_label not in ("pass", "reject"):
                # 只复核“已经给了定论”的条目：本来 ambiguous / 没读出事实的，
                # 不需要再打一次脸，保持原判与原因。
                continue
            unstable += 1
            row["label"] = "ambiguous"
            row["reason_code"] = "observation_unstable"
            row["reason"] = (f"两次独立识图结论不一致（{first_label} / {second_label}），"
                             "证据不足以直接判定")
            per_rule[key] = row
            rid, ver = key.split("@")
            gaps.append({"audit_unit_id": row.get("audit_unit_id"),
                         "rule_id": rid, "rule_version": ver, "label": "ambiguous",
                         "gap": {"kind": "evidence_gap", "rule": f"{rid} v{ver}",
                                 "can_resolve": True,
                                 "missing": [{"item": "两次独立识图的结论不一致",
                                              "label": "两次独立识图的结论不一致",
                                              "supply": "补一张更清晰、能覆盖该字段的近景，或转人工复核"}],
                                 "rule_clause": "同一件同一批图两次观察给出的标签不同，证据不足以直接判定。",
                                 "question": f"{rid} v{ver} 两次独立识图给出不同结论（"
                                             f"{first_label} / {second_label}），需要更清晰的证据或人工复核。"}})
        self_check = {"enabled": True, "checked": len(per_rule),
                      "unstable": unstable, "ms": elapsed2}
    # 只重跑受影响规则：把这次几条的结果并回上一次完整运行，矩阵不留“半张”。
    # 商家改完材料点一下，只花这几条的识图钱，不必整单重跑。
    if requested and body.get("merge") and case.get("latest"):
        rerun_count = len(keys)
        prev_run = case["latest"].get("run_id")
        prev_rows = []
        try:
            prev_file = case_store.run_dir(case_id, prev_run) / "prediction.jsonl"
            prev_rows = [json.loads(x) for x in
                         prev_file.read_text(encoding="utf-8").splitlines() if x.strip()]
        except Exception:  # noqa: BLE001
            prev_rows = []
        rerun_keys = set(per_rule)
        kept = [r for r in prev_rows
                if f"{r.get('rule_id')}@{r.get('rule_version')}" not in rerun_keys]
        rows = kept + rows
        per_rule = {f"{r.get('rule_id')}@{r.get('rule_version')}": r for r in rows}
        # 只替换这次重跑的缺口，不能把没重跑的旧缺口一起清掉
        kept_gaps = [g for g in (case["latest"].get("gaps") or [])
                     if isinstance(g, dict)
                     and f"{g.get('rule_id')}@{g.get('rule_version')}" not in rerun_keys]
        gaps = kept_gaps + [g for g in gaps if isinstance(g, dict)]
        keys = sorted(per_rule)
        coverage.update({"merged": True, "rerun": rerun_count})
    if requested:
        scope = ((case.get("latest") or {}).get("routed") if coverage.get("merged") else None)
        scope = scope or route_rules(case.get("declaration") or {}, pack_version=pack_version)
        routed = list({r["key"]: r for r in [*scope, *routed]}.values())
    applicable = {r["key"] for r in routed if r["state"] == "applicable"}
    judged = {r["key"] for r in routed if r["state"] in ("applicable", "unknown")}
    attempted = judged.intersection(per_rule)
    coverage.update(applicable=len(applicable), conditional=len(judged) - len(applicable),
                    ran=len(attempted),
                    checked=sum(per_rule[k].get("label") is not None for k in attempted),
                    unknown_rules=sum(r["state"] == "unknown" and r["key"] not in per_rule for r in routed),
                    truncated=bool(judged - attempted))
    gaps = [g for g in gaps if isinstance(g, dict)]
    gap_by_rule = gaps
    usage = _usage_for(run_id)
    pre = _precheck_for(case, workdir, gaps=gap_by_rule, rule_keys=keys)
    evidence_check = None
    if "o2.evidence" in switches:
        if switches["o2.evidence"]:
            tasks_by_id = {task["audit_unit_id"]: task for task in tasks}
            completed = [row for row in rows if row.get("execution_status") == "completed"
                         and row.get("audit_unit_id") in tasks_by_id]
            if completed:
                evidence_check, _ = run_evidence_check(
                    [tasks_by_id[row["audit_unit_id"]] for row in completed], completed, workdir)
            else:
                evidence_check = {"invocations": 0, "status": "audit_failed"}
        else:
            evidence_check = {"invocations": 0, "status": "disabled"}
    # 落盘的预测要与矩阵里看到的同一条：降级过的行也要写进 prediction.jsonl
    merged_rows = [per_rule.get(f"{r.get('rule_id')}@{r.get('rule_version')}", r) for r in rows]
    case = case_store.add_run(case_id, run_id, merged_rows, per_rule, gap_by_rule,
                              MANIFEST.get("observe_mode"), elapsed + self_check["ms"], usage,
                              coverage=coverage, routed=routed, self_check=self_check)
    try:
        case_store.log_event(case_id, "audited", run_id=run_id, rules=len(per_rule),
                             gaps=len(gap_by_rule), rerun=bool(requested),
                             added_materials=len(added),
                             status=case.get("status"))
    except Exception:  # 事件写失败不影响结论
        pass
    matrix = []
    for key in keys:
        row = per_rule.get(key) or {}
        matrix.append({"key": key, "label": row.get("label"),
                       "applicability": row.get("applicability"),
                       "reason_code": row.get("reason_code"),
                       "reason": row.get("reason"),
                       "evidence": len(row.get("evidence") or []),
                       # 前三条证据原文给页面直接用，省得为了看依据再拉一遍详情
                       "evidence_facts": [str(e.get("fact"))[:200] for e in
                                          (row.get("evidence") or []) if e.get("fact")][:3],
                       "evidence_items": row.get("evidence") or [],
                       "self_check": row.get("self_check"),
                       "gap": row.get("gap")})
    shot_cards = shot_guide.cards({"gaps": gap_by_rule})
    status_view = _status_view(merged_rows, gap_by_rule, coverage, pre)
    if status_view["code"] == "need_retry" and MANIFEST.get("observe_mode") in ("cache", "none"):
        if merged_rows and all(row.get("reason_code") == "facts_unavailable" for row in merged_rows):
            status_view["action"] = "材料已保留。当前未取得识图结果，请在平台的「模型与用量」配置视觉模型后重试。"
    # 结论页第一眼就给“具体补哪一处”，不要只说“补一张清晰实拍”
    first_upload = next((c for c in shot_cards if c.get("action") == "upload"), None)
    if first_upload and status_view.get("primary") == "upload":
        status_view["action"] = "下一步：补 1 处证据（%s）" % (
            first_upload.get("title") or "补一张关键实拍")
        status_view["detail"] = ""
    return 200, {"ok": True, "case_id": case_id, "run_id": run_id,
                 "status": case.get("status"), "matrix": matrix, "routed": routed,
                 "coverage": coverage, "self_check": self_check,
                 "evidence_check": evidence_check,
                 "gaps": gap_by_rule, "usage": usage, "precheck": pre,
                 "tasks": pre.get("tasks") or [],
                 "todo": precheck.merge_tasks(pre, gap_by_rule),
                 "shot_cards": shot_cards,
                 "status_view": status_view,
                 "ms": elapsed + self_check["ms"],
                 "observe_mode": MANIFEST.get("observe_mode")}


TEST_RUNS = ROOT / "var" / "test-runs"


def handle_test_audit(body):
    """审核测试：同一条判定链路，但不建件、不进件库，跑完把临时目录删掉。"""
    materials_in = body.get("materials") or []
    if not materials_in:
        return 400, {"ok": False, "error": "没有材料"}
    declaration = body.get("metadata") or body.get("declaration") or {}
    review_date = body.get("review_date") or time.strftime("%Y-%m-%d")
    pack_version = body.get("rule_pack_version")
    if pack_version not in (None, "3.0", "3.1"):
        return 400, {"ok": False, "error": "规则版本须为 3.0 或 3.1"}
    try:
        mats, notes = ingest.expand_materials(materials_in)
    except ValueError as err:
        return 400, {"ok": False, "error": str(err)[:200]}
    test_id = "T-" + time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
    workdir = TEST_RUNS / test_id
    (workdir / "assets").mkdir(parents=True, exist_ok=True)
    saved = []
    try:
        for i, m in enumerate(mats, 1):
            raw = base64.b64decode(m.get("bytes") or "")
            if not raw:
                return 400, {"ok": False, "error": "材料缺少字节内容"}
            ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(
                (m.get("media_type") or "image/png").split(";")[0], ".png")
            mid = m.get("id") or f"m{i}"
            name = f"{mid}{ext}"
            (workdir / "assets" / name).write_bytes(raw)
            saved.append({"material_id": mid, "role": m.get("role") or "package_photos",
                          "page_index": int(m.get("page_index") or 1),
                          "media_type": (m.get("media_type") or "image/png").split(";")[0],
                          "file": f"assets/{name}", "bytes": len(raw)})
        case = {"case_id": test_id, "declaration": declaration, "review_date": review_date,
                "materials": saved, "channel": "test", "source": "platform_test",
                "status": "audited", "latest": {}}
        routed = route_rules(declaration, None, pack_version)
        keys = [r["key"] for r in routed if r["state"] in ("applicable", "unknown")]
        if not keys:
            return 400, {"ok": False, "error": "没有适用规则：申报条件不全或没有匹配条款",
                         "routes": routed}
        coverage = {"applicable": len(keys), "ran": len(keys), "truncated": False, "fresh": True}
        if pack_version is not None:
            coverage["rule_pack_version"] = pack_version
        # 测试默认只跑首发 12 条，快；要全量显式传 all=true
        quick = bool(body.get("quick", True)) and not bool(body.get("all"))
        if quick and len(keys) > 12:
            base = [k for k in keys if k.startswith("B001")]
            rest = sorted(k for k in keys if not k.startswith("B001"))
            keys = (base[-1:] if base else []) + rest[:12 - (1 if base else 0)]
            coverage.update({"ran": len(keys), "truncated": True,
                             "note": "测试默认只跑首发 12 条（B001 + 通用包装规则）；全量传 all=true"})
        run_id = "R-" + time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
        materials = _case_materials(case)
        tasks = [{"audit_unit_id": f"{test_id}-{key}", "sample_id": test_id,
                  "rule_id": key.split("@")[0], "rule_version": key.split("@")[1],
                  "review_date": review_date, "metadata": declaration, "materials": materials}
                 for key in keys]
        rows, gaps, elapsed = run_infer_batch(tasks, workdir, test_id, run_id,
                                              plugin_role="platform", fresh=True)
        per_rule = {f"{r.get('rule_id')}@{r.get('rule_version')}": r for r in rows}
        applicable = {r["key"] for r in routed if r["state"] == "applicable"}
        judged = {r["key"] for r in routed if r["state"] in ("applicable", "unknown")}
        attempted = judged.intersection(per_rule)
        coverage.update(applicable=len(applicable), conditional=len(judged) - len(applicable),
                        ran=len(attempted),
                        checked=sum(per_rule[k].get("label") is not None for k in attempted),
                        unknown_rules=sum(r["state"] == "unknown" and r["key"] not in per_rule
                                          for r in routed),
                        truncated=bool(judged - attempted))
        gaps = [g for g in gaps if isinstance(g, dict)]
        pre = _precheck_for(case, workdir, gaps=gaps, rule_keys=keys)
        matrix = []
        for key in keys:
            row = per_rule.get(key) or {}
            matrix.append({"key": key, "label": row.get("label"),
                           "applicability": row.get("applicability"),
                           "reason_code": row.get("reason_code"),
                           "reason": row.get("reason"),
                           "evidence_facts": [str(e.get("fact"))[:200] for e in
                                              (row.get("evidence") or []) if e.get("fact")][:3],
                           "gap": row.get("gap")})
        status_view = _status_view(rows, gaps, coverage, pre)
        return 200, {"ok": True, "test_id": test_id, "persisted": False,
                     "matrix": matrix, "routed": routed, "coverage": coverage,
                     "gaps": gaps, "precheck": pre,
                     "todo": precheck.merge_tasks(pre, gaps),
                     "status_view": status_view, "ms": elapsed,
                     "observe_mode": MANIFEST.get("observe_mode"), "ingest": notes}
    except RuntimeError as err:
        return 500, {"ok": False, "error": str(err)[:600]}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


sys.path.insert(0, str(ROOT / "policy"))
try:
    import infer as infer_mod
except Exception as _error:  # 引擎缺了就走子进程兜底，不阻塞服务
    infer_mod = None
    sys.stderr.write("批量审核不可用：%s\n" % _error)

def run_evidence_check(tasks, rows, workdir):
    """一次核验同一审核件本轮完成的预测，共用原图 OCR。"""
    try:
        evaluator = load_evaluators()["plugins"].get("o2.evidence")
        if not evaluator:
            return {"ok": False, "invocations": 0, "error": "证据依据插件不可用"}, []
        policies = live_policies()
        keys = {f"{task['rule_id']}@{task['rule_version']}" for task in tasks}
        context = {"schema_version": "1.3.1", "purpose": "single_audit",
                   "assets_root": str(workdir),
                   "ocr": os.environ.get("O2_EVIDENCE_OCR", "auto"),
                   "ocr_lang": os.environ.get("O2_EVIDENCE_OCR_LANG", "eng"),
                   "rule_policies": {key: policies[key] for key in keys if key in policies}}
        report, meta = run_plugin(evaluator["entry"], tasks, rows, [], context,
                                  timeout=evaluator["timeout"], plugin_dir=evaluator["dir"],
                                  manifest=evaluator["manifest"])
    except Exception as error:  # 核验失败不影响审核结论
        return {"ok": False, "invocations": 0, "error": str(error)}, []
    if meta.get("error_code"):
        detail = (report.get("errors") or [{}])[0]
        return {"ok": False, "invocations": meta["invocations"],
                "error": detail.get("detail") or meta["error_code"]}, []
    return {"ok": True, "invocations": meta["invocations"], "ms": meta["duration_ms"],
            **report["metrics"], "warnings": [error["code"] for error in report["errors"]]}, report["diagnostics"]


def check_evidence(task, row, workdir):
    summary, units = run_evidence_check([task], [row], workdir)
    if not summary["ok"]:
        return summary
    unit = next(iter(units), {})
    return {**summary, "verified_facts": unit.get("verified_facts", []),
            "rule_checks": unit.get("rule_checks", []),
            "issues": unit.get("issues", [])[:8]}


PUSH_FILE = ROOT / "push.local.json"
_BATCH = {"status": "idle", "job": None}
_BATCH_LOCK = threading.Lock()
BATCH_STATE = ROOT / "var" / "batch_state.json"


def _batch_save():
    """把批次进度落到 var/batch_state.json：进程被杀、机器重启都能接着跑。"""
    try:
        BATCH_STATE.parent.mkdir(parents=True, exist_ok=True)
        snap = {k: v for k, v in _BATCH.items() if k != "started"}
        snap["saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        BATCH_STATE.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _batch_load():
    """读回上次进度；上次没收尾的，标成 interrupted 等人点续跑。"""
    try:
        data = json.loads(BATCH_STATE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if data.get("status") == "running":
        done = int(data.get("done") or 0)
        data["status"] = "interrupted"
        data["note"] = "上次在第 %d/%s 个单元中断，已完成的不丢，可从这里接着跑" % (done, data.get("total"))
    return data


_BATCH.update(_batch_load())

LABEL_CN = {"pass": "通过", "reject": "不通过", "ambiguous": "待补证", "error": "执行错误"}


def read_jsonl(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def push_config():
    if not PUSH_FILE.is_file():
        return {"kind": "feishu", "configured": False, "url": "", "secret_set": False}
    try:
        raw = json.loads(PUSH_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"kind": "feishu", "configured": False, "url": "", "secret_set": False}
    url = str(raw.get("url") or "")
    return {"kind": raw.get("kind") or "feishu", "configured": bool(url),
            "url": (url[:38] + "…" + url[-6:]) if len(url) > 50 else url,
            "secret_set": bool(raw.get("secret"))}


def save_push_config(body):
    kind = str(body.get("kind") or "feishu").lower()
    if kind not in ("feishu", "wecom"):
        raise ValueError("只支持 feishu / wecom 两种机器人")
    url = str(body.get("url") or "").strip()
    if url and not url.startswith("https://"):
        raise ValueError("webhook 地址需要以 https:// 开头")
    cfg = {"kind": kind, "url": url, "secret": str(body.get("secret") or "").strip()}
    PUSH_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    return push_config()


def post_webhook(text, cfg=None):
    """推一条纯文本到飞书/企微群机器人。失败照实返回，不假装推成功。"""
    cfg = cfg or {}
    if not cfg.get("url"):
        raw = json.loads(PUSH_FILE.read_text(encoding="utf-8")) if PUSH_FILE.is_file() else {}
        cfg = raw
    url = str(cfg.get("url") or "")
    if not url:
        return {"ok": False, "error": "还没填 webhook 地址"}
    kind = (cfg.get("kind") or "feishu").lower()
    payload = {"msg_type": "text", "content": {"text": text}} if kind == "feishu" \
        else {"msgtype": "text", "text": {"content": text}}
    secret = str(cfg.get("secret") or "")
    if kind == "feishu" and secret:      # 飞书自定义机器人「加签」
        import hmac
        stamp = str(int(time.time()))
        sign = base64.b64encode(hmac.new(secret.encode(), (stamp + "\n" + secret).encode(),
                                         digestmod="sha256").digest()).decode()
        payload.update({"timestamp": stamp, "sign": sign})
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read().decode("utf-8", "ignore")
            return {"ok": True, "kind": kind, "status": response.status, "response": body[:200]}
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "kind": kind, "error": str(error)[:300]}


def batch_summary(rows, started, report_name):
    cnt = {"pass": 0, "reject": 0, "ambiguous": 0, "error": 0}
    review = []
    for row in rows:
        label = row.get("label") if row.get("label") in cnt else "error"
        status = str(row.get("execution_status") or "")
        if status in ("failed", "error") or not label:
            label = "error"
        cnt[label] += 1
        if label in ("ambiguous", "error"):
            review.append({"uid": row.get("audit_unit_id", "")[:10], "rule": row.get("rule_id"),
                           "version": row.get("rule_version"), "label": label,
                           "reason": (row.get("reason") or "")[:90]})
    return {"total": len(rows), "counts": cnt, "needs_review": review[:8],
            "review_total": len(review), "ms": round((time.time() - started) * 1000),
            "report": report_name}


def batch_text(summary, online):
    lines = ["【O2 批量审核完成】%d 个单元 · 用时 %.1f s · %s"
             % (summary["total"], summary["ms"] / 1000, "在线识图" if online else "观察缓存回放"),
             "通过 %d · 不通过 %d · 待补证 %d · 执行错误 %d"
             % (summary["counts"]["pass"], summary["counts"]["reject"],
                summary["counts"]["ambiguous"], summary["counts"]["error"])]
    if summary["review_total"]:
        lines.append("需要人工看 %d 条：" % summary["review_total"])
        for item in summary["needs_review"][:5]:
            lines.append("· %s %s v%s %s — %s" % (item["uid"], item["rule"], item["version"],
                                                   LABEL_CN.get(item["label"], item["label"]),
                                                   item["reason"]))
        if summary["review_total"] > 5:
            lines.append("· 其余 %d 条见报告" % (summary["review_total"] - 5))
    lines.append("报告：%s" % summary["report"])
    return "\n".join(lines)


def batch_worker():
    started = time.time()
    try:
        total = int(_BATCH.get("total") or 0)
        limit = int(_BATCH.get("limit") or total)
        start = int(_BATCH.get("done") or 0) + 1
        online = bool(_BATCH.get("online"))
        push = bool(_BATCH.get("push_asked"))
        subset = [row for row in read_jsonl(BATCHES["public"]["inputs"])][:limit]
        stamp = _BATCH.get("stamp") or time.strftime("%Y%m%d_%H%M%S")
        out_path = Path(_BATCH.get("out_path")) if _BATCH.get("out_path") else \
            ROOT / "output" / "runs" / ("批量审核_%s.jsonl" % stamp)
        _BATCH.update({"stamp": stamp, "out_path": str(out_path)})
        unit_in = BATCHES["public"]["inputs"].parent / ".batch_unit.jsonl"
        rows = read_jsonl(out_path) if out_path.exists() else []
        errors = []
        old_cache = os.environ.get("O2_OBSERVE_CACHE")
        if online:
            os.environ["O2_OBSERVE_CACHE"] = "off"
        _batch_save()
        for index, unit in enumerate(subset[start - 1:], start):
            unit_in.write_text(json.dumps(unit, ensure_ascii=False) + "\n", encoding="utf-8")
            tmp_out = ROOT / "output" / "runs" / ".batch_one.jsonl"
            try:
                infer_mod.run(ROOT / "artifacts", unit_in, None, tmp_out, None)
                row = json.loads(tmp_out.read_text(encoding="utf-8").strip().splitlines()[0])
            except Exception as error:  # noqa: BLE001
                errors.append({"audit_unit_id": unit.get("audit_unit_id"), "error": str(error)[:200]})
                continue
            rows.append(row)
            with open(out_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            _BATCH["done"] = index
            _BATCH["elapsed_ms"] = round((time.time() - started) * 1000)
            _batch_save()
        if old_cache is None:
            os.environ.pop("O2_OBSERVE_CACHE", None)
        else:
            os.environ["O2_OBSERVE_CACHE"] = old_cache
        for leftover in (unit_in, ROOT / "output" / "runs" / ".batch_one.jsonl"):
            if leftover.exists():
                leftover.unlink()
        summary = batch_summary(rows, started, out_path.name)
        summary["errors"] = errors[:5]
        (ROOT / "output" / "runs" / ("批量审核_%s.json" % stamp)).write_text(
            json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        _BATCH.update({"status": "done", "summary": summary})
        if push:
            _BATCH["push"] = post_webhook(batch_text(summary, online))
        _batch_save()
    except Exception as error:  # noqa: BLE001
        _BATCH.update({"status": "failed", "error": str(error)[:300]})
        _batch_save()


def handle_batch(body):
    with _BATCH_LOCK:
        if _BATCH.get("status") == "running":
            return 409, {"ok": False, "error": "上一批还在跑", "job": _BATCH.get("job")}
        if body.get("resume"):
            state = _batch_load()
            done = int(state.get("done") or 0)
            total_state = int(state.get("total") or 0)
            if state.get("status") == "done" or not done or done >= total_state:
                return 409, {"ok": False, "error": "没有可续跑的批次（已完成或还没开跑）",
                             "done": done, "total": total_state}
            _BATCH.clear()
            _BATCH.update({k: v for k, v in state.items() if k != "note"})
            _BATCH.update({"status": "running", "started": time.time(), "error": None})
            _batch_save()
            threading.Thread(target=batch_worker, daemon=True).start()
            return 202, {"ok": True, "job": _BATCH.get("job"), "total": total_state,
                         "done": done, "resumed": True}
        total = len(read_jsonl(BATCHES["public"]["inputs"]))
        limit = int(body.get("limit") or total)
        limit = max(1, min(limit, total))
        online = bool(body.get("online"))
        push = bool(body.get("push"))
        stamp = time.strftime("%H%M%S")
        _BATCH.clear()
        _BATCH.update({"status": "running", "job": "B" + stamp, "total": limit,
                       "done": 0, "online": online, "push_asked": push, "limit": limit,
                       "stamp": time.strftime("%Y%m%d_%H%M%S"), "started": time.time()})
        _batch_save()
        thread = threading.Thread(target=batch_worker, daemon=True)
        thread.start()
        return 202, {"ok": True, "job": _BATCH["job"], "total": limit}


def _precheck_for(case, workdir, gaps=None, rule_keys=None):
    """判定前后的材料体检：只产问题与待办，不产标签；失败也不影响审核结论。"""
    urls = {m["material_id"]: "/api/cases/%s/assets/%s" % (
                case.get("case_id"), Path(m.get("file") or "").name)
            for m in case.get("materials") or []}
    try:
        return precheck.analyze(_case_materials(case), declaration=case.get("declaration") or {},
                                policies=POLICIES, rule_keys=rule_keys, gaps=gaps,
                                assets_root=Path(workdir) / "assets", url_of=urls)
    except Exception as error:  # noqa: BLE001
        return {"schema": "precheck-1", "error": str(error)[:200],
                "materials": [], "missing": [], "tasks": [], "mode": "local",
                "summary": {"blocking": 0, "warn": 0, "ready": False},
                "notes": ["体检没跑起来：%s" % str(error)[:80]]}


def handle_precheck(body):
    """上传即体检：材料与申报在客户端还没建件时也能先看一眼。"""
    materials_in = body.get("materials") or []
    if not materials_in:
        return 400, {"ok": False, "error": "没有材料"}
    expanded, notes = ingest.expand_materials(materials_in)
    if not expanded:
        return 400, {"ok": False, "error": "材料里没有可识别的图片：" + "；".join(notes[:3])}
    tmp = Path(tempfile.mkdtemp(prefix="pchk-"))
    try:
        mats = []
        for index, material in enumerate(expanded, 1):
            data = base64.b64decode(material.get("bytes") or "")
            path = tmp / ("%s-%d.png" % (material.get("id") or "m%d" % index, index))
            path.write_bytes(data)
            mats.append({"material_id": material.get("id") or "m%d" % index,
                         "page_index": material.get("page_index") or 1,
                         "role": material.get("role") or "", "path": str(path)})
        result = precheck.analyze(mats, declaration=body.get("metadata") or {},
                                  policies=POLICIES,
                                  rule_keys=body.get("rule_keys") or None,
                                  use_model=bool(body.get("model", True)))
        if notes:
            result["notes"] = list(result.get("notes") or []) + notes
        return 200, {"ok": True, **result}
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def handle_audit(body):
    """单条审核：所有审核都落成一张 Case，不再随手丢进临时目录。"""
    rid = body.get("rule_id") or "B001"
    ver = str(body.get("rule_version") or "3.0")
    key = f"{rid}@{ver}"
    if key not in live_policies():
        return 400, {"ok": False, "error": f"没有该规则版本：{key}"}
    materials_in = body.get("materials") or []
    if not materials_in and not body.get("case_id"):
        return 400, {"ok": False, "error": "没有材料"}
    try:
        evidence_on = plugin_switches(body).get("o2.evidence", True)
    except ValueError as error:
        return 400, {"ok": False, "error": str(error)}
    # 压缩包 / PDF 在这里展开成图片：后面建件、重跑、证据核验都只认图片
    materials_in, ingest_notes = ingest.expand_materials(materials_in)

    started = time.time()
    case_id = body.get("case_id")
    if case_id:
        try:
            case, home = case_store.load(case_id)
        except KeyError:
            return 404, {"ok": False, "error": f"没有该审核件：{case_id}"}
        if materials_in:
            case_store.append_materials(case_id, materials_in)
            case, home = case_store.load(case_id)
        # 补证重审时商家可能补齐了申报字段：以最新一次申报为准，件号不变
        changed = False
        if isinstance(body.get("metadata"), dict):
            for k, v in body["metadata"].items():
                if v is not None and case["declaration"].get(k) != v:
                    case["declaration"][k] = v
                    changed = True
        if body.get("review_date"):
            case["review_date"] = body["review_date"]
            changed = True
        if changed:
            case.setdefault("history", []).append(
                {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": "declaration_updated",
                 "detail": "补证时更新申报字段"})
            case_store.save(case, home)
    else:
        case = case_store.new_case(body.get("metadata"), body.get("review_date"),
                                   materials_in, source=body.get("source") or "merchant",
                                   owner=body.get("owner") or "",
                                   channel=body.get("channel"))
        case_id = case["case_id"]

    run_id = "R-" + time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
    workdir = case_store.run_dir(case_id, run_id)
    case = case_store.link_assets(case_id, workdir)
    materials = _case_materials(case)
    task = {
        "audit_unit_id": f"{case_id}-{key}",
        "sample_id": case_id,
        "rule_id": rid,
        "rule_version": ver,
        "review_date": case.get("review_date") or body.get("review_date"),
        "metadata": case.get("declaration") or body.get("metadata") or {},
        "materials": materials,
    }
    attach_context(task, materials)
    facts = body.get("facts")
    evidence = remap_evidence(body.get("evidence") or [], materials_in)
    rows, gaps, elapsed = run_infer_batch(
        [task], workdir, case_id, run_id, facts=facts, evidence=evidence,
        plugin_role="merchant" if case.get("channel") == "merchant" else "platform",
        fresh=body.get("fresh", True) is not False)
    if not rows:
        raise RuntimeError("infer 没有返回预测")
    row = rows[0]
    for g in gaps:
        if g.get("audit_unit_id") == task["audit_unit_id"]:
            row["gap"] = g.get("gap")
    row.pop("_elapsed_ms", None)
    row["evidence_check"] = (check_evidence(task, row, workdir)
                             if evidence_on and row.get("execution_status") == "completed"
                             else {"ok": None, "invocations": 0,
                                   "status": "disabled" if not evidence_on else "audit_failed"})
    row["observe_mode"] = MANIFEST["observe_mode"]
    row["case_id"] = case_id
    row["run_id"] = run_id
    row["server_ms"] = round((time.time() - started) * 1000, 1)
    row["materials_meta"] = [
        {"material_id": m["material_id"], "page_index": m.get("page_index") or 1,
         "file": m.get("file"), "role": m.get("role"),
         "url": "/cases/%s/%s" % (case_id, m.get("file"))}
        for m in case.get("materials") or []]
    if ingest_notes:
        row["ingest"] = ingest_notes
    usage = _usage_for(run_id)
    row["precheck"] = _precheck_for(case, workdir, gaps=gaps, rule_keys=[key])
    row["tasks"] = row["precheck"].get("tasks") or []
    row["todo"] = precheck.merge_tasks(row["precheck"], gaps)
    case_store.add_run(case_id, run_id, rows, {key: row}, gaps,
                       MANIFEST["observe_mode"], elapsed, usage)
    return 200, row


class Handler(BaseHTTPRequestHandler):
    server_version = "O2Index11/1.0"

    def log_message(self, fmt, *args):
        if os.environ.get("O2_SERVER_LOG"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _static(self, path):
        # 入口分离：根路径给选择入口的着陆页；/merchant 与 /admin 各自进工作台
        if path in ("/entry", "/entry.html"):
            rel = "entry.html"
        elif path in ("/merchant", "/merchant/", "/merchant.html", "/admin", "/admin/", "/admin.html"):
            rel = "index11.html"
        elif path in ("/", "/index11.html"):
            rel = "entry.html" if path == "/" else "index11.html"
        else:
            rel = path.lstrip("/")
        target = (ROOT / unquote(rel)).resolve()
        if not str(target).startswith(str(ROOT)) or not target.is_file():
            return self._send(404, {"ok": False, "error": "not found"})
        ext = target.suffix.lower()
        ctype = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".png": "image/png", ".jpg": "image/jpeg",
                 ".jpeg": "image/jpeg", ".svg": "image/svg+xml", ".json": "application/json"}.get(ext, "application/octet-stream")
        self._send(200, target.read_bytes(), ctype)

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/api/health":
            m = build_manifest()
            return self._send(200, {"ok": True, "artifacts": str(ARTIFACTS), **m["counts"],
                                    "observe_mode": m["observe_mode"]})
        if path == "/api/policy/batch-status":
            state = dict(_BATCH)
            if state.get("started"):
                state["elapsed_ms"] = round((time.time() - state["started"]) * 1000)
            state.pop("started", None)
            return self._send(200, {"ok": True, **state})
        if path == "/api/push/config":
            return self._send(200, {"ok": True, "config": push_config()})
        if path == "/api/policy/builds":
            return self._send(200, build_manifest())
        if path == "/api/policy/build-jobs":
            receipts = sorted(BUILD_JOBS.glob("B-*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            return self._send(200, {"ok": True, "jobs": [json.loads(p.read_text(encoding="utf-8")) for p in receipts[:5]]})
        if path == "/api/rules/state":
            state = _rule_state()
            return self._send(200, {"ok": True, "imported": len(state.get("imported") or {}),
                                    "builds": state.get("builds") or {},
                                    "runs": (state.get("runs") or [])[-8:]})
        if path == "/api/lfunc":
            try:
                return self._send(200, lfunc_payload())
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/activation":
            return self._send(200, activation_payload())
        if path == "/api/registry":
            query = urlparse(self.path).query
            role = "merchant" if "role=merchant" in query else "platform"
            try:
                snap = registry.snapshot(role)
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:600]})
            return self._send(200, {"ok": True, "role": role, **snap})
        if path == "/api/cases/stats":
            try:
                return self._send(200, {"ok": True, **case_store.stats()})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/cases":
            query = urlparse(self.path).query
            def _q(name):
                for part in query.split("&"):
                    if part.startswith(name + "="):
                        return unquote(part.split("=", 1)[1])
                return None
            try:
                role = _q("role") or ""
                channel = _q("channel")
                if role == "merchant" and not channel:
                    channel = "merchant"
                rows = case_store.list_cases(
                    status=_q("status"), rule=_q("rule"), day=_q("day"),
                    limit=int(_q("limit") or 200), owner=_q("owner"), channel=channel,
                    include_test=(_q("include_test") != "0"))
                return self._send(200, {"ok": True, "cases": rows, "role": role,
                                        "channel": channel, "stats": case_store.stats()})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/cases/review-queue":
            query = urlparse(self.path).query
            def _rq(name):
                for part in query.split("&"):
                    if part.startswith(name + "="):
                        return unquote(part.split("=", 1)[1])
                return None
            try:
                role = _rq("role") or "platform"
                channel = _rq("channel")
                if role == "merchant" and not channel:
                    channel = "merchant"
                include_test = _rq("include_test") != "0"
                items = case_store.review_queue(owner=_rq("owner"), channel=channel,
                                                include_test=include_test)
                return self._send(200, {"ok": True, "items": items,
                                        "stats": case_store.review_stats(
                                            owner=_rq("owner"), channel=channel,
                                            include_test=include_test)})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path.startswith("/api/cases/") and "/assets/" in path:
            rest = path[len("/api/cases/"):]
            case_id, _, name = rest.partition("/assets/")
            if not name or "/" in name or name.startswith("."):
                return self._send(400, {"ok": False, "error": "bad asset name"})
            target = case_store.CASES / case_id / "assets" / name
            if not target.is_file():
                return self._send(404, {"ok": False, "error": "asset not found"})
            ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                     ".webp": "image/webp"}.get(target.suffix.lower(), "application/octet-stream")
            return self._send(200, target.read_bytes(), ctype)
        saved_run = re.fullmatch(r"/api/cases/(C-\d{8}-[0-9a-f]{4,})/runs/(R-\d{14}-[0-9a-f]{4})", path)
        if saved_run:
            case_id, run_id = saved_run.groups()
            try:
                case, home = case_store.load(case_id)
                if not any(run["run_id"] == run_id for run in case.get("runs", [])):
                    raise KeyError(run_id)
                rows = read_jsonl(home / "runs" / run_id / "prediction.jsonl")
                if len(rows) != 1 or rows[0].get("run_id") != run_id or rows[0].get("case_id") != case_id:
                    raise KeyError(run_id)
                prediction = rows[0]
                for material in prediction.get("materials_meta", []):
                    filename = quote(Path(material["file"]).name)
                    material["url"] = f"/api/cases/{case_id}/assets/{filename}"
                return self._send(200, {"ok": True, "prediction": prediction})
            except (KeyError, FileNotFoundError):
                return self._send(404, {"ok": False, "error": "找不到这次单件审核结果"})
        if path.startswith("/api/cases/"):
            case_id = path[len("/api/cases/"):]
            try:
                detail = case_store.detail(case_id)
                try:
                    detail["shot_cards"] = shot_guide.cards(detail)
                    detail["events"] = case_store.events(case_id)[-20:]
                except Exception:
                    detail["shot_cards"] = []
                detail["observed"] = _observed_for(case_id, detail)
                return self._send(200, {"ok": True, "case": detail})
            except KeyError as err:
                return self._send(404, {"ok": False, "error": str(err)[:200]})
        if path == "/api/review-requests":
            query = urlparse(self.path).query
            def _rqq(name):
                for part in query.split("&"):
                    if part.startswith(name + "="):
                        return unquote(part.split("=", 1)[1])
                return None
            try:
                rows = _req_rows()
                status = _rqq("status")
                if status in ("open", "handled"):
                    rows = [r for r in rows if (r.get("status") or "open") == status]
                cid, own = _rqq("case_id"), _rqq("owner")
                if cid:
                    rows = [r for r in rows if r.get("case_id") == cid]
                if own:
                    rows = [r for r in rows if r.get("owner") == own]
                rows.sort(key=lambda r: r.get("at") or "", reverse=True)
                return self._send(200, {"ok": True, "items": rows, "stats": _req_stats()})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/gaps":
            query = urlparse(self.path).query
            role = "merchant" if "role=merchant" in query else "platform"
            def _gq(name):
                for part in query.split("&"):
                    if part.startswith(name + "="):
                        return unquote(part.split("=", 1)[1])
                return None
            try:
                return self._send(200, gap_ledger.aggregate(
                    role, owner=_gq("owner"), channel=_gq("channel"),
                    include_test=(_gq("include_test") != "0")))
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/ops/metrics":
            query = urlparse(self.path).query
            channel = "merchant" if "role=merchant" in query else ""
            try:
                return self._send(200, case_store.ops_metrics(
                    channel=channel,
                    include_test=("include_test=1" in query)))
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:300]})
        if path == "/api/metrics":
            try:
                payload = dashboard.metrics()
                # 审核台审完的件立刻流进看板：口径与公开集复盘同一套
                try:
                    live_rows = case_store.flat_rows()
                    if live_rows:
                        payload["live"] = dashboard._live_payload(live_rows)
                    payload["review"] = case_store.review_stats()
                except Exception:
                    payload["live"] = {"ok": False}
                return self._send(200, payload)
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:600]})
        if path == "/api/model/usage":
            query = urlparse(self.path).query
            want = "failed" if "filter=failed" in query else ("today" if "filter=today" in query else "all")
            try:
                records = model_settings._policy_module("model_api").usage_records()
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:200]})
            if want == "failed":
                records = [r for r in records if not r.get("ok")]
            elif want == "today":
                stamp = time.strftime("%Y-%m-%d")
                records = [r for r in records if str(r.get("ts") or "")[:10] == stamp]
            records = list(reversed(records))[:200]
            return self._send(200, {"ok": True, "filter": want, "count": len(records),
                                    "records": records})
        if path == "/api/model":
            try:
                usage = model_settings._policy_module("model_api").usage_summary()
            except Exception as err:
                usage = {"error": str(err)[:200]}
            month = _month_usage()
            return self._send(200, {"ok": True, "config": model_settings.status(), "usage": usage,
                                    "budget": _budget_state(month), "failures": month["failures"],
                                    "probe": _probe_state()})
        if path == "/api/policy/batches":
            runs_dir = ROOT / "output" / "runs"
            return self._send(200, {"ok": True, "batches": [
                {"id": k, "label": spec["label"], "outputs": max(
                    (p.name for p in runs_dir.glob(spec["outputs_prefix"] + "*.jsonl")), default=None)}
                for k, spec in BATCHES.items()]})
        if path == "/api/policy/impact":
            try:
                query = dict(pair.split("=", 1) for pair in urlparse(self.path).query.split("&") if "=" in pair)
                code, payload = handle_impact({k: unquote(v) for k, v in query.items()})
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:300]}
            return self._send(code, payload)
        return self._static(path)

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if path == "/api/declaration/parse" and length > ((ingest.MAX_FILE_MB * 1024 * 1024 + 2) // 3) * 4 + 65536:
                return self._send(413, {"ok": False, "error": f"申报文件最大 {ingest.MAX_FILE_MB} MB"})
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._send(400, {"ok": False, "error": "请求不是合法 JSON"})
        if path == "/api/policy/build-jobs":
            try:
                code, payload = run_rule_build(str(body.get("rule_key") or ""))
            except (OSError, ValueError) as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/policy/regression":
            try:
                code, payload = handle_regression(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:300]}
            return self._send(code, payload)
        if path == "/api/rules/import":
            try:
                code, payload = rules_import(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/rules/build":
            try:
                code, payload = rules_build(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/demo/scenario":
            try:
                code, payload = demo_scenario(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/lfunc/run":
            try:
                return self._send(200, lfunc_payload(True))
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/activation/activate":
            try:
                code, payload = activation_activate(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/activation/rollback":
            try:
                code, payload = activation_rollback(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/policy/evaluate":
            try:
                code, payload = handle_evaluate(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:600]}
            return self._send(code, payload)
        if path == "/api/policy/batch-audit":
            try:
                code, payload = handle_batch(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/push/config":
            try:
                return self._send(200, {"ok": True, "config": save_push_config(body)})
            except ValueError as err:
                return self._send(400, {"ok": False, "error": str(err)[:200]})
        if path == "/api/push/test":
            result = post_webhook(body.get("text") or "O2 审核台：推送通道测试，收到即通。")
            return self._send(200 if result.get("ok") else 400, {"ok": bool(result.get("ok")), **result})
        if path == "/api/model/config":
            try:
                return self._send(200, {"ok": True, "config": model_settings.save(body)})
            except ValueError as err:
                return self._send(400, {"ok": False, "error": str(err)[:300]})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:300]})
        if path == "/api/model/test":
            profile = body.get("profile") or "vision"
            try:
                result = model_settings.test(profile)
            except RuntimeError as err:
                _probe_save({"ok": False, "profile": profile, "error": str(err)[:300], "kind": "config"})
                return self._send(400, {"ok": False, "error": str(err)[:300]})
            except Exception as err:
                _probe_save({"ok": False, "profile": profile,
                             "error": f"{type(err).__name__} {str(err)[:200]}"})
                return self._send(502, {"ok": False, "error": f"连接失败：{type(err).__name__} {str(err)[:200]}"})
            _probe_save({"ok": True, "profile": profile, "model": result.get("model"),
                         "latency_ms": result.get("latency_ms"), "vision": result.get("vision"),
                         "usage": result.get("usage")})
            return self._send(200, {"ok": True, **result})
        if path == "/api/model/budget":
            try:
                _set_budget(body.get("tokens"))
            except ValueError as err:
                return self._send(400, {"ok": False, "error": str(err)[:200]})
            return self._send(200, {"ok": True, "budget": _budget_state()})
        if path == "/api/route":
            try:
                meta = body.get("metadata") or {}
                pack_version = body.get("rule_pack_version")
                if pack_version not in (None, "3.0", "3.1"):
                    return self._send(400, {"ok": False, "error": "规则版本须为 3.0 或 3.1"})
                routed = route_rules(meta, pack_version=pack_version)
                applicable = [r["key"] for r in routed if r["state"] == "applicable"]
                missing = [k for k in ("market", "category", "power_mode", "declared_model")
                           if not meta.get(k)]
                planned = applicable
                truncated = False
                if len(planned) > 12:
                    base = [k for k in planned if k.startswith("B001")]
                    rest = sorted(k for k in planned if not k.startswith("B001"))
                    planned = (base[-1:] if base else []) + rest[:12 - (1 if base else 0)]
                    truncated = True
                return self._send(200, {
                    "ok": True,
                    "declaration_ready": not missing,
                    "missing": missing,
                    "total_rules": len(routed),
                    "applicable": len(applicable),
                    "not_applicable": sum(1 for r in routed if r["state"] == "not_applicable"),
                    "unknown": sum(1 for r in routed if r["state"] == "unknown"),
                    "planned": planned,
                    "truncated": truncated,
                })
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:300]})
        if path == "/api/declaration/parse":
            try:
                if not isinstance(body, dict):
                    raise ValueError("申报请求格式不正确")
                try:
                    raw = base64.b64decode(body.get("bytes") or "", validate=True)
                except (ValueError, TypeError) as err:
                    raise ValueError("申报文件读取失败，请重新选择文件") from err
                result = ingest.parse_declaration(
                    raw, body.get("filename") or "", body.get("media_type") or "")
                return self._send(200, {"ok": True, **result})
            except (zipfile.BadZipFile, ParseError):
                return self._send(400, {"ok": False, "error": "无法读取 Office 文件，请确认文件未损坏并可正常打开"})
            except (ValueError, TypeError) as err:
                return self._send(400, {"ok": False, "error": str(err)[:300]})
            except Exception as err:
                return self._send(500, {"ok": False, "error": f"解析失败：{type(err).__name__} {str(err)[:200]}"})
        if path == "/api/model/usage/clear":
            model_settings._policy_module("model_api").clear_usage()
            return self._send(200, {"ok": True,
                                    "usage": model_settings._policy_module("model_api").usage_summary()})
        if path == "/api/registry/toggle":
            try:
                payload = registry.toggle(body.get("role") or "platform",
                                          body.get("plugin_id") or "",
                                          bool(body.get("enabled")))
                return self._send(200, {"ok": True, **payload})
            except KeyError:
                return self._send(404, {"ok": False, "error": "没有这个插件"})
            except Exception as err:
                return self._send(400, {"ok": False, "error": str(err)[:600]})
        if path == "/api/plugins/upload":
            try:
                result = registry.save_upload(body.get("manifest") or {},
                                             body.get("files") or [])
            except Exception as err:
                return self._send(500, {"ok": False, "errors": [str(err)[:600]]})
            return self._send(200 if result.get("ok") else 400, result)
        if path == "/api/plugins/apply":
            try:
                return self._send(200, registry.apply_listing(body.get("plugin_id") or ""))
            except KeyError:
                return self._send(404, {"ok": False, "error": "本地没有这个插件"})
        if path == "/api/plugins/review":
            try:
                return self._send(200, registry.review(body.get("plugin_id") or "",
                                                       body.get("decision") or "",
                                                       body.get("reason") or ""))
            except (KeyError, ValueError) as err:
                return self._send(400, {"ok": False, "error": str(err)[:300]})
        if path == "/api/plugins/unlist":
            plugin_id = str(body.get("plugin_id") or "")
            try:
                return self._send(200, registry.unlist(plugin_id))
            except KeyError:
                return self._send(404, {"ok": False, "error": "not found"})
        if path == "/api/registry/remove":
            try:
                return self._send(200, registry.remove_local(body.get("plugin_id") or ""))
            except KeyError:
                return self._send(404, {"ok": False, "error": "本地没有这个插件"})
        if path == "/api/gaps/feedback":
            try:
                path_out, count = gap_ledger.export_feedback()
                try:
                    content = json.loads(path_out.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    content = {}
                return self._send(200, {"ok": True, "items": count, "filename": path_out.name,
                                        "path": str(path_out.relative_to(ROOT)), "content": content})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/test/audit":
            try:
                code, payload = handle_test_audit(body)
            except Exception as err:  # noqa: BLE001
                code, payload = 500, {"ok": False, "error": str(err)[:600]}
            return self._send(code, payload)
        if path == "/api/cases":
            try:
                materials, notes = ingest.expand_materials(body.get("materials") or [])
                review_date = body.get("review_date") or date.today().isoformat()
                case = case_store.new_case(body.get("declaration"), review_date,
                                           materials,
                                           source=body.get("source") or "merchant",
                                           owner=body.get("owner") or "",
                                           channel=body.get("channel"),
                                           shop_id=body.get("shop_id") or "",
                                           shop_name=body.get("shop_name") or "",
                                           group_id=body.get("group_id") or "",
                                           group_name=body.get("group_name") or "")
                return self._send(200, {"ok": True, "case": case_store.detail(case["case_id"]),
                                        "ingest": notes})
            except ValueError as err:
                return self._send(400, {"ok": False, "error": str(err)[:200]})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path.startswith("/api/cases/"):
            rest = path[len("/api/cases/"):]
            if rest.endswith("/audit"):
                case_id = rest[:-len("/audit")]
                try:
                    code, payload = handle_case_audit({**body, "case_id": case_id})
                except Exception as err:
                    code, payload = 500, {"ok": False, "error": str(err)[:600]}
                return self._send(code, payload)
            if rest.endswith("/close"):
                case_id = rest[:-len("/close")]
                try:
                    case_store.close_case(case_id, body.get("note"))
                    return self._send(200, {"ok": True, "case": case_store.detail(case_id)})
                except KeyError as err:
                    return self._send(404, {"ok": False, "error": str(err)[:200]})
            if rest.endswith("/review"):
                case_id = rest[:-len("/review")]
                try:
                    case_store.add_review(case_id, body)
                    return self._send(200, {"ok": True, "case": case_store.detail(case_id)})
                except KeyError as err:
                    return self._send(404, {"ok": False, "error": str(err)[:200]})
                except ValueError as err:
                    return self._send(400, {"ok": False, "error": str(err)[:200]})
            if rest.endswith("/reopen"):
                case_id = rest[:-len("/reopen")]
                try:
                    case_store.reopen_case(case_id, body.get("note"))
                    return self._send(200, {"ok": True, "case": case_store.detail(case_id)})
                except KeyError as err:
                    return self._send(404, {"ok": False, "error": str(err)[:200]})
            if rest.endswith("/rerun"):
                case_id = rest[:-len("/rerun")]
                try:
                    case, _home = case_store.load(case_id)
                    affected = sorted({g.get("rule_id") for g in (case.get("gaps") or [])
                                       if g.get("rule_id")})
                    if body.get("rule_ids"):
                        keys = body["rule_ids"]
                    elif affected:
                        # 补证后只重跑受影响的规则，别把整单再跑一遍
                        keys = [k for k in POLICIES if k.split("@")[0] in affected]
                        latest = {}
                        for k in keys:
                            rid, ver = k.split("@")
                            if rid not in latest or ver > latest[rid]:
                                latest[rid] = ver
                        keys = [f"{rid}@{ver}" for rid, ver in latest.items()]
                    else:
                        keys = None
                    code, payload = handle_case_audit({**body, "case_id": case_id,
                                                      "rule_ids": keys})
                except KeyError as err:
                    code, payload = 404, {"ok": False, "error": str(err)[:200]}
                except Exception as err:
                    code, payload = 500, {"ok": False, "error": str(err)[:600]}
                return self._send(code, payload)
        if path == "/api/review-requests":
            try:
                row = _req_add(body)
                return self._send(200, {"ok": True, "item": row, "stats": _req_stats()})
            except ValueError as err:
                return self._send(400, {"ok": False, "error": str(err)[:200]})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        req_ack = re.fullmatch(r"/api/review-requests/(Q-[0-9]{8}-[0-9a-f]{4})/ack", path)
        if req_ack:
            try:
                row = _req_ack(req_ack.group(1), body)
                return self._send(200, {"ok": True, "item": row, "stats": _req_stats()})
            except KeyError:
                return self._send(404, {"ok": False, "error": "这条申请不在账上"})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/precheck":
            try:
                code, payload = handle_precheck(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:300]}
            return self._send(code, payload)
        if path == "/api/route":
            try:
                code, payload = handle_route(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:300]}
            return self._send(code, payload)
        if path == "/api/policy/audit":
            try:
                code, payload = handle_audit(body)
            except Exception as err:  # 引擎异常也要给页面一个可读的理由
                code, payload = 500, {"ok": False, "error": str(err)[:600]}
            return self._send(code, payload)
        return self._send(404, {"ok": False, "error": "not found"})


def main():
    global MANIFEST
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    MANIFEST = build_manifest()
    m = MANIFEST
    print("O2 审核台（index11）")
    print(f"  http://{a.host}:{a.port}/")
    print(f"  产物 {m['counts']['policies']} 条 · 观察缓存 {m['counts']['cache_files']} 条 · 识图模式 {m['observe_mode']}")
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
