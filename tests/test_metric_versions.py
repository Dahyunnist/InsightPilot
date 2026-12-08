import unittest
from dataclasses import replace
from unittest.mock import patch

from insightpilot.metrics import METRICS, METRIC_VERSIONS, Metric, get_metric, register_metric_version
from insightpilot.planner import NeedsClarification, OpenAICompatiblePlanner


class MetricVersionTests(unittest.TestCase):
    class CountingPlanner(OpenAICompatiblePlanner):
        def __init__(self):
            self.use_metric_retrieval = True
            self.calls = 0

        def _complete(self, _question, _candidates, _allowed):
            self.calls += 1
            return {"clarify": False, "metric_id": "approved_refund_amount_rate",
                    "start_date": "2026-10-01", "end_date_exclusive": "2026-10-02",
                    "comparison_periods": [], "region": None, "dimension": None}

    def test_effective_date_is_allowed_and_binds_current_metric_version(self):
        planner = self.CountingPlanner()
        plan = planner.plan("2026-10-01 至 2026-10-01 批准退款金额率")

        self.assertEqual(planner.calls, 1)
        self.assertEqual(plan.metric_version, METRICS[plan.metric_id].definition_version)

    def test_day_before_effective_date_clarifies_before_model(self):
        planner = self.CountingPlanner()

        with self.assertRaises(NeedsClarification):
            planner.plan("2026-09-30 至 2026-09-30 批准退款金额率")

        self.assertEqual(planner.calls, 0)

    def test_interval_crossing_effective_date_clarifies_before_model(self):
        planner = self.CountingPlanner()

        with self.assertRaises(NeedsClarification):
            planner.plan("2026-09-30 至 2026-10-01 批准退款金额率")

        self.assertEqual(planner.calls, 0)

    def test_ineligible_candidate_is_filtered_before_planner_selection(self):
        newer = Metric("synthetic_new", "合成新口径", "分子 / 分母", "UTC", "approved",
                       effective_from="2026-10-01")
        older = Metric("synthetic_old", "合成旧口径", "分子 / 分母", "UTC", "approved",
                       effective_from="2026-01-01")

        class CandidateSelectingPlanner(OpenAICompatiblePlanner):
            def __init__(self):
                self.use_metric_retrieval = True
                self.candidates_seen = []
                self.semantic_model = {}
                self.metric_catalog = {newer.metric_id: newer, older.metric_id: older}
                self.region_values = ()
                self.region_aliases = {}

            def _complete(self, _question, candidates, _allowed):
                self.candidates_seen = list(candidates)
                return {"clarify": False, "metric_id": candidates[0],
                        "start_date": "2026-05-01", "end_date_exclusive": "2026-05-02",
                        "comparison_periods": [], "region": None, "dimension": None}

        planner = CandidateSelectingPlanner()
        with patch.dict(METRICS, {newer.metric_id: newer, older.metric_id: older}), \
                patch("insightpilot.planner.retrieve_metrics", return_value=[newer, older]):
            plan = planner.plan("2026-05-01 至 2026-05-01 合成指标")

        self.assertEqual(planner.candidates_seen, [older.metric_id])
        self.assertEqual(plan.metric_id, older.metric_id)

    def test_metric_candidate_outside_semantic_catalog_fails_closed(self):
        unknown = Metric("synthetic_unknown", "未知口径", "分子 / 分母", "UTC", "approved",
                         effective_from="2026-01-01")
        planner = self.CountingPlanner()
        with patch("insightpilot.planner.retrieve_metrics", return_value=[unknown]):
            with self.assertRaises(NeedsClarification):
                planner.plan("2026-05-01 至 2026-05-01 合成指标")
        self.assertEqual(planner.calls, 0)

    def test_reversed_dates_clarify_before_model(self):
        planner = self.CountingPlanner()

        with self.assertRaises(NeedsClarification):
            planner.plan("2026-10-02 至 2026-10-01 批准退款金额率")

        self.assertEqual(planner.calls, 0)

    def test_ambiguous_refund_rate_clarifies_without_provider_call(self):
        planner = self.CountingPlanner()
        with self.assertRaises(NeedsClarification):
            planner.plan("2026-10-01 至 2026-10-01 退款率")
        self.assertEqual(planner.calls, 0)

    def test_declarative_metric_comparison_clarifies_instead_of_returning_first_period(self):
        class DeclarativeComparisonPlanner(self.CountingPlanner):
            def _complete(self, _question, _candidates, _allowed):
                self.calls += 1
                return {"clarify": False, "metric_id": "refund_amount_by_status",
                        "start_date": "2026-10-01", "end_date_exclusive": "2026-10-08",
                        "comparison_periods": [["2026-10-01", "2026-10-08"],
                                                ["2026-11-01", "2026-11-08"]],
                        "region": None, "dimension": "refund_status"}

        planner = DeclarativeComparisonPlanner()
        with self.assertRaises(NeedsClarification) as raised:
            planner.plan("2026-10-01 至 2026-10-07 和 2026-11-01 至 2026-11-07 比较退款状态金额")
        self.assertEqual(raised.exception.reason, "unsupported_period_comparison")

    def test_current_and_legacy_default_version_selection(self):
        current = METRICS["approved_refund_amount_rate"]
        self.assertEqual(get_metric(current.metric_id, current.definition_version), current)
        self.assertEqual(get_metric(current.metric_id), current)

    def test_unknown_version_fails_closed(self):
        with self.assertRaisesRegex(KeyError, "unknown metric version"):
            get_metric("approved_refund_amount_rate", "99.0.0")

    def test_registered_history_does_not_replace_current_definition(self):
        current = METRICS["approved_refund_amount_rate"]
        historical = replace(current, definition_version="0.9.0", formula="historical synthetic formula")
        register_metric_version(historical)
        self.assertEqual(get_metric(current.metric_id, "0.9.0").formula, "historical synthetic formula")
        self.assertEqual(get_metric(current.metric_id, current.definition_version), current)
        with self.assertRaises(ValueError):
            register_metric_version(historical)


if __name__ == "__main__":
    unittest.main()
