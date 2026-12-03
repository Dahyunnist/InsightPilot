import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from threading import Event, Thread

from data.enterprise_seed import create_enterprise_database, quality_report
from data.seed import create_database
from insightpilot.agent import InsightPilot
from insightpilot.api import AnalysisRequest, create_app
from insightpilot.planner import QueryPlan
from insightpilot.runner import execute_readonly
from insightpilot.sql import compile_query
from insightpilot.sql_policy import SQLPolicyError, validate_sql
from insightpilot.run_store import RunStore


class FixedPlanner:
    def __init__(self, plan):
        self.plan_value = plan

    def plan(self, _question):
        return self.plan_value


class S7EnterpriseDatasetTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.db_path = create_enterprise_database(self.root / "enterprise.sqlite", order_count=5000)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_fixture_scale_quality_checks_and_deterministic_counts(self):
        report = quality_report(self.db_path)
        self.assertEqual(report["data_version"], "insightpilot-enterprise-v1")
        self.assertEqual(len(report["data_fingerprint"]), 64)
        self.assertEqual(report["snapshot_at"], "2027-03-01T00:00:00Z")
        self.assertEqual(report["row_counts"]["orders"], 5000)
        self.assertEqual(report["quality"]["orphan_refunds"], 0)
        self.assertEqual(report["quality"]["attribution_weight_sum_mismatches"], 0)
        self.assertEqual(report["quality"]["approved_over_refund_orders"], 0)
        self.assertGreater(report["quality"]["late_recorded_refunds_over_1d"], 0)
        self.assertGreater(report["quality"]["orders_without_campaign_attribution"], 0)
        connection = sqlite3.connect(self.db_path)
        try:
            latest = connection.execute("SELECT MAX(recorded_at) FROM refunds").fetchone()[0]
        finally:
            connection.close()
        self.assertLessEqual(latest, report["snapshot_at"])
        second = create_enterprise_database(self.root / "enterprise-2.sqlite", order_count=5000)
        self.assertEqual(quality_report(second)["row_counts"], report["row_counts"])
        self.assertEqual(quality_report(second)["data_fingerprint"], report["data_fingerprint"])
        self.assertEqual(quality_report(second)["data_fingerprint"], report["data_fingerprint"])
        third = create_enterprise_database(self.root / "enterprise-seed-2.sqlite",
                                           order_count=5000, seed=20261021)
        self.assertNotEqual(quality_report(third)["data_fingerprint"], report["data_fingerprint"])
        fourth = create_enterprise_database(self.root / "enterprise-seed-2-repeat.sqlite",
                                            order_count=5000, seed=20261021)
        self.assertEqual(quality_report(fourth)["data_fingerprint"], quality_report(third)["data_fingerprint"])

    def test_campaign_multi_touch_query_is_independently_verified(self):
        plan = QueryPlan("approved_refund_campaign_attribution", "2026-01-01", "2027-01-01", None, "campaign")
        result = InsightPilot(FixedPlanner(plan), self.db_path).analyze("campaign attribution")
        self.assertEqual(result["status"], "answered", result)
        self.assertTrue(result["verification"]["passed"], result["verification"])
        self.assertIn("未归因", [row["group_value"] for row in result["rows"]])
        self.assertAlmostEqual(sum(row["value"] for row in result["rows"]), 1.0, places=9)

    def test_campaign_metric_refuses_s0_data_before_query(self):
        old_db = create_database(self.root / "s0.sqlite")
        plan = QueryPlan("approved_refund_campaign_attribution", "2026-01-01", "2027-01-01", None, "campaign")
        result = InsightPilot(FixedPlanner(plan), old_db).analyze("campaign attribution")
        self.assertEqual(result["status"], "clarify")
        self.assertEqual(result["stage"], "dataset")

    def test_campaign_zero_denominator_and_empty_cohort_are_valid_null_cases(self):
        connection = sqlite3.connect(self.db_path)
        try:
            ordered_at = connection.execute("""SELECT substr(o.ordered_at,1,10) FROM orders o
                LEFT JOIN refunds r ON r.order_id=o.order_id AND r.status='approved'
                WHERE o.status='paid' GROUP BY substr(o.ordered_at,1,10)
                HAVING COALESCE(SUM(r.amount_cents),0)=0 LIMIT 1""").fetchone()[0]
        finally:
            connection.close()
        start = ordered_at
        end = (date.fromisoformat(start) + timedelta(days=1)).isoformat()
        plan = QueryPlan("approved_refund_campaign_attribution", start, end, None, "campaign")
        result = InsightPilot(FixedPlanner(plan), self.db_path).analyze("question")
        self.assertEqual(result["status"], "answered", result)
        self.assertTrue(result["verification"]["passed"], result["verification"])
        self.assertTrue(all(row["value"] is None for row in result["rows"]))

        empty_plan = QueryPlan("approved_refund_campaign_attribution", "2027-01-01", "2027-01-02", None, "campaign")
        empty = InsightPilot(FixedPlanner(empty_plan), self.db_path).analyze("question")
        self.assertEqual(empty["status"], "answered", empty)
        self.assertEqual(empty["rows"], [])
        self.assertTrue(empty["verification"]["passed"])

    def test_month_and_region_groupings_are_independently_verified(self):
        for dimension in ("month_utc", "region"):
            plan = QueryPlan("approved_refund_amount_rate", "2026-10-05", "2026-11-03", None, dimension)
            result = InsightPilot(FixedPlanner(plan), create_database(self.root / f"small-{dimension}.sqlite")).analyze("question")
            self.assertEqual(result["status"], "answered", result)
            self.assertTrue(result["verification"]["passed"], result["verification"])
            if dimension == "month_utc":
                self.assertEqual(result["visualization"]["type"], "line")
            else:
                self.assertEqual(result["visualization"]["type"], "bar")

    def test_synthetic_customer_pii_decoys_remain_outside_sql_policy(self):
        with self.assertRaises(SQLPolicyError):
            validate_sql("SELECT email FROM customers LIMIT 1")
        with self.assertRaises(SQLPolicyError):
            validate_sql("SELECT phone FROM orders LIMIT 1")

    def test_concurrency_limit_cancel_and_retry_route_lifecycle(self):
        class BlockingPlanner:
            def __init__(self):
                self.entered, self.release = Event(), Event()
                self.calls = 0

            def plan(self, _question):
                self.calls += 1
                if self.calls == 1:
                    self.entered.set()
                    if not self.release.wait(10):
                        raise TimeoutError("test planner gate was not released")
                return QueryPlan("approved_refund_amount_rate", "2026-10-05", "2026-10-12", "华东", None)

        planner = BlockingPlanner()
        core = InsightPilot(planner, create_database(self.root / "cancel.sqlite"))
        store = RunStore(self.root / "cancel-runs.sqlite")
        response_holder = []
        app = create_app(core, run_store=store, api_token="token",
                         api_scopes={"refund:read", "refund:cancel"}, max_concurrent=1,
                         request_timeout_seconds=15)
        # Exercise the synchronous API routes without the host's restricted ASGI socketpair transport.
        endpoints = {route.path: route.endpoint for route in app.routes if hasattr(route, "endpoint")}
        analysis = endpoints["/analysis"]
        cancel = endpoints["/runs/{run_id}/cancel"]
        get_run = endpoints["/runs/{run_id}"]
        authorization = "Bearer token"
        worker = Thread(target=lambda: response_holder.append(
            analysis(AnalysisRequest(question="slow"), authorization=authorization, idempotency_key=None)))
        worker.start()
        try:
            self.assertTrue(planner.entered.wait(2), "planner did not reach synchronization gate")
            db = sqlite3.connect(store.path)
            try:
                row = db.execute("SELECT run_id FROM runs WHERE status='running'").fetchone()
            finally:
                db.close()
            self.assertIsNotNone(row)
            run_id = row[0]
            overloaded = analysis(AnalysisRequest(question="overflow"), authorization=authorization,
                                  idempotency_key=None)
            self.assertEqual(overloaded.status_code, 429)
            self.assertEqual(json.loads(overloaded.body)["reason"], "concurrency_limit")
            cancelled = cancel(run_id, authorization=authorization)
            self.assertEqual(cancelled.status_code, 202)
        finally:
            planner.release.set()
            worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(response_holder[0].status_code, 409)
        self.assertEqual(json.loads(response_holder[0].body)["status"], "cancelled")
        self.assertEqual(store.get(run_id)["status"], "cancelled")
        self.assertEqual(get_run(run_id, authorization=authorization)["status"], "cancelled")

        retry = analysis(AnalysisRequest(question="retry"), authorization=authorization, idempotency_key=None)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(json.loads(retry.body)["status"], "answered")
        self.assertEqual(planner.calls, 2)
        app.state.analysis_executor.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
