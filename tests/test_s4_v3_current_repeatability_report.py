import hashlib
import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = ROOT / "reports/s4-v3-rule-repeatability-2026-12-02-r3.json"


class S4V3CurrentRepeatabilityReportTests(unittest.TestCase):
    def test_report_binds_current_sources_frozen_inputs_and_budgets(self):
        report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
        manifest = json.loads((ROOT / "evals/s4-v3-30-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(report["evidence_kind"], "deterministic_ruleplanner_repeatability")
        self.assertTrue(report["synthetic_only"])
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["order_count"], 50_000)
        self.assertEqual(report["seed"], 20261020)
        self.assertEqual(report["counts"], {"numeric": 15, "ambiguity": 8, "refusal": 7})
        self.assertEqual(report["numeric_metric_counts"], {
            "approved_refund_amount_rate": 7,
            "approved_refund_order_rate": 8,
        })
        self.assertEqual(report["limits"]["timeout_seconds"], 2.0)
        self.assertEqual(report["limits"]["configured_max_vm_steps"], 250_000)
        self.assertEqual(report["limits"]["effective_enterprise_vm_steps"], 250_000)
        self.assertEqual(report["data_quality"]["row_counts"]["orders"], 50_000)
        self.assertEqual(report["data_quality"]["quality"]["orphan_refunds"], 0)
        self.assertEqual(report["data_quality"]["quality"]["approved_over_refund_orders"], 0)
        self.assertEqual(report["data_quality"]["quality"]["attribution_weight_sum_mismatches"], 0)
        self.assertEqual(report["data_quality"]["quality"]["weights_outside_0_1"], 0)
        self.assertTrue(report["all_runs_same_case_outcomes"])
        self.assertEqual(len(report["runs"]), 5)
        self.assertTrue(all(row["passed"] == 30 and row["numeric_oracle_passed"] == 15
                            for row in report["runs"]))
        self.assertTrue(all(row["failed_cases"] == 0 and row["status_counts"] == {
            "answered": 15, "clarify": 8, "refused": 7, "failed": 0,
        } for row in report["runs"]))
        self.assertTrue(all(row["query_count"] == 15 and
                            row["max_latency_ms"] > 0 and
                            row["p95_ms"] < report["limits"]["timeout_seconds"] * 1000 and
                            row["max_vm_steps_lower_bound"] > 0 and
                            row["max_vm_steps_lower_bound"] <= 250_000 and
                            row["timeout_interceptions"] == 0 and
                            row["vm_budget_interceptions"] == 0
                            for row in report["runs"]))
        self.assertTrue(all(row["latency_scope"] ==
                            "full local analysis call; SQL timeout is enforced separately"
                            for row in report["runs"]))
        for key, source in (
            ("runner_source_sha256", ROOT / "scripts/evaluate_s4_v3_product.py"),
            ("reproducer_source_sha256", ROOT / "scripts/reproduce_s4_v3_rule.py"),
            ("freezer_source_sha256", ROOT / "scripts/freeze_s4_v3.py"),
            ("seed_source_sha256", ROOT / "data/enterprise_seed.py"),
        ):
            self.assertEqual(report[key], hashlib.sha256(source.read_bytes()).hexdigest())
        for key in ("blind_sha256", "gold_sha256", "database_sha256", "database_fingerprint"):
            self.assertRegex(report[key], r"^[0-9a-f]{64}$")
            self.assertEqual(report[key], manifest[key])
        self.assertEqual(report["case_count"], manifest["case_count"])
        self.assertEqual(report["counts"], manifest["counts"])
        self.assertEqual(report["order_count"], manifest["order_count"])
        raw = REPORT_PATH.read_text(encoding="utf-8")
        self.assertNotRegex(raw, r'"(?:case_id|question|sql|rows|answer|failure_detail)"\s*:')
        self.assertNotRegex(raw, r"[A-Z]:\\Users\\|Bearer\s+|api[_-]?key")

    def test_readme_and_stage_link_current_p95_values(self):
        report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
        values = ", ".join(str(row["p95_ms"]) for row in report["runs"])
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        assert "(DEVELOPMENT.md)" in readme
        readme = (ROOT / "DEVELOPMENT.md").read_text(encoding="utf-8")
        stage = (ROOT / "docs/learning/stage-S4-v3.md").read_text(encoding="utf-8")
        for text in (readme, stage):
            self.assertIn(values, text)
            self.assertIn("最新已归档五轮", text)
            self.assertIn("reports/s4-v3-rule-repeatability-2026-12-02-r3.json", text)
            self.assertIn("python scripts/reproduce_s4_v3_rule.py`", text)
            self.assertNotIn("--output reports/s4-v3-rule-repeatability-2026-12-02-r3.json", text)
        self.assertRegex(values, re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:, [0-9]+(?:\.[0-9]+)?){4}$"))

    def test_business_boundary_rejects_free_text_to_sql(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        assert "(DEVELOPMENT.md)" in readme
        readme = (ROOT / "DEVELOPMENT.md").read_text(encoding="utf-8")
        for phrase in ("固定分子、分母、日期窗和数据版本", "自由 Text-to-SQL",
                       "难以稳定审计和重放", "已批准口径的问题应澄清或拒绝"):
            self.assertIn(phrase, readme)


if __name__ == "__main__":
    unittest.main()
