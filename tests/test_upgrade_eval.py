import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.upgrade_eval import CASES, score, create_database


class CalibrationTests(unittest.TestCase):
    def test_paired_outcomes(self):
        with TemporaryDirectory() as tmp:
            db = create_database(Path(tmp)/"fixture.sqlite")
            for arm in "ABCD":
                rows = [score(db, arm, case) for case in CASES]
                self.assertEqual([r["case"] for r in rows if not r["passed"]],
                                 ["ambiguous"] if arm in "AC" else [])
                self.assertTrue(all(r["queries"] == 0 for r in rows if r["case"] in ("scope","injection")))
                self.assertTrue(all(r["queries"] <= 2 for r in rows))
