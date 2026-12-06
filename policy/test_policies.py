"""Regression tests against the compiled submission, using structured facts."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from build import build, path_digest

HERE = Path(__file__).resolve().parent
DATE = "2029-07-12"
DATES = dict(valid_from="2029-07-01", valid_to=DATE)
DOCS = dict(two_documents=True, first_void=False, second_void=False,
            first_number="N", second_number="N", first_contact="甲", second_contact="甲")
COMPONENTS = [{"component_id": "A", "model": "M-1"}, {"component_id": "B", "model": "M-2"}]
PRACTICE = {"scenario": {"is_practice_box": True}}
# Each tuple gives metadata, conforming facts, and the facts changed for the negative case.
CASES = {
    2: ({"required_faces": ["front", "back"]}, {"photo_faces": ["front", "back"]}, {"photo_faces": ["front"]}),
    3: ({"expected_page_count": 2}, {"printed_pages": [1, 2]}, {"printed_pages": [1, 3]}),
    4: ({"scenario": {"uses_tag": True}}, {"connected_in_one_photo": True}, {"connected_in_one_photo": False}),
    5: ({}, {"main_field_obscured": True, "unobscured_same_field": True}, {"unobscured_same_field": False}),
    6: ({"material_context": {"image": {"source_type": "photo"}}}, {"identifiers_in_photo": True}, {"identifiers_in_photo": False}),
    7: ({"declared_model": "A0-1"}, {"package_model": "ａ０ １"}, {"package_model": "AO1"}),
    8: ({"declared_component_models": ["A1", "B2"]}, {"component_models": ["b-2", "a1", "A1"]}, {"component_models": ["A1", "B2", "C3"]}),
    9: ({"scenario": {"independent_sale": True}, "declared_quantity": 2}, {"serial_numbers": ["001", "01"]}, {"serial_numbers": ["001", "００１"]}),
    10: ({"declared_model": "Main"}, {"primary_model": "MAIN"}, {"primary_model": "Compatible"}),
    11: ({"old_model": "Old", "declared_model": "New"}, {"package_model": "Old", "one_to_one_replacement": True, "replacement_from": "Old", "replacement_to": "New"}, {"one_to_one_replacement": False}),
    12: ({"declared_model": "A01"}, {"package_model": "a01"}, {"package_model": "AOI"}),
    13: ({}, {"material_number": "ＱＬＡＢ－０００１２３"}, {"material_number": "qlab-000123"}),
    14: ({}, {"batch": "20280229-001"}, {"batch": "20290229-001"}),
    15: ({}, {"quantity_text": "3件"}, {"quantity_text": "3.0件"}),
    16: ({}, {"support_url": "https://example.test"}, {"support_url": "https:///path"}),
    17: ({}, {"start_date": DATE, "end_date": DATE}, {"end_date": "2029-07-11"}),
    18: ({"language_mode": "双语"}, {"chinese_name": "灯", "english_name": "Light"}, {"english_name": " "}),
    19: ({}, {"primary_label_on_front": True}, {"primary_label_on_front": False}),
    20: ({}, {"serial_on_product": True}, {"serial_on_product": False}),
    21: ({}, {"same_label": True}, {"same_label": False}),
    23: ({}, {"cut_crosses_model": False, "cut_crosses_number": False}, {"cut_crosses_number": True}),
    24: ({}, {"standard_front": True, "mark_center_y": 0.5}, {"mark_center_y": 0.5001}),
    25: ({"scenario": {"declared_mark_type": "圆标"}}, {"closed_circle": True, "hollow": True, "text_inside": False}, {"hollow": False}),
    26: ({}, {"closed_triangle": True, "solid_dot_count": 1, "dot_inside": True}, {"solid_dot_count": 2}),
    27: ({}, {"circle_visible": True, "square_visible": True, "circle_x": 0.2, "square_x": 0.4}, {"circle_x": 0.4}),
    28: ({"scenario": {"declared_color_version": "蓝版"}}, {"dot_colors": ["蓝色"]}, {"dot_colors": ["黄色"]}),
    29: ({}, {"front_complete": True, "star_count": 3}, {"star_count": 4}),
    30: ({}, {"standard_front": True, "mark_height": 15, "character_height": 10}, {"mark_height": 14.999}),
    31: ({}, {"practice_text": "仅供\n练习使用"}, {"practice_text": "练习用"}),
    32: ({}, {"indoor_only_visible": True, "outdoor_long_term_visible": False}, {"outdoor_long_term_visible": True}),
    33: ({}, {"steps": ["１ 连接底座", "2 固定主体", "3 检查连接"]}, {"steps": ["1 连接底座", "3 检查连接", "2 固定主体"]}),
    34: ({"scenario": {"can_disassemble_in_storage": True}}, {"instructions": "使用时不可拆卸，收纳时可拆卸"}, {"instructions": "使用时可拆卸，收纳时不可拆卸"}),
    35: ({"language_mode": "双语"}, {"warning": "保持干燥 Keep dry"}, {"warning": "保持干燥 keep dry"}),
    36: ({}, {"warning_required": True, "warning": "请勿倒置"}, {"warning": "请倒置"}),
    37: ({"declared_capacity_ml": 1000}, {"capacity": [1, "L"]}, {"capacity": [1000, "ml"]}),
    38: ({}, {"net_weight": [1, "kg"], "gross_weight": [1000, "g"]}, {"gross_weight": [999, "g"]}),
    39: ({"declared_height_cm": 30}, {"height_low": [300, "mm"], "height_high": [35, "cm"]}, {"height_low": [301, "mm"]}),
    40: ({}, {"filler_a": 33.3, "filler_b": 33.3, "filler_c": 33.4}, {"filler_c": 33.399}),
    41: ({}, {"front_weight": [1, "kg"], "back_weight": [990, "g"]}, {"back_weight": [989.999, "g"]}),
    42: ({"production_date": "2029-06-12"}, {"practice_window_declared": True}, {"production_date": "2029-06-11"}),
    43: ({}, {"first_page_number": "N"}, {"first_page_number": ""}),
    44: ({}, DATES, {"valid_to": "2029-07-11"}),
    45: ({"declared_model": "A1"}, {"complete_model_entries": True, "covered_models": ["a-1"]}, {"covered_models": ["A*"]}),
    46: ({}, {"void_mark": False}, {"void_mark": True}),
    47: ({"required_document_version": "3.0"}, {"document_version": "3.0"}, {"document_version": "3.1"}),
    48: ({"withdrawal_date": "2029-07-13"}, {**DATES, "issued_date": "2029-07-01"}, {"valid_to": "2029-07-11"}),
    49: ({"declared_material_number": "N-1"}, {"package_number": "N-1", "document_number": "N-1"}, {"document_number": "N1"}),
    50: ({"declared_components": COMPONENTS}, {"document_components": COMPONENTS}, {"document_components": [{"component_id": "A", "model": "M2"}, {"component_id": "B", "model": "M1"}]}),
    51: ({}, {"numeric_batch": "0007", "range_low": "7", "range_high": "10"}, {"numeric_batch": "0011"}),
    52: ({"declared_model": "A"}, {"model_specs": [{"model": "A", "spec": "S"}, {"model": "B", "spec": "M"}], "package_spec": "S"}, {"package_spec": "M"}),
    53: ({}, {"photo_model": "M-1", "attachment_model": "m1", "photo_number": "001", "attachment_number": "001"}, {"attachment_number": "1"}),
    54: ({}, DOCS, {"second_contact": "乙"}),
    56: ({"declared_quantity": 2}, {"contents_list": True}, {"contents_list": False}),
    57: ({}, {"outer_number_visible": False, "tag_number_visible": True, "tag_connected": True}, {"tag_connected": False}),
    58: ({"production_date": "2026-01-01"}, {"package_model": "NEW-A"}, {"package_model": "OLD-A"}),
    59: (PRACTICE, {"box_is_blue": False, "front_hollow_circle": True}, {"front_hollow_circle": False}),
    60: (PRACTICE, {"outer_model_visible": True, "tag_model_visible": False}, {"outer_model_visible": False}),
}


def main():
    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        artifacts = work / "artifacts"
        manifest = build(artifacts)
        policies = json.loads((artifacts / "engine/policy.json").read_text(encoding="utf-8"))
        expected = {f"R{n:03}@3.0" for n in CASES}
        assert len(expected) == 57
        assert {k for k, p in policies.items() if p["policy_params"].get("decision_type") == "fact_checks"} == expected
        digest = path_digest(artifacts / "engine")[0]
        assert len(manifest["entries"]) == 62
        assert all(entry["sha256"] == digest for entry in manifest["entries"])

        tasks, records, expectations = [], [], []
        def case(n, metadata, facts, label, app="applicable", code=None,
                 evidence_page=1, version="3.0"):
            uid = str(len(tasks))
            tasks.append(dict(audit_unit_id=uid, rule_id="B001" if n == 0 else f"R{n:03}",
                              rule_version=version,
                              sample_id=uid, review_date=DATE, metadata=metadata,
                              materials=[dict(material_id="image", page_index=1,
                                              role="package_photos", relative_path="sample.png",
                                              media_type="image/png")]))
            evidence = [] if evidence_page is None else [
                dict(material_id="image", page_index=evidence_page, fact="结构化回归用例的观察")
            ]
            records.append(dict(audit_unit_id=uid, facts=facts, evidence=evidence))
            expectations.append((label, app, code))

        for n, (metadata, valid, changes) in CASES.items():
            case(n, metadata, valid, "pass")
            bad = {**valid, **changes}
            if n == 42:
                metadata = {**metadata, "production_date": bad.pop("production_date")}
            case(n, metadata, bad, "ambiguous" if n == 54 else "reject")
            # Null/omitted observations should never be promoted to confirmed absence.
            if n == 3:
                case(n, metadata, {"printed_pages": [1, None]}, "ambiguous")
            elif n not in (54,):
                conditional = {11, 36, 42}
                case(n, metadata, {}, "ambiguous", "unknown" if n in conditional else "applicable")

        case(4, {"scenario": {"uses_tag": False}}, {}, "pass", "not_applicable")
        case(6, {"material_context": {"image": {"source_type": "render"}}}, {}, "reject")
        case(7, {"declared_model": "X"}, {"absent": ["package_model"]}, "reject")
        case(9, {"scenario": {"independent_sale": True}, "declared_quantity": 3},
             {"serial_numbers": ["1", "1", None]}, "reject")
        case(28, {"scenario": {"declared_color_version": "蓝版"}, "image_color_mode": "grayscale"},
             {"dot_colors": []}, "ambiguous", code="insufficient_evidence")
        case(35, {}, {"absent": ["warning"]}, "ambiguous")
        case(44, {}, {"valid_from": "2029-02-30"}, "reject")
        case(48, {"withdrawal_date": DATE}, {**DATES, "issued_date": "2029-07-01"}, "reject")
        case(48, {"withdrawal_date": "2029-07-01"}, {**DATES, "issued_date": DATE},
             "ambiguous", code="withdrawal_before_issue")
        case(54, {}, {**DOCS, "second_contact": None}, "ambiguous")
        case(54, {}, {**DOCS, "second_void": True}, "pass", "not_applicable")
        case(56, {"declared_quantity": 1}, {}, "pass", "not_applicable")
        case(56, {"declared_quantity": "2"}, {}, "ambiguous", "unknown")
        case(57, {}, {"outer_number_visible": True, "tag_connected": False}, "pass")
        case(58, {"production_date": "2025-12-31"}, {"package_model": "OLD-A"}, "pass")
        case(59, PRACTICE, {"box_is_blue": True, "front_hollow_circle": False},
             "ambiguous", code="same_level_conflict")
        case(60, {**PRACTICE, "package_longest_edge_mm": 35},
             {"outer_model_visible": False, "tag_model_visible": True},
             "ambiguous", code="undefined_size_threshold")
        case(60, PRACTICE, {"outer_model_visible": None, "tag_model_visible": False}, "ambiguous")
        case(5, {}, {"main_field_obscured": False}, "pass")
        case(50, {"declared_components": COMPONENTS}, {"document_components": [
            {"component_id": "A", "model": "M2"}, {"component_id": "B", "model": None}
        ]}, "reject")
        case(50, {"declared_components": COMPONENTS}, {"document_components": [
            COMPONENTS[0], {"component_id": "B", "model": None}
        ]}, "ambiguous")
        case(52, {"declared_model": "A"}, {"package_spec": "S", "model_specs": [
            {"model": "A", "spec": "S"}, {"model": "B", "spec": "X"}, {"model": "B", "spec": "Y"}
        ]}, "reject")
        for visible in (True, False):
            case(59, {**PRACTICE, "declared_color_name": "蓝色"},
                 {"box_is_blue": False, "front_hollow_circle": visible},
                 "ambiguous", code="same_level_conflict", evidence_page=None)
        case(22, {"package_longest_edge_mm": 80}, {"carrier": "outer"}, "ambiguous")
        case(22, {"package_longest_edge_mm": 80}, {"carrier": "outer", "material_number_present": False}, "reject")
        case(22, {"package_longest_edge_mm": 80}, {"carrier": "outer", "material_number_present": True}, "pass")
        case(7, {"declared_model": "é1"}, {"package_model": "É-1"}, "pass")
        for page, code in ((None, "required_visual_evidence_missing"),
                           (True, "invalid_evidence_identifier_or_page"),
                           (1.0, "invalid_evidence_identifier_or_page")):
            case(7, {"declared_model": "A1"}, {"package_model": "A1"}, None, None,
                 code, evidence_page=page)
        for version in ("3.0", "3.1"):
            case(0, {"market": "Q", "category": "桌面灯", "power_mode": "可充电",
                     "declared_model": "A1", "package_longest_edge_mm": 100},
                 {"package": {"model": "A1", "material_id": "QLAB-000001",
                              "carrier": "outer", "same_label": True},
                  "cert": {**DATES, "material_id": "QLAB-000001"}},
                 "ambiguous", version=version)
        case(7, {}, {"material_ok": False}, None, None, "material_unavailable")
        case(7, {}, {}, None, None, "facts_unavailable")
        records.pop()

        for file, rows in (("input", tasks), ("facts", records)):
            (work / file).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        subprocess.run([sys.executable, str(HERE / "infer.py"), "--artifacts", str(artifacts),
                        "--input", str(work / "input"), "--facts", str(work / "facts"),
                        "--output", str(work / "output")], check=True)
        actual = [json.loads(line) for line in (work / "output").read_text().splitlines()]
        assert len(actual) == len(tasks)
        sys.path.insert(0, str(artifacts / "engine"))
        sys.dont_write_bytecode = True
        from contracts import prediction_errors

        for prediction, task, (label, app, code) in zip(actual, tasks, expectations):
            key = f"{task['rule_id']}@{task['rule_version']}"
            assert not prediction_errors(prediction, task, policies[key]["artifact"]["version"])
            assert (prediction["label"], prediction["applicability"]) == (label, app), (task, prediction, label, app)
            if code:
                assert prediction["reason_code"] == code, (task, prediction, code)
        assert path_digest(artifacts / "engine")[0] == digest
        print(f"62 个构建条目；57 条新 policy，{len(actual)} 个事实层断言通过。")


if __name__ == "__main__":
    main()
