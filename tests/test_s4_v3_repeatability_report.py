import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports/s4-v3-rule-repeatability-2026-12-02.json"


class S4V3RepeatabilityReportTests(unittest.TestCase):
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
