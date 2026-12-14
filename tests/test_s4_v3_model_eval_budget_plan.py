import json
import hashlib
import unittest
from pathlib import Path

PLAN = Path(__file__).resolve().parents[1] / "reports/s4-v3-model-eval-budget-plan-2026-12-02.json"
MANIFEST = PLAN.parents[1] / "evals/s4-v3-30-manifest.json"
ROOT = PLAN.parents[1]


class S4V3ModelBudgetPlanTests(unittest.TestCase):
    def test_readme_separates_22_case_model_result_from_s4_30_case_boundary_suite(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        assert "(DEVELOPMENT.md)" in readme
        readme = (ROOT / "DEVELOPMENT.md").read_text(encoding="utf-8")
        comparison = json.loads((ROOT / "reports/ip4-retrieval-ablation-model.json").read_text(encoding="utf-8"))
        preflight = json.loads((ROOT / "reports/s4-v3-model-eval-preflight-2026-12-02.json").read_text(encoding="utf-8"))
        arms = {row["arm"]: row for row in comparison["arms"]}
        self.assertEqual(comparison["suite_id"], "insightpilot-ip4-offline-prep-v1")
        self.assertEqual(comparison["observed_api_calls"], 42)
        self.assertEqual(comparison["observed_peak_price_estimate_usd"], 0.0401622)
        self.assertEqual((arms["retrieval_on"]["passed"], arms["retrieval_on"]["total"]), (21, 22))
        self.assertEqual((arms["retrieval_off"]["passed"], arms["retrieval_off"]["total"]), (10, 22))
        self.assertEqual(preflight["actual_requests"], 0)
        self.assertEqual(preflight["provider_balance"], "not_checked")
        self.assertEqual(preflight["ledger_freshness"], "unknown_timestamp_not_verified_for_execution")
        self.assertIn("S4 v3 是独立 30 题安全/预算边界集", readme)
        self.assertIn("开启检索 21/22，关闭检索 10/22，42 次请求", readme)
        self.assertIn("不能把这 22 题当作 S4 v3 的前 22 题", readme)
        self.assertIn("最多 16 次", readme)
        self.assertIn("$0.037632", readme)
        self.assertIn("¥0.28224", readme)
        self.assertIn("不构成端到端 10 分钟硬保证", readme)
        self.assertIn("本轮未发送推理请求", readme)
        self.assertIn("该检索消融证据仍限于上述 22 题", readme)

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
        self.assertEqual(p["project_cap_usd"], 15.0)
        self.assertIsNone(p["remaining_cap_after_reserve_usd"])
        self.assertEqual(p["model_calls"], 0)
        self.assertIn("旧 22 题授权不覆盖", p["authorization"])
        self.assertEqual(p["status"], "planning_only_requires_fresh_preflight")


if __name__ == "__main__":
    unittest.main()
