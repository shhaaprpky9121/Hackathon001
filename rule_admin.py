"""平台规则导入、构建、回归检查、激活和回滚。"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from audit_runtime import (
    POLICIES,
    POLICY,
    ROOT,
    active_versions,
    applies,
    build_entry,
    build_manifest,
    canon,
    find_package,
    load_activation,
    overlay_artifacts_dir,
    publish_rule_overlay,
    rule_versions,
    save_activation,
    sha256_text,
)


def _vkey(ver):
    try:
        return tuple(int(x) for x in str(ver).split("."))
    except Exception:
        return (0,)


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
             "state": applies(policy, c["declaration"])} for c in cases]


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
        "baseline_sha": (build_entry("%s@%s" % (rid, base_ver)) or {}).get("sha256"),
        "candidate_sha": (build_entry("%s@%s" % (rid, cand_ver)) or {}).get("sha256"),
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
        cur_sha = (build_entry("%s@%s" % (rid, cand_ver)) or {}).get("sha256")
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
    baseline = str(body.get("baseline") or (active_versions().get(rid) or ""))
    if rid not in rule_versions() or ver not in rule_versions()[rid]:
        return 400, {"ok": False, "error": "没有这个规则版本：%s@%s" % (rid, ver)}
    try:
        report = _regression_ensure(rid, baseline, ver) if not body.get("fresh") else _regression_build(rid, baseline, ver)
    except ValueError as err:
        return 400, {"ok": False, "error": str(err)}
    return 200, {"ok": True, "report": report}


def activation_payload():
    state = load_activation()
    rv = rule_versions()
    active = state.get("active") or {}
    baseline = state.get("baseline") or {}
    rows = []
    if not active:
        for rid, vers in rv.items():
            active[rid] = {"version": vers[0], "at": None, "by": "initial"}
            baseline.setdefault(rid, vers[0])
    for rid in sorted(rv):
        cur = active.get(rid) or {"version": rv[rid][0]}
        cur_entry = build_entry(rid + "@" + cur["version"]) or {}
        cands = []
        for ver in reversed(rv[rid]):
            if ver == cur["version"] or _vkey(ver) <= _vkey(cur["version"]):
                continue  # 只把“比活动版本更新”的算候选；旧的留给回滚点
            e = build_entry(rid + "@" + ver) or {}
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
    rv = rule_versions()
    if rid not in rv or ver not in rv[rid]:
        return 400, {"ok": False, "error": "没有这个规则版本：%s@%s" % (rid, ver)}
    state = load_activation()
    active = state.get("active") or {}
    baseline = state.get("baseline") or {}
    if not active:
        for r, vers in rv.items():
            active[r] = {"version": vers[0], "at": None, "by": "initial"}
            baseline.setdefault(r, vers[0])
    before = active.get(rid) or {"version": rv[rid][0]}
    if before["version"] == ver:
        return 409, {"ok": False, "error": "这个版本已经是活动版本"}
    entry = build_entry(rid + "@" + ver) or {}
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
                 "from_sha": (build_entry(rid + "@" + before["version"]) or {}).get("sha256"),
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
    save_activation(state)
    return 200, {"ok": True, "rule": rid, "from": before["version"], "to": ver,
                 "sha256": entry.get("sha256"),
                 "from_sha": (build_entry("%s@%s" % (rid, before["version"])) or {}).get("sha256"),
                 "regression": {"size": (report.get("set") or {}).get("size"),
                                "materials": (report.get("set") or {}).get("materials"),
                                "regressions": report.get("regressions"),
                                "coverage": report.get("coverage")},
                 "force": force, "payload": activation_payload()}


def activation_rollback(body):
    rid = str(body.get("rule") or "")
    state = load_activation()
    active = state.get("active") or {}
    baseline = state.get("baseline") or {}
    hist = state.get("history") or []
    rv = rule_versions()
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
    entry = build_entry(rid + "@" + target) or {}
    active[rid] = {"version": target, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "by": body.get("by") or "platform"}
    state["active"] = active
    hist.append({"action": "rollback", "rule": rid, "from": cur["version"], "to": target,
                 "gate": "bypass (回滚不受门禁限制)",
                 "from_sha": (build_entry(rid + "@" + cur["version"]) or {}).get("sha256"),
                 "to_sha": entry.get("sha256"), "at": active[rid]["at"],
                 "by": body.get("by") or "platform", "reason": body.get("reason") or ""})
    state["history"] = hist[-200:]
    save_activation(state)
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


def load_rule_state():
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
    state = load_rule_state()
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
    state = load_rule_state()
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
        publish_rule_overlay(rid, ver, rule, _conditions_of(rule))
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
