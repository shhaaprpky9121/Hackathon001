#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行前体检：这套产物现在能拿分吗？三个问题一次答完。

    python3 policy/check_artifacts.py

  1. 产物完整性：62 版 policy 是否齐、engine 摘要是否与 manifest 一致
     （摘要对不上 = 有人手改过产物，或 build 半途中断，评分会判产物不匹配）
  2. 观察缓存覆盖率：公开开发集 64 个教学单元里，有几个能靠缓存回放跑通
     （覆盖率不是 64/64，说明改过 facts 结构或换过图，公开集演示会掉）
  3. 识图模式：没有模型密钥时，缓存**只**覆盖这 64 个教学单元；
     隐藏评测集换图必然未命中，结论会变成 facts_unavailable / ambiguous

退出码：0 可以演示且链路完整；1 有必须在评测前修掉的问题。
"""
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "engine"))

from observe import FACT_SHAPES, fingerprint  # noqa: E402

ARTIFACTS = Path(os.environ.get("O2_ARTIFACTS") or (ROOT / "artifacts"))
INPUTS = ROOT / "O2_AI商品审核官_资料包" / "03_公开开发集" / "inputs"


def path_digest(root):
    import hashlib

    inv = {}
    for f in sorted(x for x in Path(root).rglob("*") if x.is_file()):
        inv[str(f.relative_to(root))] = hashlib.sha256(f.read_bytes()).hexdigest()
    canon = json.dumps(inv, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def cache_cover(policies):
    """公开集每个单元按引擎同一指纹查缓存；返回 (命中, 总数, 未命中单元)。"""
    lines = [json.loads(x) for x in
             (INPUTS / "audit_inputs.jsonl").read_text(encoding="utf-8").splitlines()
             if x.strip()]
    hit, miss = 0, []
    cache_dir = ARTIFACTS / ".observe_cache"
    for t in lines:
        key = f"{t['rule_id']}@{t['rule_version']}"
        policy = policies.get(key)
        if policy is None:
            miss.append((t["audit_unit_id"], "无该版本产物"))
            continue
        task = {"rule_id": t["rule_id"], "rule_version": t["rule_version"],
                "materials": [{"material_id": m["material_id"],
                               "page_index": m["page_index"],
                               "media_type": m["media_type"],
                               "relative_path": m["relative_path"],
                               "role": m.get("role")} for m in t["materials"]]}
        # 与 observe.observe() 同一套 shape 选择，指纹才对得上
        kind = "b001" if t["rule_id"] == "B001" else policy["policy_params"]["decision_type"]
        shape = (policy["policy_params"]["facts"] if kind == "fact_checks"
                 else FACT_SHAPES[kind])
        found = (cache_dir / (fingerprint(task, policy, INPUTS, shape) + ".json")).is_file()
        if found:
            hit += 1
        else:
            miss.append((t["audit_unit_id"], key))
    return hit, len(lines), miss


def main():
    problems, warnings = [], []

    if not (ARTIFACTS / "engine" / "policy.json").is_file():
        print("[FAIL] 找不到产物：先 cd policy && python3 -B app.py build "
              "--rules ../O2_AI商品审核官_资料包/04_最小对接样例/rules.jsonl "
              "--config ../O2_AI商品审核官_资料包/04_最小对接样例/config.json --out ../artifacts")
        return 1

    policies = json.loads((ARTIFACTS / "engine" / "policy.json").read_text(encoding="utf-8"))
    manifest = json.loads((ARTIFACTS / "artifact_manifest.json").read_text(encoding="utf-8"))
    print(f"产物目录：{ARTIFACTS}")
    print(f"规则版本：{len(policies)} 版 / manifest {len(manifest['entries'])} 条")
    if len(policies) != 62:
        problems.append(f"规则版本应为 62，实际 {len(policies)}")

    actual = path_digest(ARTIFACTS / "engine")
    if actual != manifest["entries"][0]["sha256"]:
        problems.append("engine 摘要与 manifest 不一致：产物被手改过，或 build 未跑完")
    else:
        print("engine 摘要：与 manifest 一致")

    hit, total, miss = cache_cover(policies)
    print(f"公开集缓存覆盖率：{hit}/{total}")
    if hit < total:
        warnings.append("缓存未覆盖全部公开集单元，断网/无密钥演示会掉到 "
                        "facts_unavailable：" + ", ".join(u for u, _ in miss[:6]))

    base, key, model = (os.environ.get("OPENAI_BASE_URL"),
                        os.environ.get("OPENAI_API_KEY"),
                        os.environ.get("O2_MODEL"))
    cache_off = (os.environ.get("O2_OBSERVE_CACHE") or "").strip().lower() in ("off", "0", "false", "no")
    if base and key:
        from urllib.parse import urlsplit

        host = (urlsplit(base).hostname or "")
        looks_mock = ("mock" in (model or "").lower()
                      or host in ("127.0.0.1", "localhost", "::1"))
        print("识图模式：在线（网关 " + host + " / " + str(model) + "）"
              + ("，缓存已关闭" if cache_off else "，缓存优先"))
        if looks_mock:
            warnings.append("网关指向本机地址或模型名含 mock：这多半是本地 mock，"
                            "返回的“事实”不可信。评测得换成真实视觉模型，否则隐藏集全错且看不出错")
        else:
            print("  下一步：python3 policy/check_gateway.py 验证小字识别准不准")
    else:
        print("识图模式：仅缓存回放（未配置 OPENAI_BASE_URL / OPENAI_API_KEY）")
        warnings.append("隐藏评测集换图后必然命中不到缓存，基础质量 20 分会归零；"
                        "评测环境必须配好网关，或把密钥与模型名写进运行说明")

    if problems:
        print("\n[FAIL]")
        for p in problems:
            print("  • " + p)
    if warnings:
        print("\n[WARN]")
        for w in warnings:
            print("  • " + w)
    if not problems and not warnings:
        print("\n[OK] 产物完整、公开集可回放、识图链路已配置")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
