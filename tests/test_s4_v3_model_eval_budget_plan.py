import json
import hashlib
import unittest
from pathlib import Path

PLAN = Path(__file__).resolve().parents[1] / "reports/s4-v3-model-eval-budget-plan-2026-12-02.json"
MANIFEST = PLAN.parents[1] / "evals/s4-v3-30-manifest.json"


class S4V3ModelBudgetPlanTests(unittest.TestCase):
    def test_request_caps_peak_reserve_and_unapproved_execution_gate(self):
        p = json.loads(PLAN.read_text(encoding="utf-8"))
        self.assertEqual(p["manifest_sha256"], hashlib.sha256(MANIFEST.read_bytes()).hexdigest())
        self.assertEqual(p["case_count"] * p["rounds"], p["max_requests"])
        self.assertEqual(p["counts"], {"numeric": 15, "ambiguity": 8, "refusal": 7})
        self.assertEqual(p["per_request_cap"]["input_bytes"], 4000)
        self.assertEqual(p["per_request_cap"]["input_tokens_assumed_max"], 4000)
        self.assertEqual(p["per_request_cap"]["completion_tokens"], 960)
        self.assertEqual(p["request_policy"], {"max_calls_per_case": 2,
                                                "max_wall_seconds_per_case": 30,
                                                "max_seconds_per_request": 15})
        expected = p["max_requests"] * (
            4000 * p["pricing_usd_per_million"]["input_peak"] +
            960 * p["pricing_usd_per_million"]["output_peak"]
        ) / 1_000_000
        self.assertAlmostEqual(p["peak_reserve_usd"], expected, places=9)
        self.assertEqual(p["project_cap_usd"], 5.0)
        self.assertIsNone(p["remaining_cap_after_reserve_usd"])
        self.assertEqual(p["model_calls"], 0)
        self.assertIn("旧 22 题授权不覆盖", p["authorization"])
        self.assertEqual(p["status"], "planning_only_requires_fresh_preflight")


if __name__ == "__main__":
    unittest.main()
