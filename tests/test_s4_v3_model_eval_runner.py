import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from insightpilot.config import Settings
from insightpilot.enterprise_evaluate import EvaluationBudget
from insightpilot.metrics import METRICS
from insightpilot.planner import OpenAICompatiblePlanner, PlanError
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
    def test_semantic_cache_pair_plan_is_full_suite_and_two_pass_budgeted(self):
        with patch.dict(os.environ, {"LLM_MODEL": "synthetic-test-model"}):
            plan = runner.build_run_plan(semantic_cache_pair=True, rounds=2)
        self.assertEqual(plan["status"], "plan_ready_no_network")
        self.assertEqual(plan["inference_calls"], 0)
        self.assertEqual(plan["plan"]["selected_case_count"], 30)
        self.assertEqual(plan["plan"]["rounds"], 2)
        self.assertEqual(plan["plan"]["max_provider_requests"], 120)
        self.assertAlmostEqual(plan["plan"]["peak_reserve_usd"], 0.28224)
        self.assertEqual(plan["plan"]["semantic_cache_mode"], "shared_agent_cold_then_warm")
        self.assertEqual(plan["plan"]["model"], "synthetic-test-model")

    def test_semantic_cache_pair_plan_requires_explicit_model_identity(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "requires LLM_MODEL"):
                runner.build_run_plan(semantic_cache_pair=True, rounds=2)

    def test_semantic_cache_pair_reuses_one_core_and_reports_cold_warm_cost(self):
        _, _, cases, _, _, labels_path = runner._load_freeze()
        labels = json.loads(labels_path.read_text(encoding="utf-8"))
        kinds = {case["question"]: labels[case["case_id"]] for case in cases}
        instances = []

        class FakePlanner:
            def __init__(self, _settings, budget):
                self.budget = budget

            def begin_case(self):
                pass

        class FakeCore:
            def __init__(self, planner, *_args, **_kwargs):
                self.planner = planner
                self.cache = set()
                instances.append(self)

            def analyze(self, question):
                kind = kinds[question]
                if kind != "numeric":
                    return {"status": "clarify" if kind == "ambiguity" else "refused",
                            "cache_hit": False, "model_call_count": 0, "model_calls": [], "elapsed_ms": 1.0}
                cache_hit = question in self.cache
                if not cache_hit:
                    self.cache.add(question)
                    usage = {"prompt_tokens": 10, "completion_tokens": 2}
                    self.planner.budget.reserve()
                    self.planner.budget.record(usage)
                    calls = [{"latency_ms": 5.0, "usage": usage}]
                else:
                    calls = []
                return {"status": "answered", "cache_hit": cache_hit,
                        "model_call_count": len(calls), "model_calls": calls,
                        "elapsed_ms": 2.0, "plan": {}, "metric": {}}

        fresh = datetime.now(timezone.utc).isoformat()
        with patch.dict(os.environ, {"LLM_MODEL": "synthetic-test-model"}):
            paired_plan = runner.build_run_plan(semantic_cache_pair=True, rounds=2)
        settings = Settings(api_key="unused", base_url="http://127.0.0.1/v1", model="synthetic",
                            timeout_seconds=1, max_completion_tokens=960,
                            database_path=runner.ROOT / ".tmp/s4-v3-30/enterprise-50k-250k.sqlite")
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {"LLM_MODEL": "synthetic-test-model"}), \
                patch.object(runner, "InsightPilot", FakeCore):
            root = Path(td)
            report = runner.evaluate(
                runner.ROOT, settings, {"sufficient": True, "available_usd": 1.0}, root / "paired.json",
                {"remaining_usd": 1.0, "checked_at_utc": fresh},
                authorization_id="synthetic-cache-pair-test", checkpoint_path=root / "checkpoint.json",
                planner_factory=FakePlanner, rounds=2, semantic_cache_pair=True,
                approval_plan_sha256=paired_plan["plan_sha256"],
            )

        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["actual_requests"], 15)
        self.assertEqual(len(instances), 1)
        cold = report["semantic_cache_comparison"]["cold_round"]
        warm = report["semantic_cache_comparison"]["warm_round"]
        self.assertEqual(cold["analysis_count"], 30)
        self.assertEqual(cold["model_calls"], 15)
        self.assertEqual(cold["cache_hits"], 0)
        self.assertEqual(warm["analysis_count"], 30)
        self.assertEqual(warm["model_calls"], 0)
        self.assertEqual(warm["cache_hits"], 15)
        self.assertEqual(report["semantic_cache_comparison"]["model_calls_saved"], 15)
        self.assertGreater(report["semantic_cache_comparison"]["observed_cost_savings_usd"], 0)

    def test_cache_summary_uses_standard_even_sample_medians(self):
        summary = runner._round_cache_summary({
            "a": {"elapsed_ms": 2.0, "model_call_count": 1,
             "model_calls": [{"latency_ms": 4.0, "usage": {"prompt_tokens": 1, "completion_tokens": 1}}]},
            "b": {"elapsed_ms": 8.0, "model_call_count": 1,
             "model_calls": [{"latency_ms": 10.0, "usage": {"prompt_tokens": 1, "completion_tokens": 1}}]},
        }, per_call_usd=0.001)
        self.assertEqual(summary["median_analysis_latency_ms"], 5.0)
        self.assertEqual(summary["median_provider_latency_ms"], 7.0)

    def test_resume_restores_only_successful_cold_semantic_plans(self):
        inserted = []
        core = SimpleNamespace(
            semantic_cache=SimpleNamespace(put=lambda question, plan, **scope: inserted.append((question, plan, scope))),
            tenant_id="tenant-a",
            semantic_model={"catalog_version": "catalog-v1"},
        )
        cases = [
            {"case_id": "good", "question": "synthetic question"},
            {"case_id": "refused", "question": "refused question"},
            {"case_id": "bad-version", "question": "incomplete checkpoint"},
        ]
        cold_results = {
            "good": {"status": "answered", "cache_hit": False, "metric": {"id": "metric-a"},
                     "plan": {"start_date_inclusive": "2026-01-01", "end_date_exclusive": "2026-02-01",
                              "region": None, "dimension": None, "periods": [], "metric_version": "v1"},
                     "data_version": "dataset-v1", "data_fingerprint": "fingerprint-a"},
            "refused": {"status": "refused", "cache_hit": False, "metric": {"id": "metric-a"},
                        "plan": {"start_date_inclusive": "2026-01-01", "end_date_exclusive": "2026-02-01"},
                        "data_version": "dataset-v1"},
            "bad-version": {"status": "answered", "cache_hit": False, "metric": {"id": "metric-a"},
                             "plan": {"start_date_inclusive": "2026-01-01", "end_date_exclusive": "2026-02-01"}},
        }

        runner._restore_semantic_cache(core, cases, cold_results)

        self.assertEqual(len(inserted), 1)
        question, plan, scope = inserted[0]
        self.assertEqual(question, "synthetic question")
        self.assertEqual(plan.metric_id, "metric-a")
        self.assertEqual(plan.start_date, "2026-01-01")
        self.assertEqual(scope["tenant_id"], "tenant-a")
        self.assertEqual(scope["data_version"], "dataset-v1")
        self.assertEqual(scope["data_fingerprint"], "fingerprint-a")
        self.assertEqual(scope["catalog_version"], "catalog-v1")

    def test_targeted_four_case_single_round_reserve_is_bounded(self):
        calls, reserve = runner.reserve_for_scope(4, 1)
        self.assertEqual(calls, 8)
        self.assertAlmostEqual(reserve, 0.018816)

    def test_targeted_reserve_rejects_invalid_scope(self):
        with self.assertRaises(ValueError):
            runner.reserve_for_scope(0, 1)
        with self.assertRaises(ValueError):
            runner.reserve_for_scope(4, runner.MAX_ROUNDS + 1)

    def test_targeted_case_subset_uses_full_frozen_gold_contract(self):
        _, manifest, cases, _, _, labels_path = runner._load_freeze()
        labels = json.loads(labels_path.read_text(encoding="utf-8"))
        selected = {case["case_id"] for case in cases if labels[case["case_id"]] == "numeric"}
        selected = set(sorted(selected)[:2])
        calls = {"count": 0}

        class FakeCore:
            def __init__(self, *_args, **_kwargs):
                pass

            def analyze(self, _question):
                calls["count"] += 1
                return {"status": "clarify"}

        class FakePlanner:
            def begin_case(self):
                pass

        fresh = datetime.now(timezone.utc).isoformat()
        settings = Settings(api_key="unused", base_url="http://127.0.0.1/v1", model="synthetic",
                            timeout_seconds=1, max_completion_tokens=960,
                            database_path=runner.ROOT / ".tmp/s4-v3-30/enterprise-50k-250k.sqlite")
        with tempfile.TemporaryDirectory() as td, patch.object(runner, "InsightPilot", FakeCore):
            out = Path(td) / "aggregate.json"
            report = runner.evaluate(
                runner.ROOT, settings, {"sufficient": True, "available_usd": 1.0}, out,
                {"remaining_usd": 1.0, "checked_at_utc": fresh},
                authorization_id="synthetic-subset-test", checkpoint_path=Path(td) / "checkpoint.json",
                planner_factory=lambda *_args: FakePlanner(), selected_case_ids=selected, rounds=1,
            )
        self.assertEqual(report["status"], "completed")
        self.assertIsNone(report["failure_class"])
        self.assertEqual(report["selected_case_count"], 2)
        self.assertEqual(report["scored_per_round"], [2])
        self.assertEqual(report["actual_requests"], 0)
        self.assertEqual(calls["count"], 2)

    def test_provider_balance_accepts_cny_at_conservative_rate(self):
        result = runner._assess_provider_balance({"is_available": True,
            "balance_infos": [{"currency": "CNY", "total_balance": "48.27"}]}, 0.3528)
        self.assertTrue(result["sufficient"])
        self.assertEqual(result["currency_checked"], "CNY")
        self.assertAlmostEqual(result["available_usd"], 6.436)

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
        plan = json.loads((runner.ROOT / "reports/s4-v3-model-eval-budget-plan-2026-12-02.json").read_text(encoding="utf-8"))
        self.assertEqual(report["manifest_sha256"], plan["manifest_sha256"])
        self.assertEqual(report["request_limits"], {"max_calls_per_case": 2,
                                                      "max_wall_seconds_per_case": 30.0,
                                                      "max_seconds_per_request": 15.0})
        self.assertRegex(report["runner_source_sha256"], r"^[0-9a-f]{64}$")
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

        def nested_keys(value):
            if isinstance(value, dict):
                return set(value).union(*(nested_keys(item) for item in value.values()))
            if isinstance(value, list):
                return set().union(*(nested_keys(item) for item in value)) if value else set()
            return set()
        self.assertFalse(nested_keys(user_payload) & {"gold", "sql", "rows", "answer", "query_results"})

    def test_single_case_has_two_call_and_thirty_second_deadline(self):
        settings = Settings(api_key="test-only", base_url="http://127.0.0.1/v1", model="test-only",
                            timeout_seconds=99, max_completion_tokens=960, database_path=Path("unused"))
        budget = runner.S4EvaluationBudget(cap_usd=runner.peak_reserve_usd(), max_calls=runner.MAX_REQUESTS,
                                           prompt_tokens=runner.INPUT_CAP_TOKENS,
                                           completion_tokens=runner.OUTPUT_CAP_TOKENS)
        planner = runner.S4BudgetedPlanner(settings, budget)
        planner.begin_case()
        seen_timeouts = []

        def fake_complete(instance, *_args):
            seen_timeouts.append(instance.settings.timeout_seconds)
            return {"clarify": True}

        with patch("insightpilot.planner.OpenAICompatiblePlanner._complete", autospec=True,
                   side_effect=fake_complete):
            for _ in range(runner.MAX_CALLS_PER_CASE):
                planner._complete("synthetic", [], [])
            with self.assertRaisesRegex(PlanError, "per-case model request budget"):
                planner._complete("synthetic", [], [])
        self.assertEqual(len(seen_timeouts), runner.MAX_CALLS_PER_CASE)
        self.assertTrue(all(0 < timeout <= runner.MAX_REQUEST_TIMEOUT_SECONDS for timeout in seen_timeouts))
        self.assertEqual(budget.calls, runner.MAX_CALLS_PER_CASE)

    def test_expired_single_case_deadline_stops_before_reservation_or_network(self):
        settings = Settings(api_key="test-only", base_url="http://127.0.0.1/v1", model="test-only",
                            timeout_seconds=5, max_completion_tokens=960, database_path=Path("unused"))
        budget = runner.S4EvaluationBudget(cap_usd=runner.peak_reserve_usd(), max_calls=runner.MAX_REQUESTS,
                                           prompt_tokens=runner.INPUT_CAP_TOKENS,
                                           completion_tokens=runner.OUTPUT_CAP_TOKENS)
        planner = runner.S4BudgetedPlanner(settings, budget)
        planner.case_deadline = 0
        with patch("insightpilot.planner.OpenAICompatiblePlanner._complete", autospec=True) as request:
            with self.assertRaisesRegex(PlanError, "wall timeout"):
                planner._complete("synthetic", [], [])
        request.assert_not_called()
        self.assertEqual(budget.calls, 0)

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
        class FakePlanner:
            def begin_case(self):
                pass

        with tempfile.TemporaryDirectory() as td, patch.object(runner, "InsightPilot", FakeCore):
            out = Path(td) / "aggregate.json"
            checkpoint = Path(td) / "private-checkpoint.json"
            report = runner.evaluate(
                runner.ROOT, settings,
                {"sufficient": True, "available_usd": 1.0}, out,
                {"remaining_usd": 1.0, "checked_at_utc": fresh},
                authorization_id="synthetic-test-approval", checkpoint_path=checkpoint,
                planner_factory=lambda *_args: FakePlanner(),
            )
            saved = json.loads(out.read_text(encoding="utf-8"))
            checkpoint_data = json.loads(checkpoint.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["failure_class"], "RuntimeError")
        self.assertEqual(report["rounds_completed"], 0)
        self.assertEqual(report["actual_requests"], 0)
        self.assertEqual(report["passed_per_round"], [0])
        self.assertEqual(len(checkpoint_data["case_results"]["0"]), 1)
        self.assertNotIn("cases", saved)
        self.assertNotRegex(json.dumps(saved), r'"question"\s*:')
        self.assertNotRegex(json.dumps(saved), r'"gold"\s*:')
        self.assertNotIn("fresh_project_ledger_remaining_usd", saved)
        self.assertNotIn("available_usd", saved["provider_balance"])

    def test_partial_checkpoint_resumes_without_replaying_saved_case(self):
        calls = {"count": 0, "fail_once": True}

        class FakeCore:
            def __init__(self, *_args, **_kwargs):
                pass

            def analyze(self, _question):
                calls["count"] += 1
                if calls["fail_once"] and calls["count"] == 2:
                    raise RuntimeError("synthetic interruption")
                return {"status": "refused", "reason": "synthetic_test"}

        class FakePlanner:
            def begin_case(self):
                pass

        fresh = datetime.now(timezone.utc).isoformat()
        settings = Settings(api_key="unused", base_url="http://127.0.0.1/v1", model="synthetic",
                            timeout_seconds=1, max_completion_tokens=960,
                            database_path=Path(".tmp/s4-v3-30/enterprise-50k-250k.sqlite"))
        with tempfile.TemporaryDirectory() as td, patch.object(runner, "InsightPilot", FakeCore):
            root = Path(td)
            checkpoint = root / "private-checkpoint.json"
            first = runner.evaluate(runner.ROOT, settings, {"sufficient": True, "available_usd": 1.0},
                                    root / "partial.json",
                                    {"remaining_usd": 1.0, "checked_at_utc": fresh},
                                    authorization_id="same-approval", checkpoint_path=checkpoint,
                                    planner_factory=lambda *_args: FakePlanner())
            self.assertEqual(first["status"], "partial")
            calls_before_resume = calls["count"]
            calls["fail_once"] = False
            second = runner.evaluate(runner.ROOT, settings, {"sufficient": True, "available_usd": 1.0},
                                     root / "resumed.json",
                                     {"remaining_usd": 1.0, "checked_at_utc": fresh},
                                     authorization_id="same-approval", checkpoint_path=checkpoint, resume=True,
                                     planner_factory=lambda *_args: FakePlanner())
        self.assertEqual(calls_before_resume, 2)
        self.assertEqual(calls["count"] - calls_before_resume, 149)
        self.assertEqual(second["status"], "completed")
        self.assertEqual(second["scored_per_round"], [30, 30, 30, 30, 30])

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
                                authorization_id="unused", checkpoint_path=Path(td) / "checkpoint.json",
                                planner_factory=lambda *_args: self.fail("planner called"))
        fresh = datetime.now(timezone.utc).isoformat()
        for remaining in (0.35, 15.01, float("nan")):
            with self.subTest(remaining=remaining), self.assertRaisesRegex(ValueError, "evidence"):
                runner._validate_fresh_ledger_evidence({"remaining_usd": remaining,
                                                        "checked_at_utc": fresh})


if __name__ == "__main__":
    unittest.main()
