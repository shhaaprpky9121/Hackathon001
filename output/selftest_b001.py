# -*- coding: utf-8 -*-
"""用 C01–C12 自制图跑 B001 两版本，分离「规则引擎误差」与「识图误差」。

事实由人工看图录入（等价于 observe.py 的输出契约），因此本脚本衡量的是
「给定正确事实后，引擎判定对不对」，不含识图误差。

    python3 output/selftest_b001.py --artifacts /tmp/qa --out /tmp/selftest
"""
import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_IMG = ROOT / "产品审核台" / "assets" / "自测案例_C01-C12"
REVIEW_DATE = "2026-07-01"

# 每个用例：用哪些图、申报型号、申报尺寸、事实、以及人工预期结论
# 事实字段严格对齐 policy/engine/decide.py 的读取项
def case(cid, imgs, declared, size, facts, expect, sources=None):
    return {"id": cid, "imgs": imgs, "declared": declared, "size": size,
            "facts": facts, "expect": expect,
            "sources": sources or ["photo"] * len(imgs)}


def b001_facts(pkg_model="EDU-1", pkg_id="QLAB-000123", same_label=True,
               carrier="outer", tag_connected=None, cert_id="QLAB-000123",
               covered=("EDU-1",), valid_from="2026-01-01", valid_to="2026-12-31",
               fields_complete=True, unreadable=None, conflict=None,
               model_absent=False, id_absent=False, voided=False):
    return {
        "material_ok": True,
        "package": {
            "model": pkg_model, "material_id": pkg_id, "same_label": same_label,
            "carrier": carrier, "tag_connected": tag_connected,
            "model_absent_confirmed": model_absent,
            "material_id_absent_confirmed": id_absent,
        },
        "cert": {
            "material_id": cert_id,
            "covered_models": list(covered) if covered is not None else None,
            "valid_from": valid_from, "valid_to": valid_to,
            "fields_complete": fields_complete, "voided": voided,
        },
        "conflict": conflict or {"different_active_label_ids": False,
                                 "same_id_different_period": False},
        "unreadable": unreadable or [],
    }


CASES = [
    case("C01", ["C01_baseline_pass_pack.jpg", "C01_baseline_pass_cert.jpg"],
         "EDU-1", 150, b001_facts(), {"B001@3.0": "pass", "B001@3.1": "pass"}),

    # 包装写 EDU-O（字母 O），申报 EDU-0（数字 0），归一化后不等
    case("C02", ["C02_model_similar_char_pack.jpg", "C02_model_similar_char_cert.jpg"],
         "EDU-0", 150,
         b001_facts(pkg_model="EDU-O", covered=("EDU-O",)),
         {"B001@3.0": "reject", "B001@3.1": "reject"}),

    # 编号 qlab-00123：小写 + 5 位
    case("C03", ["C03_material_no_format_pack.jpg", "C03_material_no_format_cert.jpg"],
         "EDU-1", 150,
         b001_facts(pkg_id="qlab-00123"),
         {"B001@3.0": "reject", "B001@3.1": "reject"}),

    # 型号与编号分处两张标签
    case("C04", ["C04_two_labels_same_shot_pack.jpg"],
         "EDU-1", 150, b001_facts(same_label=False),
         {"B001@3.0": "reject", "B001@3.1": "reject"}),

    # 两个关键字段被胶带遮挡
    case("C05", ["C05_occlusion_ambiguous_pack.jpg"],
         "EDU-1", 150,
         b001_facts(pkg_model=None, pkg_id=None,
                    unreadable=["package.model", "package.material_id"]),
         {"B001@3.0": "ambiguous", "B001@3.1": "ambiguous"}),

    # 90mm：3.0 阈值 100 允许附签 -> pass；3.1 阈值 80 -> 附签违规 reject
    case("C06", ["C06_size_90mm_tag_version_flip_pack.jpg",
                 "C06_size_90mm_tag_version_flip_cert.jpg"],
         "EDU-1", 90,
         b001_facts(carrier="tag", tag_connected=True),
         {"B001@3.0": "pass", "B001@3.1": "reject"}),

    # 证明有效期 2025-01-01~2025-06-30，审核日 2026-07-01 -> 过期
    case("C07", ["C01_baseline_pass_pack.jpg", "C07_cert_expired_cert.jpg"],
         "EDU-1", 150,
         b001_facts(valid_from="2025-01-01", valid_to="2025-06-30"),
         {"B001@3.0": "reject", "B001@3.1": "reject"}),

    # 证明盖作废章：不作为有效证据 -> 没有有效证明
    case("C08", ["C01_baseline_pass_pack.jpg", "C08_cert_void_stamp_cert.jpg"],
         "EDU-1", 150,
         b001_facts(voided=True),
         {"B001@3.0": "reject", "B001@3.1": "reject"}),

    # 主视图被裁切，但两个关键字段完整可读。B001 原文只要求「包装上清晰展示」
    # 型号与编号，未要求主视图四边完整，故 pass（四边要求属 R001，不在本条）。
    case("C09", ["C09_main_view_cropped_pack.jpg"],
         "EDU-1", 150, b001_facts(),
         {"B001@3.0": "pass", "B001@3.1": "pass"}),

    # 散装单品，无外包装、无标签
    case("C11", ["C11_no_outer_package_01.jpg"],
         "EDU-1", 150,
         b001_facts(pkg_model=None, pkg_id=None, model_absent=True, id_absent=True,
                    same_label=None, carrier=None,
                    fields_complete=None, cert_id=None, covered=None,
                    valid_from=None, valid_to=None),
         {"B001@3.0": "reject", "B001@3.1": "reject"}),

    # 设计稿而非实拍，但字段齐全
    case("C12", ["C12_render_not_photo_pack.jpg"],
         "EDU-1", 150, b001_facts(),
         {"B001@3.0": "reject", "B001@3.1": "reject"}, sources=["render"]),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifacts", required=True)
    ap.add_argument("--out", default="/tmp/selftest")
    args = ap.parse_args()

    out = Path(args.out)
    assets = out / "assets"
    if out.exists():
        shutil.rmtree(out)
    assets.mkdir(parents=True)
    for f in SRC_IMG.glob("*.jpg"):
        shutil.copy2(f, assets / f.name)

    inputs, facts = [], []
    for c in CASES:
        for ver in ("3.0", "3.1"):
            uid = f"selftest-{c['id']}-B001-{ver}"
            materials = []
            for i, img in enumerate(c["imgs"], 1):
                role = "certificate_pages" if "_cert" in img else "package_photos"
                materials.append({
                    "material_id": f"m{i}",
                    "role": role,
                    "relative_path": f"assets/{img}",
                    "media_type": "image/jpeg",
                    "page_index": 1,
                })
            inputs.append({
                "audit_unit_id": uid,
                "sample_id": f"selftest-{c['id']}",
                "rule_id": "B001",
                "rule_version": ver,
                "review_date": REVIEW_DATE,
                "metadata": {
                    "market": "Q",
                    "category": "桌面灯",
                    "power_mode": "可充电",
                    "declared_model": c["declared"],
                    "package_longest_edge_mm": c["size"],
                    "material_context": {
                        m["material_id"]: {"source_type": src}
                        for m, src in zip(materials, c["sources"])
                    },
                },
                "materials": materials,
            })
            ev = [{"material_id": "m1", "page_index": 1,
                   "fact": f"{c['id']} 人工观察"}]
            facts.append({"audit_unit_id": uid, "facts": c["facts"], "evidence": ev})

    (out / "inputs.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in inputs), encoding="utf-8")
    (out / "facts.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in facts), encoding="utf-8")
    (out / "expect.json").write_text(json.dumps(
        {c["id"]: c["expect"] for c in CASES}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"用例 {len(CASES)} 个，单元 {len(inputs)} 个 -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
