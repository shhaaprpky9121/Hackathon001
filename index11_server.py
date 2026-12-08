#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""index11 审核台的本地服务：静态页面 + 五命令引擎（协议 1.3.1）。

    python3 index11_server.py              # 默认 127.0.0.1:8770
    python3 index11_server.py --port 9000

页面只用两个接口（其余都是静态文件）：
    GET  /api/policy/builds    62 条规则版本的产物清单 + 每条 policy 的 SHA-256
    GET  /api/registry         ?role=platform|merchant → 平台库 + 本地库 + 申请单
    GET  /api/metrics          看板数据（64 单元实测的结论/规则/缺口/耗时聚合）
    POST /api/policy/audit     材料（base64）+ 申报信息（可选事实）→ 一条完整预测
    POST /api/registry/toggle | /api/plugins/upload | /api/plugins/apply
         /api/plugins/review | /api/plugins/unlist | /api/registry/remove   插件市场
    GET  /api/model            模型网关配置状态（密钥只回尾号）+ token 用量汇总
    POST /api/model/config     保存 base_url / model / api_key（写 config.local.json）
    POST /api/model/test       发一次最小请求验证连通性（用量同账本）
    POST /api/model/usage/clear  清空本地用量账本

设计边界：识图只在服务端发生，页面不碰模型密钥。没有密钥时自动回放仓库里的
观察缓存（公开集 64 单元都能命中），结论与在线识图一致。
"""
import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE
sys.path.insert(0, str(ROOT))
import dashboard
import plugin_registry as registry
import model_settings
POLICY = ROOT / "policy"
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
        "outputs_prefix": "公开集64单元_",
    }
PLUGIN_IDS = ("o2.quality", "o2.evidence")
PLUGIN_ALIAS = {"quality": "o2.quality", "evidence": "o2.evidence"}


def newest_outputs(prefix, want_units=None):
    """最新一轮跑测。只认跑满整个批次的：调试留下的局部跑测会让分数失真。"""
    runs = sorted((ROOT / "output" / "runs").glob(prefix + "*.jsonl"),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    for path in runs:
        if want_units is None:
            return path
        try:
            ids = set()
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    if line.strip():
                        ids.add(json.loads(line).get("audit_unit_id"))
        except (OSError, ValueError):
            continue
        if len(ids) == want_units:
            return path
    return None


def handle_evaluate(body):
    """实时跑评估：前端给批次和插件开关，这里调现成的 evaluate_cli.py。"""
    name = body.get("batch") or "public"
    spec = BATCHES.get(name)
    if not spec:
        return 400, {"ok": False, "error": "没有这个批次：%s" % name,
                     "batches": [{"id": k, "label": v["label"]} for k, v in BATCHES.items()]}
    try:
        want_units = len([line for line in open(spec["inputs"], encoding="utf-8") if line.strip()])
    except OSError:
        want_units = None
    outputs = newest_outputs(spec["outputs_prefix"], want_units)
    if outputs is None:
        return 400, {"ok": False, "error": "该批次还没有跑测结果（output/runs 里没有 %s*.jsonl）"
                                               % spec["outputs_prefix"]}

    wanted = body.get("plugins") or {}
    disabled = []
    for pid, on in wanted.items():
        norm = PLUGIN_ALIAS.get(pid, pid)
        if norm not in PLUGIN_IDS:
            return 400, {"ok": False, "error": "未知插件：%s" % pid}
        if not on:
            disabled.append(norm)

    out = ROOT / "output" / "runs" / ("插件评测_实时_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
    cmd = [sys.executable, "-B", str(ROOT / "plugins" / "evaluate_cli.py"),
           "--plugin", "all",
           "--inputs", str(spec["inputs"]), "--outputs", str(outputs),
           "--references", str(spec["references"]), "--out", str(out),
           "--assets-root", str(spec["assets_root"])]
    if disabled:
        cmd += ["--disable", ",".join(disabled)]
    started = time.time()
    proc = subprocess.run(cmd, cwd=str(ROOT / "plugins"), capture_output=True, text=True,
                          timeout=600)
    duration_ms = round((time.time() - started) * 1000, 1)
    if proc.returncode != 0 or not out.is_file():
        return 500, {"ok": False, "error": "评估失败", "duration_ms": duration_ms,
                     "stderr": (proc.stderr or proc.stdout or "").strip()[-800:]}
    report = json.loads(out.read_text(encoding="utf-8"))
    disabled_report = report.get("disabled") or {}
    return 200, {
        "ok": True,
        "batch": {"id": name, "label": spec["label"],
                  "inputs": spec["inputs"].name, "outputs": outputs.name,
                  "units": (report.get("inputs") or {}).get("counts", {}).get("inputs")},
        "duration_ms": duration_ms,
        "report_file": str(out.relative_to(ROOT)),
        "report": report,
        # 每个插件本轮被调了几次：禁用的记 0，不假装跑过
        "invocations": {pid: (0 if pid in disabled_report else 1)
                        for pid in report.get("summary", {})},
        "disabled": {pid: v.get("reason") for pid, v in disabled_report.items()},
        "warnings": [e.get("code") for item in (report.get("summary") or {}).values()
                     for e in item.get("errors") or []],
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
           "--artifacts", str(ARTIFACTS), "--out", str(out),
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


def _load_module(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


try:
    EVIDENCE = _load_module("o2_evidence_plugin", ROOT / "plugins" / "o2.evidence" / "evidence_plugin.py")
    OCR_TOOL = _load_module("o2_ocr_tool", ROOT / "tools" / "build_ocr_cache.py")
except Exception as _error:  # 插件或工具缺了，审核还能跑，只是没有核验
    EVIDENCE = OCR_TOOL = None
    sys.stderr.write("证据核验不可用：%s\n" % _error)


def transcribe_uploads(materials, workdir):
    """上传的图在临时目录里先把文字层转写出来，供证据插件核验内容。

    没有网关就不转写：插件会如实报 unverifiable，不会假装看过。
    """
    if OCR_TOOL is None or not (os.environ.get("OPENAI_BASE_URL") and os.environ.get("OPENAI_API_KEY")):
        return None
    out = workdir / ".ocr"
    out.mkdir(parents=True, exist_ok=True)
    model = os.environ.get("O2_OCR_MODEL") or "deepseek-flash"
    for m in materials:
        if not str(m.get("media_type", "")).startswith("image/"):
            continue
        raw = (workdir / m["relative_path"]).read_bytes()
        text = ""
        for attempt in range(2):
            try:
                text = OCR_TOOL.call_ocr(raw, m["media_type"], model, timeout=90)
            except Exception as error:  # 网关抖动就让证据核验降级，不拖垮审核本身
                sys.stderr.write("转写失败 %s：%s\n" % (m["material_id"], error))
                time.sleep(1 + attempt)
                continue
            if text:
                break
        if text:
            key = OCR_TOOL.ocr_key(raw)
            (out / (key + ".json")).write_text(
                json.dumps({"image_sha256": key, "text": text, "model": model,
                            "source": "vision_transcribe_inline"}, ensure_ascii=False),
                encoding="utf-8")
    return out


def check_evidence(task, row, workdir):
    """审核详情上传新图后，趁临时文件还在，跑一遍 o2.evidence（L-FUNC-10~12）。"""
    if EVIDENCE is None:
        return None
    started = time.time()
    try:
        ocr_root = transcribe_uploads(task["materials"], workdir)
        report = EVIDENCE.evaluate([task], [row], [],
                                   {"assets_root": str(workdir),
                                    "ocr_root": str(ocr_root) if ocr_root else None})
    except Exception as error:  # 核验失败不影响结论，如实带回去
        return {"ok": False, "error": str(error)}
    metrics = report.get("metrics") or {}
    issues = []
    for item in report.get("diagnostics") or []:
        issues.extend(item.get("issues") or [])
    return {
        "ok": True,
        "evidence_total": metrics.get("evidence_total"),
        "reference_validity_rate": metrics.get("reference_validity_rate"),
        "verification_coverage": metrics.get("verification_coverage"),
        "grounded_rate": metrics.get("grounded_rate"),
        "bbox_coverage": metrics.get("bbox_coverage"),
        "content_verified_count": metrics.get("content_verified_count"),
        "content_unsupported_count": metrics.get("content_unsupported_count"),
        "unverifiable_count": metrics.get("unverifiable_count"),
        "text_layer_used": metrics.get("text_layer_used"),
        "issues": issues[:8],
        "ms": round((time.time() - started) * 1000, 1),
    }


def handle_audit(body):
    rid = body.get("rule_id") or "B001"
    ver = str(body.get("rule_version") or "3.0")
    key = f"{rid}@{ver}"
    if key not in POLICIES:
        return 400, {"ok": False, "error": f"没有该规则版本：{key}"}
    materials_in = body.get("materials") or []
    if not materials_in:
        return 400, {"ok": False, "error": "没有材料"}

    started = time.time()
    with tempfile.TemporaryDirectory(prefix="o2-audit-") as tmp:
        workdir = Path(tmp)
        materials = write_materials(materials_in, workdir)
        task = {
            "audit_unit_id": "ui-" + uuid.uuid4().hex[:12],
            "sample_id": "ui",
            "rule_id": rid,
            "rule_version": ver,
            "review_date": body.get("review_date"),
            "metadata": body.get("metadata") or {},
            "materials": materials,
        }
        attach_context(task, materials)
        facts = body.get("facts")
        evidence = body.get("evidence") or []
        row = run_infer(task, facts, workdir, evidence)
        row.pop("_elapsed_ms", None)
        # 临时目录一关，材料就没了；核验必须在这之前做
        row["evidence_check"] = check_evidence(task, row, workdir)
        # 页面要能说清"这条结论是缓存回放还是在线识图、花了多久"
        row["observe_mode"] = MANIFEST["observe_mode"]
        row["server_ms"] = round((time.time() - started) * 1000, 1)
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
        rel = "index11.html" if path in ("/", "/index11.html") else path.lstrip("/")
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
        if path == "/api/policy/builds":
            return self._send(200, build_manifest())
        if path == "/api/registry":
            query = urlparse(self.path).query
            role = "merchant" if "role=merchant" in query else "platform"
            try:
                snap = registry.snapshot(role)
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:600]})
            return self._send(200, {"ok": True, "role": role, **snap})
        if path == "/api/metrics":
            try:
                return self._send(200, dashboard.metrics())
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
            return self._send(200, {"ok": True, "config": model_settings.status(), "usage": usage})
        if path == "/api/policy/batches":
            return self._send(200, {"ok": True, "batches": [
                {"id": k, "label": v["label"],
                 "outputs": (newest_outputs(v["outputs_prefix"]) or {}).name
                 if newest_outputs(v["outputs_prefix"]) else None}
                for k, v in BATCHES.items()]})
        return self._static(path)

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._send(400, {"ok": False, "error": "请求不是合法 JSON"})
        if path == "/api/policy/evaluate":
            try:
                code, payload = handle_evaluate(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:600]}
            return self._send(code, payload)
        if path == "/api/model/config":
            try:
                return self._send(200, {"ok": True, "config": model_settings.save(body)})
            except ValueError as err:
                return self._send(400, {"ok": False, "error": str(err)[:300]})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:300]})
        if path == "/api/model/test":
            try:
                return self._send(200, {"ok": True, **model_settings.test()})
            except RuntimeError as err:
                return self._send(400, {"ok": False, "error": str(err)[:300]})
            except Exception as err:
                return self._send(502, {"ok": False, "error": f"连接失败：{type(err).__name__} {str(err)[:200]}"})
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