"""处理单件抽检、审核矩阵、材料体检和证据核验。"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import case_store
import ingest
import precheck
import shot_guide
from audit_runtime import POLICIES, POLICY, ROOT, live_policies, overlay_artifacts_dir, route_rules
from plugin_registry import evaluation_switches
from plugins.loader import registry as load_evaluators
from plugins.runner import run_plugin

# Snapshot set by the server at startup for audit records.
MANIFEST = {}


def attach_context(task, materials):
    """商家上传的图按实拍处理；B001 的「包装实拍图」判定要用。"""
    task["metadata"].setdefault("material_context", {
        m["material_id"]: {"source_type": "photo", "is_standard_front_view": True}
        for m in materials
    })
    return task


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
    # 一张审核件的几十条规则共用同一批图片：观察并发取，判定顺序不变
    env.setdefault("O2_OBSERVE_CONCURRENCY", "8")
    # 让引擎把每次识图的用量记进同一本账，才能回答“这次审核花了多少”
    env.setdefault("O2_USAGE_FILE", str(ROOT / "var" / "model_usage.jsonl"))
    env["O2_PLUGIN_ROLE"] = plugin_role
    if plugin_tenant:
        env["O2_PLUGIN_TENANT"] = plugin_tenant
    # 单次识图超时收紧：不能让一条卡住的请求把整单拖到 900s 上限
    env.setdefault("O2_OBSERVE_TIMEOUT", "60")
    if fresh:
        # 终审不复用任何旧观察：同一张图也重新识一遍
        env["O2_OBSERVE_CACHE"] = "off"
    elif cache_dir is not None:
        # 独立观察缓存：二次意见不许复用第一轮的观察结果
        env["O2_OBSERVE_CACHE"] = str(cache_dir)
    started = time.time()
    proc = subprocess.run(cmd, cwd=str(POLICY), capture_output=True, text=True,
                          timeout=900, env=env)
    elapsed = int((time.time() - started) * 1000)
    if proc.returncode != 0 or not out.is_file():
        raise RuntimeError((proc.stderr or proc.stdout or "infer 失败").strip()[-800:])
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.strip()]
    gaps = []
    if gaps_path.is_file():
        gaps = [json.loads(x) for x in gaps_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return rows, gaps, elapsed


def observations_for(case_id, detail):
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
        shutil.rmtree(tmp, ignore_errors=True)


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
        evidence_on = evaluation_switches(body).get("o2.evidence", True)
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
        switches = evaluation_switches({**body, "plugin_role": plugin_role}) if "plugins" in body else {}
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
        keys = [r["key"] for r in routed if r["state"] == "applicable"]
    if not keys:
        return 400, {"ok": False, "error": "没有适用规则：申报条件不全或没有匹配条款",
                     "routes": routed}
    # 默认只跑“首发包”：B001 + 通用规则前若干条。通用规则对任何商品都 applicable，
    # 一次把 62 条全跑等于一张图重复识图几十次，钱和时间都不该这么花。
    # 要全量矩阵显式传 all=true，返回里会标明截断。
    all_rules = bool(body.get("all"))
    coverage = {"applicable": len(keys), "ran": len(keys), "truncated": False,
                "fresh": bool(body.get("fresh", True) is not False)}
    if pack_version is not None:
        coverage["rule_pack_version"] = pack_version
    if not requested and not all_rules and len(keys) > 12:
        base = [k for k in keys if k.startswith("B001")]
        rest = sorted(k for k in keys if not k.startswith("B001"))
        keys = (base[-1:] if base else []) + rest[:12 - (1 if base else 0)]
        coverage.update({"ran": len(keys), "truncated": True,
                         "note": "默认只跑首发 12 条（B001 + 通用包装规则），全量请传 all=true"})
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
    attempted = applicable.intersection(per_rule)
    coverage.update(applicable=len(applicable), ran=len(attempted),
                    checked=sum(per_rule[k].get("label") is not None for k in attempted),
                    unknown_rules=sum(r["state"] == "unknown" and r["key"] not in per_rule for r in routed),
                    truncated=bool(applicable - attempted))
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
