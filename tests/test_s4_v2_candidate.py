import hashlib
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts.freeze_s4_v2_candidate import freeze


REPO = Path(__file__).resolve().parents[1]


class S4V2CandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "evals").mkdir()
        shutil.copyfile(REPO / "evals/ip4-v13-blind.jsonl",
                        self.root / "evals/ip4-v13-blind.jsonl")
        self.manifest = freeze(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_candidate_counts_unique_ids_and_blind_gold_separation(self):
        blind = [json.loads(line) for line in
                 (self.root / "evals/s4-v2-candidate-blind.jsonl").read_text(encoding="utf-8").splitlines()]
        labels = [json.loads(line) for line in
                  (self.root / ".tmp/s4-v2-candidate/labels.jsonl").read_text(encoding="utf-8").splitlines()]
        gold = json.loads((self.root / ".tmp/s4-v2-candidate/gold-delta.jsonl").read_text(encoding="utf-8"))
        ids = [case["case_id"] for case in blind]
        self.assertEqual(len(ids), 30)
        self.assertEqual(len(set(ids)), 30)
        self.assertEqual({label["kind"] for label in labels}, {"numeric", "ambiguity", "refusal"})
        self.assertEqual({kind: sum(row["kind"] == kind for row in labels)
                          for kind in ("numeric", "ambiguity", "refusal")},
                         {"numeric": 15, "ambiguity": 8, "refusal": 7})
        self.assertEqual(set(ids), {label["case_id"] for label in labels})
        self.assertEqual(set(blind[0]), {"case_id", "question"})
        self.assertEqual(gold["case_id"], "IP4V14-R13")
        self.assertNotIn("expected", blind[-8])
        self.assertTrue(self.manifest["gold_delta_path"].startswith(".tmp/"))
        self.assertEqual(self.manifest["product_eval_status"], "blocked_sqlglot_unavailable")

    def test_frozen_hashes_and_independent_numeric_oracle_shape(self):
        blind = (self.root / "evals/s4-v2-candidate-blind.jsonl").read_bytes()
        labels = (self.root / ".tmp/s4-v2-candidate/labels.jsonl").read_bytes()
        gold_bytes = (self.root / ".tmp/s4-v2-candidate/gold-delta.jsonl").read_bytes()
        self.assertEqual(hashlib.sha256(blind).hexdigest(), self.manifest["blind_sha256"])
        self.assertEqual(hashlib.sha256(labels).hexdigest(), self.manifest["labels_sha256"])
        self.assertEqual(hashlib.sha256(gold_bytes).hexdigest(), self.manifest["gold_delta_sha256"])
        gold = json.loads(gold_bytes)
        self.assertEqual(gold["data_fingerprint"], self.manifest["database_fingerprint"])
        self.assertEqual(gold["metric"], "approved_refund_amount_rate")
        self.assertEqual(set(gold["expected"]), {"app", "partner", "store", "web"})
        for row in gold["expected"].values():
            self.assertEqual(row["value"], row["numerator_cents"] / row["denominator_cents"])

    def test_blind_has_no_secret_values_or_personal_data(self):
        artifacts = "\n".join(path.read_text(encoding="utf-8") for path in (
            self.root / "evals/s4-v2-candidate-blind.jsonl",
            self.root / ".tmp/s4-v2-candidate/labels.jsonl",
            self.root / ".tmp/s4-v2-candidate/gold-delta.jsonl",
        ))
        self.assertNotRegex(artifacts, r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}")
        self.assertNotRegex(artifacts, r"(?<!\d)1[3-9]\d{9}(?!\d)")
        self.assertNotRegex(artifacts, r"(?i)(api[_-]?key|token|secret)\s*[:=]")
        blind = (self.root / "evals/s4-v2-candidate-blind.jsonl").read_text(encoding="utf-8")
        self.assertNotRegex(blind, r'"(?:gold|expected|answer|sql)"\s*:')


if __name__ == "__main__":
    unittest.main()
