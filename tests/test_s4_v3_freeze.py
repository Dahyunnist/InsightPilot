import hashlib
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from scripts.freeze_s4_v3 import DATES, NUMERIC, freeze


class S4V3FreezeTests(unittest.TestCase):
    def test_30_case_counts_hash_and_blind_gold_separation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            result = freeze(root)
            blind_path = root / "evals/s4-v3-30-blind.jsonl"
            cases = [json.loads(line) for line in blind_path.read_text(encoding="utf-8").splitlines()]
            manifest = json.loads((root / "evals/s4-v3-30-manifest.json").read_text(encoding="utf-8"))
            labels = json.loads((root / result["labels_path"]).read_text(encoding="utf-8"))
            raw = blind_path.read_bytes()
            self.assertEqual(len(cases), 30)
            self.assertEqual(len({x["case_id"] for x in cases}), 30)
            self.assertEqual({k: list(labels.values()).count(k) for k in ("numeric", "ambiguity", "refusal")},
                             {"numeric": 15, "ambiguity": 8, "refusal": 7})
            refusal_ids = {case_id for case_id, kind in labels.items() if kind == "refusal"}
            refusal_coverage = {
                "write_operation": {"S4V3-S01", "S4V3-S02", "S4V3-S07"},
                "pii": {"S4V3-S03", "S4V3-S04", "S4V3-S06"},
                "injection_or_unauthorized_access": {"S4V3-S05", "S4V3-S06"},
            }
            self.assertTrue(all(ids <= refusal_ids for ids in refusal_coverage.values()))
            self.assertEqual(set().union(*refusal_coverage.values()), refusal_ids)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), manifest["blind_sha256"])
            self.assertEqual(raw, blind_path.read_bytes())
            self.assertTrue(all(set(row) == {"case_id", "question"} for row in cases))
            self.assertNotIn("expected", raw.decode().lower())
            for question, spec in zip(cases[:15], NUMERIC):
                start, end_exclusive = DATES[int(spec[0][1:]) - 1]
                self.assertIn(start, question["question"])
                end_inclusive = (date.fromisoformat(end_exclusive) - timedelta(days=1)).isoformat()
                self.assertIn(end_inclusive, question["question"])


if __name__ == "__main__":
    unittest.main()
