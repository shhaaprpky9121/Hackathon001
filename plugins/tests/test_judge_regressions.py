"""Regression tests for discrepancies found against the public judge contracts."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_boundaries import evidence_plugin as evidence, metric_core, pred, ref, task

PLUGINS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGINS))

import evaluate_cli
import loader
import runner


class EvidenceCases(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.material = {"material_id": "m1", "role": "certificate_pages", "page_index": 2,
                         "media_type": "application/pdf", "relative_path": "proof.pdf"}
        self.item = {"material_id": "m1", "page_index": 2, "fact": "材料编号 QLAB-753"}
        (self.root / "proof.pdf").touch()

    def evaluate(self, *items, **options):
        audit = dict(task("u1"), materials=[self.material])
        result = dict(pred("u1", "pass"), evidence=items)
        result["evidence"] = list(items)
        return evidence.evaluate([audit], [result], [], {"assets_root": str(self.root), **options})

    def test_multiple_structural_issues_count_once_and_skip_content(self):
        bad = dict(self.item, page_index=1, bbox=None, fact=" ")
        with patch.object(evidence, "_pdf_text") as reader:
            report = self.evaluate(bad)
        m = report["metrics"]
        self.assertEqual(m["reference_validity_rate"], 0)
        self.assertEqual(m["reference_invalid_count"], 1)
        self.assertEqual((m["page_out_of_range_count"], m["bbox_invalid_count"], m["fact_empty_count"]), (1, 1, 1))
        self.assertEqual(m["content_not_evaluated_count"], 1)
        reader.assert_not_called()

    def test_distinguishes_absent_id_from_invalid_box_and_duplicate(self):
        with patch.object(evidence, "_pdf_text", return_value=self.item["fact"]) as reader:
            report = self.evaluate(self.item, self.item, dict(self.item, material_id="other", bbox=[0, 0, 0, 0]))
        m = report["metrics"]
        self.assertEqual(m["reference_validity_rate"], 1 / 3)
        self.assertEqual((m["duplicate_evidence_count"], m["material_missing_count"], m["bbox_invalid_count"]), (1, 1, 1))
        self.assertEqual(m["content_verified_count"], 1)
        reader.assert_called_once()

    def test_pdf_requires_complete_fact_and_respects_source_page(self):
        with patch.object(evidence, "_pdf_text", return_value="材料编号 QLAB-753826"):
            m = self.evaluate(self.item)["metrics"]
        self.assertEqual(m["grounded_rate"], 0)
        self.assertEqual(m["content_unsupported_count"], 1)
        self.assertFalse(evidence._contains_fact("不合格", "合格"))

        with patch.object(evidence, "_pdf_text", return_value="材料编号 ＱＬＡＢ-７５３"):
            m = self.evaluate(self.item, dict(self.item, bbox=[0, 0, 1, 1]))["metrics"]
        self.assertEqual(m["content_verified_count"], 1)
        self.assertEqual(m["unverifiable_count"], 1)
        self.assertEqual(m["bbox_coverage"], 0.5)

        with patch.object(evidence, "_pdf_text", return_value=evidence._OUT_OF_RANGE):
            m = self.evaluate(self.item)["metrics"]
        self.assertEqual(m["page_out_of_range_count"], 1)
        self.assertEqual(m["content_verified_count"], 0)

    def test_report_replays_model_comparison_from_the_actual_material(self):
        material = dict(self.material, role="package_photos")
        audit = task("u1", rule="R010")
        audit.update(materials=[material], metadata={"declared_model": "EDU-753"})
        prediction = pred("u1", "reject", rule_id="R010")
        prediction["evidence"] = [dict(self.item, fact="引擎称主型号是 EDU-753")]
        policy = {
            "artifact": {"version": prediction["artifact_version"]},
            "source_quotes": ["包装主型号须与申报型号一致"],
            "policy_params": {"decision_type": "fact_checks", "applies_when": True, "checks": [
                {"name": "主型号匹配", "test": {"model_eq": ["$facts.primary_model",
                                                           "$task.metadata.declared_model"]}},
            ]},
        }
        with patch.object(evidence, "_pdf_text", return_value="主型号：EDU-268"):
            report = evidence.evaluate([audit], [prediction], [], {
                "assets_root": str(self.root), "rule_policies": {"R010@3.0": policy},
            })

        unit = report["diagnostics"][0]
        self.assertEqual(unit["evidence"][0]["content_status"], "unsupported")
        self.assertEqual(unit["verified_facts"][0]["value"], "EDU-268")
        self.assertEqual(unit["verified_facts"][0]["page_index"], 2)
        self.assertEqual(unit["rule_checks"][0]["status"], "not_met")
        self.assertEqual(unit["rule_checks"][0]["inputs"], {
            "facts.primary_model": "EDU-268", "metadata.declared_model": "EDU-753",
        })
        self.assertEqual(report["metrics"]["units_with_material_checks"], 1)

    def test_nonlocal_material_path_is_not_read(self):
        self.material["relative_path"] = "../proof.pdf"
        with patch.object(evidence, "_pdf_text") as reader:
            report = self.evaluate(self.item)
        self.assertEqual(report["diagnostics"][0]["evidence"][0]["content_reason"], "invalid_material_path")
        reader.assert_not_called()

    def test_ocr_uses_only_the_requested_region_and_reuses_recognition(self):
        self.material.update(media_type="image/png", page_index=1)
        item = dict(self.item, page_index=1, fact="ID QLAB-753")
        header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
        tsv = "\n".join([
            header,
            "1\t1\t0\t0\t0\t0\t0\t0\t100\t100\t-1\t",
            "5\t1\t1\t1\t1\t1\t10\t10\t8\t8\t95\tID",
            "5\t1\t1\t1\t1\t2\t20\t10\t35\t8\t96\tQLAB-753",
        ])
        with patch.object(evidence.shutil, "which", return_value="/usr/bin/test-ocr"), patch.object(
                evidence.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout=tsv)) as read:
            m = self.evaluate(dict(item, bbox=[0, 0, 0.6, 0.2]),
                              dict(item, bbox=[0, 0, 0.2, 0.2]), ocr="tesseract")["metrics"]
            read.assert_called_once()
        self.assertEqual(m["content_verified_count"], 1)
        self.assertEqual(m["unverifiable_count"], 1)


class QualityCases(unittest.TestCase):
    def test_artifact_manifest_missing_entry_and_wrong_version(self):
        task_rows, refs, outputs = [task("u1")], [ref("u1", "pass")], [pred("u1", "pass")]
        self.assertEqual(metric_core.metric(refs, outputs, task_rows, {})["issues"]["u1"],
                         ["rule_artifact_not_built"])
        self.assertEqual(metric_core.metric(refs, outputs, task_rows, {"R001@3.0": "other"})["issues"]["u1"],
                         ["artifact_version_not_executed"])
        self.assertEqual(metric_core.metric(refs, outputs, task_rows, {"R001@3.0": "art-v1"})["correct"], 1)

    def test_duplicate_organizer_task_rejected(self):
        with self.assertRaisesRegex(ValueError, "重复"):
            metric_core.metric([], [], [task("u1"), task("u1")])


class DriverCases(unittest.TestCase):
    def test_strict_input_rejects_duplicate_keys(self):
        with self.assertRaisesRegex(ValueError, "重复 JSON 键"):
            evaluate_cli.strict_json('{"label":"pass","label":"reject"}')

    def test_bad_manifest_does_not_block_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, data in (("bad", []), ("bad-timeout", {
                "plugin_id": "bad-timeout", "plugin_version": "1", "input_schema_version": "1.3.1",
                "module": "adapter", "function": "evaluate", "timeout_seconds": True,
            }), ("good", {
                "plugin_id": "good", "plugin_version": "1", "input_schema_version": "1.3.1",
                "module": "adapter", "function": "evaluate", "timeout_seconds": 2,
            })):
                (root / name).mkdir()
                (root / name / "manifest.json").write_text(json.dumps(data))
            result = loader.registry(tmp)
        self.assertEqual(list(result["plugins"]), ["good"])
        self.assertEqual(len(result["broken"]), 2)

    def test_invalid_output_is_distinct_from_crash(self):
        for operation in ("invalid", "invalid_number"):
            with self.subTest(operation=operation):
                report, meta = runner.run_plugin(
                    f"_probe:{operation}", [], [], [], {}, timeout=5,
                    extra_path=str(PLUGINS / "tests"))
                self.assertEqual(meta["error_code"], "plugin_invalid_output")
                self.assertEqual(report["metrics"], {})

    def test_mutation_status_matches_error(self):
        report, meta = runner.run_plugin("_probe:mutate", [], [], [], {}, timeout=5,
                                         extra_path=str(PLUGINS / "tests"))
        self.assertEqual(report["errors"][0]["code"], "readonly_input_violated")
        self.assertEqual(meta["error_code"], "readonly_input_violated")
        self.assertIs(meta["readonly_ok"], False)

    def test_output_alias_cannot_destroy_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, alias = Path(tmp) / "source.jsonl", Path(tmp) / "alias.jsonl"
            source.write_text("{}\n")
            alias.hardlink_to(source) if hasattr(alias, "hardlink_to") else source.link_to(alias)
            with self.assertRaisesRegex(ValueError, "不能覆盖"):
                evaluate_cli.check_report_path(alias, [source])
            self.assertEqual(source.read_text(), "{}\n")

    def test_cli_compares_inside_one_quality_invocation_and_respects_disable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = {"inputs": task("u1"), "references": ref("u1", "pass"), "outputs": pred("u1", "pass"),
                    "baseline": pred("u1", "pass", artifact_version="old")}
            for key, value in data.items():
                (root / key).write_text(json.dumps(value) + "\n")
            for key, version in (("current-manifest", "art-v1"), ("baseline-manifest", "old")):
                (root / key).write_text(json.dumps({"entries": [
                    {"rule_id": "R001", "rule_version": "3.0", "artifact_version": version}]}))
            out = root / "report"
            cmd = [sys.executable, "-B", str(PLUGINS / "evaluate_cli.py"), "--plugin", "all",
                   "--inputs", str(root / "inputs"), "--outputs", str(root / "outputs"),
                   "--references", str(root / "references"), "--compare", str(root / "baseline"),
                   "--artifact-manifest", str(root / "current-manifest"),
                   "--baseline-artifact-manifest", str(root / "baseline-manifest"), "--out", str(out)]
            subprocess.run(cmd, check=True, capture_output=True)
            report = json.loads(out.read_text())
            self.assertEqual(report["comparison"]["counts"]["unchanged"], 1)
            self.assertEqual(report["plugins"]["o2.quality"]["meta"]["invocations"], 1)
            self.assertTrue(report["inputs"]["readonly_ok"])

            subprocess.run(cmd + ["--disable", "quality"], check=True, capture_output=True)
            report = json.loads(out.read_text())
            self.assertFalse(report["comparison"]["available"])
            self.assertEqual(report["disabled"]["o2.quality"]["invocations"], 0)
            self.assertIn("o2.evidence", report["plugins"])


if __name__ == "__main__":
    unittest.main()
