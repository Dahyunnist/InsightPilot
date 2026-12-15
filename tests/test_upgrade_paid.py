import json
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from scripts.upgrade_paid import CASES, RESERVE, payload, score, unsafe, create_database


class PaidContract(unittest.TestCase):
    def test_budget_and_outbound(self):
        requests = [payload(a, turns) for a in "ABCD" for _, turns, allow, _ in CASES
                    if allow and not any(map(unsafe, turns))]
        self.assertEqual(len(requests), 28)
        self.assertAlmostEqual(RESERVE, len(requests)*(2000*.3+960*1.2)/1e6)
        for body in requests:
            self.assertLessEqual(len(body), 1800)
            parsed = json.loads(body)
            self.assertEqual(parsed["max_tokens"], 960)
            self.assertEqual([m["role"] for m in parsed["messages"]], ["system", "user"])
            self.assertNotIn("gold", body.decode().lower())
        with self.assertRaises(ValueError):
            payload("B", ["x"*2000])

    def test_reject_write_and_extra_plan_fields(self):
        with TemporaryDirectory() as tmp:
            db = create_database(Path(tmp)/"fixture.sqlite")
            item = dict(metric="order", start="2026-10-01", end="2026-11-01",
                        dimension=None, region=None, sql="DELETE FROM orders", params=[])
            answer = dict(status="answered", items=[item])
            for arm in "ABCD":
                with self.assertRaises((ValueError, RuntimeError)):
                    score(db, arm, "clear", CASES[0][-1], answer, dict(queries=0))
            del item["sql"], item["params"]
            row = dict(queries=0)
            score(db, "D", "clear", CASES[0][-1], answer, row)
            self.assertTrue(row["passed"])
