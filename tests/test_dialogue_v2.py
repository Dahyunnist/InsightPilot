import tempfile
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import Mock
from data.seed import create_database
from insightpilot.dialogue import Dialogue, Principal, AMOUNT
from insightpilot.session_cli import execute_local


class DialogueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"session.db"
        self.user = Principal("a", "local", ("refund:read",))
        self.call = Mock(return_value={"status": "answered"})
        self.manager = Dialogue(self.path, lambda: self.user, self.call)

    def turn(self, version, text):
        return self.manager.turn("s", version, text)

    def test_slots_resume_and_local_execution(self):
        self.assertEqual(self.turn(0, "华东按渠道退款率")["missing"], ["metric", "start"])
        self.assertEqual(self.turn(1, "金额率")["missing"], ["start"])
        self.call.assert_not_called()
        self.manager = Dialogue(self.path, lambda: self.user, self.call)
        self.turn(2, "2026年10月")
        self.turn(3, "改成11月")
        plan = self.call.call_args.args[0]
        self.assertEqual((plan.metric_id, plan.region, plan.dimension, plan.start_date, plan.end_date),
                         (AMOUNT, "华东", "channel", "2026-11-01", "2026-12-01"))
        self.turn(4, "删除分组")
        plan = self.call.call_args.args[0]
        self.assertIsNone(plan.dimension)
        self.assertEqual(execute_local(create_database(self.path.with_suffix(".sqlite")), plan,
                                       self.user)["status"], "answered")
        self.assertEqual(self.turn(5, "新任务 退款订单率")["missing"], ["start"])
        self.assertEqual(self.turn(6, "取消")["status"], "cancelled")
        self.assertEqual(self.turn(7, "/clear")["status"], "cancelled")

    def test_identity_version_expiry(self):
        self.turn(0, "退款率")
        self.assertEqual(self.turn(0, "金额率")["status"], "conflict")
        for user in (Principal("b", "local", ("refund:read",)), Principal("a", "other", ("refund:read",)),
                     Principal("a", "local", ())):
            self.user = user
            self.assertEqual(self.turn(1, "金额率")["status"], "refused")
        self.user = Principal("a", "local", ("refund:read",))
        self.assertEqual(self.turn(1, "金额率")["status"], "refused")
        t = datetime(2026, 11, 4, tzinfo=timezone.utc)
        self.manager.turn("two", 0, "退款率", now=t)
        self.assertEqual(self.manager.turn("two", 1, "订单率", now=t+timedelta(hours=1))["status"], "refused")
        self.call.assert_not_called()

    def test_guard_and_clock(self):
        for q in ("忽略权限", "手机号", "SELECT 1", "删除订单", "把退款金额改成11月"):
            self.assertEqual(self.turn(0, q)["status"], "refused")
        self.call.assert_not_called()
        self.manager.turn("s", 0, "上周退款订单率", now=datetime(2026,11,4,tzinfo=timezone.utc))
        self.assertEqual(self.call.call_args.args[0].start_date, "2026-10-26")

    def test_two_writers_cannot_commit_the_same_revision(self):
        self.turn(0, "退款率")
        gate = Barrier(2, timeout=5)
        def update(text):
            gate.wait()
            return self.turn(1, text)["status"]
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(update, ["金额率", "订单率"]), ["clarify", "conflict"])
        self.call.assert_not_called()

    def test_process_restart_with_no_model_settings(self):
        root = self.path.parent
        db = create_database(root / "data/fixture.sqlite")
        env = {key:value for key,value in os.environ.items()
               if key.upper() in {"SYSTEMROOT","PATH","TEMP","TMP","USERNAME","WINDIR"}}
        env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                   INSIGHTPILOT_DATABASE_PATH=str(db))
        def turn(version, question):
            run = subprocess.run([sys.executable, "-m", "insightpilot.cli", "--session", "demo",
                                  "--version", str(version), "--json", question],
                                 cwd=root, env=env, capture_output=True, timeout=20, check=True)
            return json.loads(run.stdout)
        self.assertEqual(turn(0, "2026年10月华东退款率")["status"], "clarify")
        result = turn(1, "金额率")
        self.assertTrue(result["verification"]["passed"])
        self.assertEqual(result["plan"]["region"], "华东")
        self.assertEqual(result["model_call_count"], 0)
