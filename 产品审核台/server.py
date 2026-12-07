#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""O2 商品审核台本地服务：静态页面 + 真实识图链路。

    python3 产品审核台/server.py            # 默认 127.0.0.1:8765
    python3 产品审核台/server.py --port 9000

接口
----
GET  /                 审核台页面（同目录 index.html）
GET  /api/health       产物版本、缓存条数、网关是否配置
POST /api/observe      图片 -> 结构化事实（走 policy/engine/observe.py，缓存优先）
POST /api/audit        图片 + 申报信息 -> 完整审核结论（走 app.py infer，协议 1.3.1）

设计边界：识图只在服务端发生，页面本身不接触模型密钥；没有密钥时自动回放
仓库里的观察缓存，结论与在线识图一致。
"""
import argparse
import base64
import json
import mimetypes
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
ROOT = HERE.parent
POLICY = ROOT / "policy"
ASSETS = HERE / "assets"


def find_artifacts():
    """产物目录：环境变量 > 仓库 artifacts/ > 现场构建结果。"""
    env = os.environ.get("O2_ARTIFACTS")
    if env and (Path(env) / "engine" / "policy.json").is_file():
        return Path(env).resolve()
    default = ROOT / "artifacts"
    if (default / "engine" / "policy.json").is_file():
        return default
    for candidate in (ROOT / "build_out", POLICY / "build_out"):
        if (candidate / "engine" / "policy.json").is_file():
            return candidate
    raise SystemExit(
        "找不到构建产物。先在仓库根执行：\n"
        "  cd policy && python3 -B app.py build "
        "--rules ../O2_AI商品审核官_资料包/04_最小对接样例/rules.jsonl "
        "--config ../O2_AI商品审核官_资料包/04_最小对接样例/config.json --out ../artifacts\n"
        "或用 O2_ARTIFACTS=/path/to/artifacts 指定。"
    )


ARTIFACTS = find_artifacts()
sys.path.insert(0, str(ARTIFACTS / "engine"))

from observe import FACT_SHAPES, ObservationError, fingerprint, observe  # noqa: E402

POLICIES = json.loads((ARTIFACTS / "engine" / "policy.json").read_text(encoding="utf-8"))
MODEL_CONFIG = json.loads((ARTIFACTS / "engine" / "model_config.json").read_text(encoding="utf-8"))
CACHE_DIR = ARTIFACTS / ".observe_cache"


def policy_of(rule_id, version):
    key = f"{rule_id}@{version}"
    if key not in POLICIES:
        raise KeyError(f"没有该规则版本：{key}")
    return POLICIES[key]


def shape_of(task, policy):
    params = policy["policy_params"]
    kind = "b001" if task["rule_id"] == "B001" else params["decision_type"]
    return params["facts"] if kind == "fact_checks" else FACT_SHAPES[kind]


def write_materials(materials, workdir):
    """data_url 落盘，返回任务用的 materials 列表（带 material_id/relative_path）。"""
    out = []
    (workdir / "assets").mkdir(parents=True, exist_ok=True)
    for i, m in enumerate(materials, 1):
        data_url = m.get("data_url") or ""
        if not data_url.startswith("data:"):
            raise ValueError("材料必须是 data_url")
        header, _, payload = data_url.partition(",")
        mime = header[5:].split(";")[0] or "image/jpeg"
        if mime not in ("image/jpeg", "image/png"):
            raise ValueError(f"不支持的图片类型：{mime}")
        ext = ".png" if mime == "image/png" else ".jpg"
        name = f"m{i}{ext}"
        (workdir / "assets" / name).write_bytes(base64.b64decode(payload))
        item = {
            "material_id": "m" + uuid.uuid4().hex[:12],
            "role": m.get("role") or ("certificate_pages" if "cert" in (m.get("name") or "") else "package_photos"),
            "relative_path": f"assets/{name}",
            "media_type": mime,
            "page_index": 1,
        }
        item["_source_type"] = m.get("source_type") or "photo"
        out.append(item)
    return out


def attach_context(task, materials):
    """把材料的来源类型写进任务上下文（B001 的实拍图判定要用）。"""
    context = {m["material_id"]: {"source_type": m.pop("_source_type", "photo")} for m in materials}
    task["metadata"].setdefault("material_context", context)
    return task


def handle_observe(body):
    rid = body.get("rule_id") or "B001"
    ver = str(body.get("rule_version") or "3.0")
    policy = policy_of(rid, ver)
    metadata = body.get("metadata") or {}
    materials_in = body.get("materials") or []
    if not materials_in:
        return {"ok": False, "error": "没有材料"}

    started = time.time()
    with tempfile.TemporaryDirectory(prefix="o2-observe-") as tmp:
        workdir = Path(tmp)
        materials = write_materials(materials_in, workdir)
        task = {
            "audit_unit_id": "ui-" + uuid.uuid4().hex[:12],
            "sample_id": "ui",
            "rule_id": rid,
            "rule_version": ver,
            "review_date": body.get("review_date"),
            "metadata": metadata,
            "materials": materials,
        }
        attach_context(task, materials)
        shape = shape_of(task, policy)
        key = fingerprint(task, policy, workdir, shape)
        cached = (CACHE_DIR / f"{key}.json").is_file()
        model = os.environ.get("O2_MODEL") or MODEL_CONFIG.get("model")
        try:
            record = observe(task, policy, workdir, model)
        except ObservationError as err:
            return {"ok": False, "error": str(err), "cached": cached,
                    "hint": "未配置 OPENAI_BASE_URL / OPENAI_API_KEY 时只能回放已缓存材料"}
        elapsed = int((time.time() - started) * 1000)

        # 回放时把材料序号换回真实 material_id（observe 已处理，这里补齐 ID 便于前端标注）
        evidence = []
        for e in record.get("evidence") or []:
            mid = e.get("material_id")
            index = next((i for i, m in enumerate(materials) if m["material_id"] == mid), None)
            item = dict(e)
            if index is not None:
                item["material_index"] = index
            evidence.append(item)
        return {
            "ok": True,
            "facts": record.get("facts") or {},
            "evidence": evidence,
            "materials": [{"material_id": m["material_id"], "relative_path": m["relative_path"]} for m in materials],
            "cached": cached,
            "source": "cache" if cached else "gateway",
            "model": model or "(未配置)",
            "latency_ms": elapsed,
            "artifact_version": policy["artifact"]["version"],
        }


def handle_audit(body):
    rid = body.get("rule_id") or "B001"
    ver = str(body.get("rule_version") or "3.0")
    materials_in = body.get("materials") or []
    if not materials_in:
        return {"ok": False, "error": "没有材料"}
    metadata = body.get("metadata") or {}

    with tempfile.TemporaryDirectory(prefix="o2-audit-") as tmp:
        workdir = Path(tmp)
        materials = write_materials(materials_in, workdir)
        task = {
            "audit_unit_id": "ui-" + uuid.uuid4().hex[:12],
            "sample_id": "ui",
            "rule_id": rid,
            "rule_version": ver,
            "review_date": body.get("review_date"),
            "metadata": metadata,
            "materials": materials,
        }
        attach_context(task, materials)
        inputs = workdir / "inputs.jsonl"
        inputs.write_text(json.dumps(task, ensure_ascii=False) + "\n", encoding="utf-8")
        out = workdir / "out.jsonl"
        cmd = [sys.executable, "-B", str(POLICY / "app.py"), "infer",
               "--input", str(inputs), "--artifacts", str(ARTIFACTS), "--out", str(out)]
        started = time.time()
        proc = subprocess.run(cmd, cwd=str(POLICY), capture_output=True, text=True, timeout=600)
        elapsed = int((time.time() - started) * 1000)
        if proc.returncode != 0 or not out.is_file():
            return {"ok": False, "error": (proc.stderr or proc.stdout or "infer 失败").strip()[-800:]}
        row = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
        return {"ok": True, "prediction": row, "latency_ms": elapsed}


class Handler(BaseHTTPRequestHandler):
    server_version = "O2AuditDesk/1.0"

    def log_message(self, fmt, *args):  # 静音逐请求日志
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

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/api/health":
            self._send(200, {
                "ok": True,
                "artifacts": str(ARTIFACTS),
                "rules": len(POLICIES),
                "cache_files": len(list(CACHE_DIR.glob("*.json"))) if CACHE_DIR.is_dir() else 0,
                "gateway": bool(os.environ.get("OPENAI_BASE_URL") and os.environ.get("OPENAI_API_KEY")),
                "model": os.environ.get("O2_MODEL") or MODEL_CONFIG.get("model") or "(未配置)",
            })
            return
        if path in ("", "/"):
            path = "/index.html"
        target = (HERE / path.lstrip("/")).resolve()
        if HERE not in target.parents and target != HERE:
            self._send(403, {"ok": False, "error": "forbidden"})
            return
        if not target.is_file():
            self._send(404, {"ok": False, "error": "not found"})
            return
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 40 * 1024 * 1024:
            self._send(400, {"ok": False, "error": "请求体为空或过大"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError as err:
            self._send(400, {"ok": False, "error": f"JSON 解析失败：{err}"})
            return
        try:
            if path == "/api/observe":
                self._send(200, handle_observe(body))
            elif path == "/api/audit":
                self._send(200, handle_audit(body))
            else:
                self._send(404, {"ok": False, "error": "not found"})
        except KeyError as err:
            self._send(400, {"ok": False, "error": str(err)})
        except Exception as err:  # noqa: BLE001
            self._send(500, {"ok": False, "error": f"{type(err).__name__}: {err}"})


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"O2 审核台已启动：http://{args.host}:{args.port}/")
    print(f"产物：{ARTIFACTS}")
    print(f"观察缓存：{len(list(CACHE_DIR.glob('*.json'))) if CACHE_DIR.is_dir() else 0} 条")
    gw = bool(os.environ.get("OPENAI_BASE_URL") and os.environ.get("OPENAI_API_KEY"))
    print("识图网关：" + ("已配置，未命中缓存时在线识图" if gw else "未配置，只回放缓存材料"))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
