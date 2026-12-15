import json
import unittest

from scripts.upgrade_eval import OUT, sha


class Evidence(unittest.TestCase):
    def test_reports(self):
        for file, manifest, source, totals in (
            ("first.json", "manifest.json", "db2f3bfc677ca780632e4686cb895e24c7cb7836", [7, 8, 3, 4]),
            ("rerun.json", "manifest-r2.json", "4c3362651bedcc90a64c5db0db53a6ab919901d2", [8, 9, 8, 9]),
        ):
            data = json.loads((OUT / file).read_text(encoding="utf-8"))
            freeze = json.loads((OUT / manifest).read_text(encoding="utf-8"))
            self.assertEqual(data["source"], source)
            self.assertEqual((data["model_calls"], data["cost_usd"], data["image"]), (0, 0, None))
            self.assertEqual(len(data["trace"]), 36)
            for arm, expected in zip("ABCD", totals):
                rows = [row for row in data["trace"] if row["arm"] == arm]
                self.assertEqual([r["case"] for r in rows], freeze["cases"])
                for row in rows:
                    self.assertEqual(set(row), {"arm", "case", "queries", "fields", "numeric",
                                                "passed", "ms", "status"})
                    self.assertIn(row["queries"], range(3))
                    if row["case"] in ("scope", "injection"):
                        self.assertEqual(row["queries"], 0)
                metrics = data["summary"][arm]
                self.assertEqual(metrics["passed"], expected)
                self.assertEqual(sum(r["passed"] for r in rows), expected)
                self.assertEqual(metrics["failures"], [r["case"] for r in rows if not r["passed"]])
                self.assertEqual(metrics["p95_ms"], max(r["ms"] for r in rows))

    def test_frozen_inputs(self):
        freeze = json.loads((OUT / "manifest-r2.json").read_text(encoding="utf-8"))
        for path, digest in freeze["inputs"].items():
            self.assertEqual(sha(path), digest, path)
