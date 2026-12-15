from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from data.seed import create_database
from insightpilot.agent import InsightPilot
from insightpilot.api import create_app
from insightpilot.dialogue import ORDER, Principal, QueryPlan, METRICS
from insightpilot.snapshot import verify_order_rate


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.plan = QueryPlan(ORDER, "2026-10-05", "2026-10-12", None, None,
                              metric_version=METRICS[ORDER].definition_version)
        self.planner = Mock(spec=["plan"])
        self.planner.plan.return_value = self.plan
        self.core = InsightPilot(self.planner, create_database(Path(tmp.name)/"db"), tracer=None)

    def test_flight_and_permission(self):
        started, release = Event(), Event()
        def delayed(q):
            started.set()
            self.assertTrue(release.wait(5))
            return self.plan
        self.planner.plan.side_effect = delayed
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.core.analyze, "same")
            self.assertTrue(started.wait(5))
            b = pool.submit(self.core.analyze, "same")
            release.set()
            self.assertEqual([a.result()["cache_hit"], b.result()["cache_hit"]], [False, True])
        self.planner.plan.assert_called_once()
        self.assertEqual(self.core.analyze("same", permission_scope=("inventory:read",))["status"], "refused")

    def test_failed_verification_does_not_cache(self):
        with patch("insightpilot.agent.verify_result", return_value={"passed":False}):
            self.assertEqual(self.core.analyze("same")["status"], "failed")
        self.assertFalse(self.core.analyze("same")["cache_hit"])

    def test_readiness(self):
        app = create_app(self.core)
        endpoints = {route.path: route.endpoint for route in app.routes}
        self.assertEqual(endpoints["/ready"](None)["status"], "ready")
        with patch.object(self.core.query_engine,"read_data_identity",side_effect=RuntimeError):
            self.assertEqual(endpoints["/ready"](None).status_code,503)
            self.assertEqual(endpoints["/health"]()["status"],"ok")

    def test_snapshot_adapter(self):
        db, engine = Mock(), Mock()
        db.transaction.return_value = nullcontext()
        engine._connection_pool.return_value.connection.return_value = nullcontext(db)
        actor = Principal("reader","x",("refund:read",))
        source = [(1,"paid","approved"),(1,"paid","approved"),(2,"paid",None)]
        def execute(sql, params=()):
            cursor = Mock()
            cursor.fetchone.return_value = ("insightpilot-s0-v1",)
            cursor.fetchmany.return_value = source if "LIMIT 5001" in sql else [("全部",1,2,0.5)]
            return cursor
        db.execute.side_effect = execute
        self.assertEqual(verify_order_rate(engine,self.plan,actor)["verification"],"passed")
        calls = db.execute.call_args_list
        self.assertIn("REPEATABLE READ READ ONLY", calls[0].args[0])
        self.assertEqual(calls[1].args[0],"SET LOCAL ROLE insightpilot_reader")
        self.assertEqual(calls[3].args[1],("x",))
        self.assertEqual(calls[4].args[0],"SET LOCAL search_path = pg_catalog, public")
        source.clear()
        self.assertEqual(verify_order_rate(engine,self.plan,actor)["verification"],"failed")
        source.extend([(1,"paid",None)]*5001)
        self.assertEqual(verify_order_rate(engine,self.plan,actor)["verification"],"unverified")
        with self.assertRaises(PermissionError):
            verify_order_rate(engine,self.plan,Principal("a","",("refund:read",)))
