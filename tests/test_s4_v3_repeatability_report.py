import json
import hashlib
import re
import tempfile
import unittest
from pathlib import Path

from scripts.evaluate_s4_v3_product import run

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports/s4-v3-rule-repeatability-2026-12-02.json"


class S4V3RepeatabilityReportTests(unittest.TestCase):
    def test_five_real_runs_keep_frozen_hashes_and_aggregate_only_outputs(self):
        outcomes = []
        with tempfile.TemporaryDirectory() as directory:
            for index in range(5):
                target = Path(directory) / f"run-{index + 1}.json"
                report = run(ROOT, target)
                serialized = target.read_text(encoding="utf-8")
                self.assertNotIn('"cases"', serialized)
                self.assertNotRegex(serialized, r'"(?:question|gold|sql|rows|failure_detail)"\s*:')
                outcomes.append({row["case_id"]: (row["status"], row["status_passed"],
                                                   row["oracle_passed"], row["passed"])
                                 for row in report["cases"]})
                self.assertEqual(report["passed"], 30)
                self.assertEqual(report["numeric_oracle_passed"], 15)
            self.assertTrue(all(item == outcomes[0] for item in outcomes[1:]))
            manifest = json.loads((ROOT / "evals/s4-v3-30-manifest.json").read_text(encoding="utf-8"))
            for path_key, hash_key in (("evals/s4-v3-30-blind.jsonl", "blind_sha256"),
                                       (".tmp/s4-v3-30/gold.json", "gold_sha256"),
                                       (".tmp/s4-v3-30/labels.json", "labels_sha256"),
                                       (".tmp/s4-v3-30/enterprise-50k-250k.sqlite", "database_sha256")):
                self.assertEqual(hashlib.sha256((ROOT / path_key).read_bytes()).hexdigest(), manifest[hash_key])

    def test_report_has_only_aggregate_repeatability_contract(self):
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        self.assertEqual(report["suite_id"], "s4-v3-30")
        self.assertTrue(report["synthetic_only"])
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["counts"], {"numeric": 15, "ambiguity": 8, "refusal": 7})
        self.assertEqual(len(report["runs"]), 5)
        self.assertTrue(all(r["passed"] == 30 and r["numeric_oracle_passed"] == 15
                            for r in report["runs"]))
        for key in ("source_sha256", "blind_sha256", "gold_sha256", "database_sha256"):
            self.assertRegex(report[key], r"^[0-9a-f]{64}$")
        serialized = REPORT.read_text(encoding="utf-8")
        self.assertNotRegex(serialized, r"[A-Z]:\\Users\\|Bearer\s+|api[_-]?key|\"question\"\s*:|\"sql\"\s*:")
        self.assertTrue(all(set(row) == {"run", "passed", "numeric_oracle_passed", "p95_ms"}
                            for row in report["runs"]))


if __name__ == "__main__":
    unittest.main()
