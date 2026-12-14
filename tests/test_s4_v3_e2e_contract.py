import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.evaluate_s4_v3_product import run
from scripts.freeze_s4_v3 import DATES, NUMERIC, freeze
from insightpilot.planner import QueryPlan
from insightpilot.rule_baseline import RulePlanner
from insightpilot.metrics import METRICS


class RejectUnauthorizedMetricPlanner:
    def __init__(self):
        self.calls = 0
        self.delegate = RulePlanner()

    def plan(self, question):
        self.calls += 1
        if self.calls == 1:
            return QueryPlan("not_authorized_metric", "2026-10-01", "2026-10-02", None, None)
        return self.delegate.plan(question)


class S4V3EndToEndContractTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix="s4-v3-contract-")
        self.root = Path(self.tempdir.name)
        self.manifest = freeze(self.root)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_two_product_runs_match_and_keep_aggregate_outputs_private(self):
        reports = []
        case_vectors = []
        for index in range(2):
            output = self.root / f"aggregate-{index}.json"
            report = run(self.root, output)
            reports.append(json.loads(output.read_text(encoding="utf-8")))
            case_vectors.append({
                row["case_id"]: (row["status"], row["expected_status"], row["status_passed"],
                                 row["oracle_passed"], row["passed"])
                for row in report["cases"]
            })
            self.assertEqual(report["counts"], {"numeric": 15, "ambiguity": 8, "refusal": 7})
            self.assertEqual(report["passed"], 30)
            self.assertEqual(report["numeric_oracle_passed"], 15)
            self.assertEqual(report["model_calls"], 0)
            self.assertEqual(report["query_limits"]["timeout_seconds"], 2.0)
            self.assertEqual(report["query_limits"]["configured_max_vm_steps"], 250_000)
            self.assertEqual(report["query_limits"]["effective_enterprise_vm_steps"], 250_000)
            self.assertLessEqual(report["latency_ms"]["max"], 2_000)
            self.assertLessEqual(max(row["vm_instructions_at_1000_step_intervals"]
                                     for row in report["cases"]), 250_000)
            self.assertEqual({status: sum(row["status"] == status for row in report["cases"])
                              for status in ("answered", "clarify", "refused")},
                             {"answered": 15, "clarify": 8, "refused": 7})
            serialized = output.read_text(encoding="utf-8")
            self.assertNotRegex(serialized, r'"(?:cases|question|gold|sql|rows|failure_detail)"\s*:')
        self.assertEqual(case_vectors[0], case_vectors[1])
        self.assertEqual(reports[0]["blind_sha256"], self.manifest["blind_sha256"])
        self.assertEqual(reports[0]["gold_sha256"], self.manifest["gold_sha256"])
        self.assertEqual(reports[0]["database_sha256"], self.manifest["database_sha256"])

    def test_unknown_metric_is_rejected_and_failure_case_is_retained(self):
        output = self.root / "failed-aggregate.json"
        with patch("insightpilot.rule_baseline.RulePlanner", RejectUnauthorizedMetricPlanner):
            report = run(self.root, output)
        first = report["cases"][0]
        self.assertEqual(first["status"], "failed")
        self.assertEqual(first["stage"], "planning")
        self.assertEqual(first["reason"], "unknown_metric_version")
        self.assertEqual(report["passed"], 29)
        self.assertEqual(len(report["cases"]), 30)
        public = output.read_text(encoding="utf-8")
        self.assertNotRegex(public, r'"(?:cases|question|gold|sql|rows|failure_detail)"\s*:')

    def test_numeric_specs_use_catalog_metrics_valid_slices_and_effective_windows(self):
        self.assertEqual({metric: sum(spec[1] == metric for spec in NUMERIC)
                          for metric in {spec[1] for spec in NUMERIC}},
                         {"approved_refund_order_rate": 8, "approved_refund_amount_rate": 7})
        for index, (_case, metric_id, dimension, _region) in enumerate(NUMERIC):
            with self.subTest(metric=metric_id, dimension=dimension):
                metric = METRICS[metric_id]
                start, end = DATES[index]
                self.assertIn(dimension, metric.valid_dimensions)
                self.assertGreaterEqual(start, metric.effective_from)
                self.assertLess(start, end)

    def test_each_frozen_artifact_hash_drift_fails_closed(self):
        artifacts = (
            (self.root / "evals/s4-v3-30-blind.jsonl", "blind_sha256"),
            (self.root / self.manifest["gold_path"], "gold_sha256"),
            (self.root / self.manifest["labels_path"], "labels_sha256"),
            (self.root / self.manifest["database_path"], "database_sha256"),
        )
        for index, (path, hash_key) in enumerate(artifacts):
            frozen = path.read_bytes()
            try:
                path.write_bytes(frozen + b"\n")
                with self.subTest(artifact=hash_key):
                    with self.assertRaisesRegex(ValueError, f"frozen artifact hash mismatch: {hash_key}"):
                        run(self.root, self.root / f"drift-{index}.json")
            finally:
                path.write_bytes(frozen)

    def test_reproducibility_command_reports_only_aggregate_contract(self):
        from scripts.reproduce_s4_v3_rule import reproduce

        result = reproduce()
        self.assertTrue(result["all_runs_same_case_outcomes"])
        self.assertEqual(result["counts"], {"numeric": 15, "ambiguity": 8, "refusal": 7})
        self.assertTrue(all(row["passed"] == 30 and row["numeric_oracle_passed"] == 15
                            for row in result["runs"]))
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotRegex(serialized, r'"(?:question|gold|sql|rows|case_id)"\s*:')
        runner_path = Path(__file__).resolve().parents[1] / "scripts/evaluate_s4_v3_product.py"
        self.assertEqual(result["runner_source_sha256"], hashlib.sha256(runner_path.read_bytes()).hexdigest())

    def test_documented_direct_command_runs_from_repository_root(self):
        root = Path(__file__).resolve().parents[1]
        script = root / "scripts/reproduce_s4_v3_rule.py"
        environment = os.environ.copy()
        environment.update({"LLM_API_KEY": "test-only", "LLM_BASE_URL": "http://127.0.0.1",
                            "LLM_MODEL": "test-only"})
        completed = subprocess.run([sys.executable, str(script)], cwd=root, env=environment,
                                   capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["counts"], {"numeric": 15, "ambiguity": 8, "refusal": 7})
        self.assertTrue(all(item["passed"] == 30 for item in result["runs"]))
        self.assertEqual(result["model_calls"], 0)

    def test_readme_documents_five_p95_values_and_safe_command(self):
        report_path = Path(__file__).resolve().parents[1] / "reports/s4-v3-rule-repeatability-2026-12-02-r3.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        expected = ", ".join(str(row["p95_ms"]) for row in report["runs"])
        readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
        assert "(DEVELOPMENT.md)" in readme
        readme = (Path(__file__).resolve().parents[1] / "DEVELOPMENT.md").read_text(encoding="utf-8")
        stage = (Path(__file__).resolve().parents[1] / "docs/learning/stage-S4-v3.md").read_text(encoding="utf-8")
        self.assertIn(expected, readme)
        self.assertIn(expected, stage)
        self.assertIn("reports/s4-v3-rule-repeatability-2026-12-02-r3.json", readme)
        self.assertIn("reports/s4-v3-rule-repeatability-2026-12-02-r3.json", stage)
        self.assertIn("python scripts/reproduce_s4_v3_rule.py", readme)
        self.assertIn("python scripts/reproduce_s4_v3_rule.py", stage)


if __name__ == "__main__":
    unittest.main()
