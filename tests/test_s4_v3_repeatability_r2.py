import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = ROOT / "reports/s4-v3-rule-repeatability-2026-12-02-r2.json"


class S4V3RepeatabilityR2Tests(unittest.TestCase):
    def test_aggregate_report_is_hash_bound_and_contains_no_case_payload(self):
        report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
        self.assertEqual(report["case_count"], 30)
        self.assertEqual(report["counts"], {"numeric": 15, "ambiguity": 8, "refusal": 7})
        self.assertEqual(len(report["runs"]), 5)
        self.assertTrue(all(row["passed"] == 30 and row["numeric_oracle_passed"] == 15
                            for row in report["runs"]))
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["runner_source_sha256"], hashlib.sha256(
            (ROOT / "scripts/evaluate_s4_v3_product.py").read_bytes()).hexdigest())
        for key in ("blind_sha256", "gold_sha256", "database_sha256", "database_fingerprint"):
            self.assertRegex(report[key], r"^[0-9a-f]{64}$")
        raw = REPORT_PATH.read_text(encoding="utf-8")
        self.assertNotRegex(raw, r'"(?:case_id|question|sql|rows|expected|answer|run_id)"\s*:')
        self.assertNotRegex(raw, r"[A-Z]:\\Users\\|Bearer\s+|api[_-]?key")
        self.assertEqual(set(report), {"schema_version", "suite_id", "evidence_kind", "synthetic_only",
                                       "model_calls", "case_count", "counts", "runs", "runner_source_sha256",
                                       "blind_sha256", "gold_sha256", "database_sha256", "database_fingerprint",
                                       "limits", "limitations"})


if __name__ == "__main__":
    unittest.main()
