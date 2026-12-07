#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""index11 审核台的本地服务：静态页面 + 五命令引擎（协议 1.3.1）。

    python3 index11_server.py              # 默认 127.0.0.1:8770
    python3 index11_server.py --port 9000

页面只用两个接口（其余都是静态文件）：
    GET  /api/policy/builds    62 条规则版本的产物清单 + 每条 policy 的 SHA-256
    POST /api/policy/audit     材料（base64）+ 申报信息（可选事实）→ 一条完整预测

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
    mode = "gateway" if gateway else ("cache" if cached else "none")
    return {
        "builds": builds,
        "manifest_sha256": sha256_text(canon(inventory)),
        "automatic": mode != "none",
        "observe_mode": mode,
        "counts": {"policies": len(builds),
                   "cache_files": len(list(CACHE_DIR.glob("*.json"))) if CACHE_DIR.is_dir() else 0},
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


def run_infer(task, facts, workdir):
    (workdir / "inputs.jsonl").write_text(json.dumps(task, ensure_ascii=False) + "\n", encoding="utf-8")
    out = workdir / "out.jsonl"
    cmd = [sys.executable, "-B", str(POLICY / "app.py"), "infer",
           "--input", str(workdir / "inputs.jsonl"),
           "--artifacts", str(ARTIFACTS), "--out", str(out)]
    if facts:
        facts = dict(facts)                      # 不动机器里的事实字典
        evidence = body.get("evidence") or facts.pop("_evidence", []) or []
        (workdir / "facts.jsonl").write_text(
            json.dumps({"audit_unit_id": task["audit_unit_id"], "facts": facts,
                        "evidence": evidence}, ensure_ascii=False) + "\n",
            encoding="utf-8")
        cmd += ["--facts", str(workdir / "facts.jsonl")]
    started = time.time()
    proc = subprocess.run(cmd, cwd=str(POLICY), capture_output=True, text=True, timeout=600)
    elapsed = int((time.time() - started) * 1000)
    if proc.returncode != 0 or not out.is_file():
        raise RuntimeError((proc.stderr or proc.stdout or "infer 失败").strip()[-800:])
    row = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    row["_elapsed_ms"] = elapsed
    return row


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
        if facts:
            facts = dict(facts)
            ev = body.get("evidence") or []
            if ev:
                facts["_evidence"] = ev
        row = run_infer(task, facts, workdir)
        row.pop("_elapsed_ms", None)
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
        return self._static(path)

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._send(400, {"ok": False, "error": "请求不是合法 JSON"})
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