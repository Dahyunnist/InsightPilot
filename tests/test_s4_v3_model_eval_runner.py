import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from insightpilot.config import Settings
from insightpilot.enterprise_evaluate import EvaluationBudget
from insightpilot.metrics import METRICS
from insightpilot.planner import OpenAICompatiblePlanner
from scripts import run_s4_v3_model_eval as runner

PUBLIC_PREFLIGHT = runner.ROOT / "reports/s4-v3-model-eval-preflight-2026-12-02.json"


class _FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps({"usage": {"prompt_tokens": 10, "completion_tokens": 2},
                           "choices": [{"message": {"content": '{"clarify":true}'}}]}).encode()


class S4V3ModelEvalRunnerTests(unittest.TestCase):
    def test_zero_call_preflight_verifies_freeze_and_reports_hard_caps(self):
        with patch("insightpilot.planner.urllib.request.urlopen", side_effect=AssertionError("network call")) as urlopen:
            report = runner.preflight()
        urlopen.assert_not_called()
        self.assertEqual(report["status"], "blocked_fresh_balance_and_authorization_required")
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["maximum_requests"], 150)
        self.assertAlmostEqual(report["peak_reserve_usd"], 0.3528)
        self.assertEqual(report["input_fields"], ["question", "candidate_metrics", "allowed_metric_ids"])
        self.assertIn("gold", report["excluded_from_outbound"])
        self.assertEqual(report["provider_balance"]["status"], "not_checked")

    def test_public_preflight_summary_has_only_review_fields(self):
        report = json.loads(PUBLIC_PREFLIGHT.read_text(encoding="utf-8"))
        self.assertEqual(report["suite_id"], "s4-v3-30")
        self.assertEqual(report["status"], "blocked_fresh_balance_and_authorization_required")
        self.assertEqual(report["counts"], {"numeric": 15, "ambiguity": 8, "refusal": 7})
        self.assertEqual(report["actual_requests"], 0)
        self.assertEqual(report["maximum_requests"], 150)
        self.assertAlmostEqual(report["peak_reserve_usd"], 0.3528)
        self.assertEqual(report["provider_balance"], "not_checked")
        self.assertEqual(report["ledger_freshness"], "unknown_timestamp_not_verified_for_execution")
        self.assertEqual(report["runner_source_sha256"], runner._sha(Path(runner.__file__)))
        def object_keys(value):
            if isinstance(value, dict):
                return set(value).union(*(object_keys(item) for item in value.values()))
            if isinstance(value, list):
                return set().union(*(object_keys(item) for item in value)) if value else set()
            return set()
        self.assertFalse(object_keys(report) & {"question", "case_id", "cases", "query_results",
                                                "available_usd", "gold"})

    def test_actual_serialized_model_user_payload_has_only_approved_fields(self):
        captured = []

        def fake_urlopen(request, timeout):
            captured.append(json.loads(request.data.decode("utf-8")))
            return _FakeResponse()

        settings = Settings(api_key="test-only", base_url="http://127.0.0.1/v1", model="test-only",
                            timeout_seconds=1, max_completion_tokens=960, database_path=Path("unused"))
        planner = OpenAICompatiblePlanner(settings, max_prompt_bytes_per_call=runner.INPUT_CAP_BYTES)
        metric_id = next(iter(METRICS))
        with patch("insightpilot.planner.urllib.request.urlopen", side_effect=fake_urlopen):
            planner._complete("synthetic question", [metric_id], [metric_id])
        user_payload = json.loads(captured[0]["messages"][1]["content"])
        self.assertEqual(set(user_payload), set(runner.EXPECTED_OUTBOUND_FIELDS))
        self.assertEqual(captured[0]["max_tokens"], runner.OUTPUT_CAP_TOKENS)
        self.assertLessEqual(sum(len(message["content"].encode("utf-8"))
                                 for message in captured[0]["messages"]), runner.INPUT_CAP_BYTES)
        self.assertNotIn("gold", captured[0]["messages"][1]["content"].lower())

    def test_five_run_budget_is_shared_by_primary_and_format_repair_requests(self):
        budget = runner.S4EvaluationBudget(cap_usd=runner.peak_reserve_usd(), max_calls=runner.MAX_REQUESTS,
                                           prompt_tokens=runner.INPUT_CAP_TOKENS,
                                           completion_tokens=runner.OUTPUT_CAP_TOKENS)
        for _ in range(runner.MAX_REQUESTS):
            budget.reserve()
            budget.record(None)
        self.assertAlmostEqual(budget.reserved_usd, 0.3528)
        with self.assertRaisesRegex(RuntimeError, "budget exhausted"):
            budget.reserve()

    def test_midrun_failure_writes_aggregate_partial_report_only(self):
        calls = {"count": 0}

        class FakeCore:
            def __init__(self, *_args, **_kwargs):
                pass

            def analyze(self, _question):
                calls["count"] += 1
                if calls["count"] == 2:
                    raise RuntimeError("synthetic runner failure")
                return {"status": "refused", "reason": "synthetic_test"}

        fresh = datetime.now(timezone.utc).isoformat()
        settings = Settings(api_key="unused", base_url="http://127.0.0.1/v1", model="synthetic",
                            timeout_seconds=1, max_completion_tokens=960,
                            database_path=Path(".tmp/s4-v3-30/enterprise-50k-250k.sqlite"))
        with tempfile.TemporaryDirectory() as td, patch.object(runner, "InsightPilot", FakeCore):
            out = Path(td) / "aggregate.json"
            report = runner.evaluate(
                runner.ROOT, settings,
                {"sufficient": True, "available_usd": 1.0}, out,
                {"remaining_usd": 1.0, "checked_at_utc": fresh},
                planner_factory=lambda *_args: object(),
            )
            saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["failure_class"], "RuntimeError")
        self.assertEqual(report["rounds_completed"], 0)
        self.assertEqual(report["actual_requests"], 0)
        self.assertEqual(report["passed_per_round"], [0])
        self.assertNotIn("cases", saved)
        self.assertNotRegex(json.dumps(saved), r'"question"\s*:')
        self.assertNotRegex(json.dumps(saved), r'"gold"\s*:')

    def test_stale_or_insufficient_ledger_evidence_fails_before_planner(self):
        settings = Settings(api_key="unused", base_url="http://127.0.0.1/v1", model="synthetic",
                            timeout_seconds=1, max_completion_tokens=960,
                            database_path=Path("unused"))
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError, "evidence"):
                runner.evaluate(runner.ROOT, settings,
                                {"sufficient": True, "available_usd": 1.0},
                                Path(td) / "out.json",
                                {"remaining_usd": 1.0, "checked_at_utc": "2020-01-01T00:00:00Z"},
                                planner_factory=lambda *_args: self.fail("planner called"))
        fresh = datetime.now(timezone.utc).isoformat()
        for remaining in (0.35, 5.01, float("nan")):
            with self.subTest(remaining=remaining), self.assertRaisesRegex(ValueError, "evidence"):
                runner._validate_fresh_ledger_evidence({"remaining_usd": remaining,
                                                        "checked_at_utc": fresh})


if __name__ == "__main__":
    unittest.main()
