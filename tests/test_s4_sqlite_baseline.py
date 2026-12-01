import tempfile
import unittest
from pathlib import Path

from data.enterprise_seed import create_enterprise_database
from scripts.benchmark_s4_sqlite_baseline import benchmark


class S4SqliteBaselineTests(unittest.TestCase):
    def test_reports_sqlite_only_plan_timing_and_vm_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            database = create_enterprise_database(Path(directory) / "synthetic.sqlite", order_count=1000)
            report = benchmark(database, warmups=1, repeats=5)

        self.assertEqual(report["order_count"], 1000)
        self.assertEqual(report["repetitions"], 5)
        self.assertEqual(report["query_result_group_count"], 4)
        self.assertTrue(report["query_plan"])
        self.assertFalse(report["sqlite_vm_instructions"]["measurement_capped"])
        self.assertEqual(report["sqlite_vm_instructions"]["budget_exceeded"],
                         report["sqlite_vm_instructions"]["observed"] > 250_000)
        self.assertIn("does not test InsightPilot runner", report["sqlite_vm_instructions"]["scope"])
        self.assertIsNone(report["product_evaluation"]["product_p95_ms"])
        self.assertIsNone(report["product_evaluation"]["safety_case_results"])


if __name__ == "__main__":
    unittest.main()
