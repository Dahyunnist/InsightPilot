import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from data.seed import create_database
from insightpilot.analysis_plan import AnalysisPlan, ORDER
from insightpilot.dialogue import Principal


class PlanTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = create_database(Path(tmp.name)/"db")
        self.actor = Principal("demo", "local", ("refund:read",))
        self.plan = AnalysisPlan.compare([("2026-10-05","2026-10-12"),("2026-10-12","2026-10-19")],
                                         regions=("华东","华南"), dimension="channel")

    def test_snapshot(self):
        result = self.plan.execute(self.db, self.actor)
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["queries_run"], 8)
        self.assertTrue(all(x["verified"] for x in result["items"]))

    def test_budget_and_permission(self):
        limited = replace(self.plan, budget=1, dependencies=((),(),(1,),(),(),(),(),()))
        result = limited.execute(self.db, self.actor)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["items"][2]["reason"], "dependency_failed")
        self.assertNotIn("answer", result["items"][1])
        with self.assertRaises(PermissionError):
            self.plan.execute(self.db, replace(self.actor, region="华东"))
        with self.assertRaises(ValueError):
            AnalysisPlan.compare([("2026-10-05","2026-10-12")], metrics=(ORDER,"bad"))
