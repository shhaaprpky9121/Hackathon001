# -*- coding: utf-8 -*-
"""把人工复核的 facts 导入观察缓存（缓存种子）。

人工看图录的 facts 不能直接进运行时（不可复现、无法交付），但可以按缓存格式
落到磁盘，供 infer 回放。这样没有模型密钥时也能跑通端到端，且与模型结果的
来源前后可区分（source=seed）。

    python3 seed_cache.py --facts observed_facts.jsonl \
        --input audit_inputs.jsonl --artifacts BUILD_DIR \
        [--cache /path/to/cache]

facts JSONL 每行：{"audit_unit_id": "...", "facts": {...}, "evidence": [...]}
evidence 的 material_id 必须属于该单元材料，导入时转成材料序号存储。
"""
import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "engine"))
sys.path.insert(0, str(HERE))

from contracts import read_rows  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--facts", required=True, help="人工复核的 facts JSONL")
    ap.add_argument("--input", required=True, help="对应 audit_inputs.jsonl")
    ap.add_argument("--artifacts", required=True, help="build 产物目录")
    ap.add_argument("--cache", help="缓存目录；缺省取 O2_OBSERVE_CACHE 或 policy/.observe_cache")
    args = ap.parse_args()

    if args.cache:
        os.environ["O2_OBSERVE_CACHE"] = args.cache
    from observe import FACT_SHAPES, fingerprint  # 延迟导入，确保环境变量先生效

    engine = Path(args.artifacts) / "engine"
    policies = json.loads((engine / "policy.json").read_text(encoding="utf-8"))
    input_path = Path(args.input)
    tasks = {t["audit_unit_id"]: t for t in read_rows(input_path)}
    rows = list(read_rows(args.facts))

    written, skipped = 0, []
    for record in rows:
        uid = record.get("audit_unit_id")
        task = tasks.get(uid)
        if task is None:
            skipped.append((uid, "unit_not_in_input"))
            continue
        key = f"{task['rule_id']}@{task['rule_version']}"
        policy = policies.get(key)
        if policy is None:
            skipped.append((uid, f"policy_missing:{key}"))
            continue
        id_to_index = {m["material_id"]: i for i, m in enumerate(task["materials"])}
        evidence = []
        for e in record.get("evidence", []) or []:
            index = e.get("material_index")
            if index is None:
                index = id_to_index.get(e.get("material_id"))
            if index is None or not e.get("fact"):
                continue
            item = {"material_index": index, "fact": e["fact"]}
            if "bbox" in e:
                item["bbox"] = e["bbox"]
            evidence.append(item)
        payload = {
            "facts": record.get("facts", {}),
            "evidence": evidence,
            "source": "seed",
        }
        try:
            params = policy["policy_params"]
            kind = "b001" if task["rule_id"] == "B001" else params["decision_type"]
            shape = params["facts"] if kind == "fact_checks" else FACT_SHAPES[kind]
            fp = fingerprint(task, policy, input_path.parent, shape)
        except Exception as err:  # noqa: BLE001
            skipped.append((uid, f"fingerprint_failed:{err}"))
            continue
        from observe import _cache_store  # noqa: PLC0415
        _cache_store(fp, payload)
        written += 1

    cache = os.environ.get("O2_OBSERVE_CACHE") or str(HERE / ".observe_cache")
    print(f"写入缓存 {written} 条 -> {cache}")
    if skipped:
        print(f"跳过 {len(skipped)} 条：")
        for uid, why in skipped[:10]:
            print(f"  {uid}  {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
