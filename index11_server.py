#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HTTP entry point for the GreenPass review desk.

Run with ``python3 index11_server.py`` (default 127.0.0.1:8770).
"""

import argparse
import base64
import json
import os
import re
import sys
import time
import zipfile
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from xml.etree.ElementTree import ParseError

import case_store
import dashboard
import gap_ledger
import ingest
import model_settings
import plugin_registry as registry
import shot_guide
from audit_runtime import ARTIFACTS, POLICIES, ROOT, build_manifest, read_jsonl, route_rules

try:
    model_settings.apply()
except Exception as error:
    sys.stderr.write("读取本地网关配置失败：%s\n" % error)

import audit_service
import evaluation_service
import rule_admin


def _query_value(query, name):
    for part in query.split("&"):
        if part.startswith(name + "="):
            return unquote(part.split("=", 1)[1])
    return None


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
            return self._send(200, evaluation_service.batch_status())
        if path == "/api/push/config":
            return self._send(200, {"ok": True, "config": evaluation_service.push_config()})
        if path == "/api/policy/builds":
            return self._send(200, build_manifest())
        if path == "/api/policy/build-jobs":
            receipts = sorted(rule_admin.BUILD_JOBS.glob("B-*/job.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            return self._send(200, {"ok": True, "jobs": [json.loads(p.read_text(encoding="utf-8")) for p in receipts[:5]]})
        if path == "/api/rules/state":
            state = rule_admin.load_rule_state()
            return self._send(200, {"ok": True, "imported": len(state.get("imported") or {}),
                                    "builds": state.get("builds") or {},
                                    "runs": (state.get("runs") or [])[-8:]})
        if path == "/api/lfunc":
            try:
                return self._send(200, rule_admin.lfunc_payload())
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/activation":
            return self._send(200, rule_admin.activation_payload())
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
            try:
                role = _query_value(query, "role") or ""
                channel = _query_value(query, "channel")
                if role == "merchant" and not channel:
                    channel = "merchant"
                rows = case_store.list_cases(
                    status=_query_value(query, "status"), rule=_query_value(query, "rule"), day=_query_value(query, "day"),
                    limit=int(_query_value(query, "limit") or 200), owner=_query_value(query, "owner"), channel=channel,
                    include_test=(_query_value(query, "include_test") != "0"))
                return self._send(200, {"ok": True, "cases": rows, "role": role,
                                        "channel": channel, "stats": case_store.stats()})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/cases/review-queue":
            query = urlparse(self.path).query
            try:
                role = _query_value(query, "role") or "platform"
                channel = _query_value(query, "channel")
                if role == "merchant" and not channel:
                    channel = "merchant"
                include_test = _query_value(query, "include_test") != "0"
                items = case_store.review_queue(owner=_query_value(query, "owner"), channel=channel,
                                                include_test=include_test)
                return self._send(200, {"ok": True, "items": items,
                                        "stats": case_store.review_stats(
                                            owner=_query_value(query, "owner"), channel=channel,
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
                detail["observed"] = audit_service.observations_for(case_id, detail)
                return self._send(200, {"ok": True, "case": detail})
            except KeyError as err:
                return self._send(404, {"ok": False, "error": str(err)[:200]})
        if path == "/api/gaps":
            query = urlparse(self.path).query
            role = "merchant" if "role=merchant" in query else "platform"
            try:
                return self._send(200, gap_ledger.aggregate(
                    role, owner=_query_value(query, "owner"), channel=_query_value(query, "channel"),
                    include_test=(_query_value(query, "include_test") != "0")))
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
            return self._send(200, {"ok": True, "config": model_settings.status(), "usage": usage})
        if path == "/api/policy/batches":
            return self._send(200, {"ok": True, "batches": evaluation_service.available_batches()})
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
                code, payload = rule_admin.run_rule_build(str(body.get("rule_key") or ""))
            except (OSError, ValueError) as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/policy/regression":
            try:
                code, payload = rule_admin.handle_regression(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:300]}
            return self._send(code, payload)
        if path == "/api/rules/import":
            try:
                code, payload = rule_admin.rules_import(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/rules/build":
            try:
                code, payload = rule_admin.rules_build(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/demo/scenario":
            try:
                code, payload = rule_admin.demo_scenario(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/lfunc/run":
            try:
                return self._send(200, rule_admin.lfunc_payload(True))
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:400]})
        if path == "/api/activation/activate":
            try:
                code, payload = rule_admin.activation_activate(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/activation/rollback":
            try:
                code, payload = rule_admin.activation_rollback(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/policy/evaluate":
            try:
                code, payload = evaluation_service.handle_evaluate(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:600]}
            return self._send(code, payload)
        if path == "/api/policy/batch-audit":
            try:
                code, payload = evaluation_service.handle_batch(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:400]}
            return self._send(code, payload)
        if path == "/api/push/config":
            try:
                return self._send(200, {"ok": True, "config": evaluation_service.save_push_config(body)})
            except ValueError as err:
                return self._send(400, {"ok": False, "error": str(err)[:200]})
        if path == "/api/push/test":
            result = evaluation_service.post_webhook(body.get("text") or "O2 审核台：推送通道测试，收到即通。")
            return self._send(200 if result.get("ok") else 400, {"ok": bool(result.get("ok")), **result})
        if path == "/api/model/config":
            try:
                return self._send(200, {"ok": True, "config": model_settings.save(body)})
            except ValueError as err:
                return self._send(400, {"ok": False, "error": str(err)[:300]})
            except Exception as err:
                return self._send(500, {"ok": False, "error": str(err)[:300]})
        if path == "/api/model/test":
            try:
                return self._send(200, {"ok": True,
                                        **model_settings.test(body.get("profile") or "vision")})
            except RuntimeError as err:
                return self._send(400, {"ok": False, "error": str(err)[:300]})
            except Exception as err:
                return self._send(502, {"ok": False, "error": f"连接失败：{type(err).__name__} {str(err)[:200]}"})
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
        if path == "/api/cases":
            try:
                materials, notes = ingest.expand_materials(body.get("materials") or [])
                review_date = body.get("review_date") or date.today().isoformat()
                case = case_store.new_case(body.get("declaration"), review_date,
                                           materials,
                                           source=body.get("source") or "merchant",
                                           owner=body.get("owner") or "",
                                           channel=body.get("channel"))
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
                    code, payload = audit_service.handle_case_audit({**body, "case_id": case_id})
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
                    code, payload = audit_service.handle_case_audit({**body, "case_id": case_id,
                                                      "rule_ids": keys})
                except KeyError as err:
                    code, payload = 404, {"ok": False, "error": str(err)[:200]}
                except Exception as err:
                    code, payload = 500, {"ok": False, "error": str(err)[:600]}
                return self._send(code, payload)
        if path == "/api/precheck":
            try:
                code, payload = audit_service.handle_precheck(body)
            except Exception as err:
                code, payload = 500, {"ok": False, "error": str(err)[:300]}
            return self._send(code, payload)
        if path == "/api/policy/audit":
            try:
                code, payload = audit_service.handle_audit(body)
            except Exception as err:  # 引擎异常也要给页面一个可读的理由
                code, payload = 500, {"ok": False, "error": str(err)[:600]}
            return self._send(code, payload)
        return self._send(404, {"ok": False, "error": "not found"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    m = build_manifest()
    audit_service.MANIFEST = m
    print("O2 审核台（index11）")
    print(f"  http://{a.host}:{a.port}/")
    print(f"  产物 {m['counts']['policies']} 条 · 观察缓存 {m['counts']['cache_files']} 条 · 识图模式 {m['observe_mode']}")
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
