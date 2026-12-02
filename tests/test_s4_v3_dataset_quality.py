import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from data.enterprise_seed import ORDER_COUNT, SEED, create_enterprise_database, quality_report


ROOT = Path(__file__).resolve().parents[1]


class S4V3SyntheticDatasetQualityTests(unittest.TestCase):
    def test_fixed_50k_seed_reproduces_fingerprint_hash_and_quality(self):
        frozen = json.loads((ROOT / "evals/s4-v3-30-manifest.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory(prefix="s4-v3-seed-check-") as directory:
            database = create_enterprise_database(Path(directory) / "enterprise.sqlite",
                                                  order_count=ORDER_COUNT, seed=SEED)
            report = quality_report(database)
            self.assertEqual(report["row_counts"]["orders"], 50_000)
            self.assertEqual(report["data_fingerprint"], frozen["database_fingerprint"])
            self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), frozen["database_sha256"])
            self.assertGreater(report["row_counts"]["refunds"], 0)
            self.assertEqual(report["quality"]["orphan_refunds"], 0)
            self.assertEqual(report["quality"]["approved_over_refund_orders"], 0)
            self.assertEqual(report["quality"]["attribution_weight_sum_mismatches"], 0)
            self.assertEqual(report["quality"]["weights_outside_0_1"], 0)
            self.assertGreater(report["quality"]["late_recorded_refunds_over_1d"], 0)
            self.assertGreater(report["quality"]["orders_without_campaign_attribution"], 0)
            self.assertGreater(report["quality"]["campaign_attribution_coverage"], 0)
            self.assertLess(report["quality"]["campaign_attribution_coverage"], 1)

    def test_quality_checks_detect_orphan_over_refund_and_bad_attribution(self):
        with tempfile.TemporaryDirectory(prefix="s4-v3-quality-negative-") as directory:
            database = create_enterprise_database(Path(directory) / "enterprise.sqlite", order_count=1_000)
            connection = sqlite3.connect(database)
            try:
                order_id, paid_cents = connection.execute(
                    "SELECT order_id, paid_amount_cents FROM orders WHERE status='paid' AND paid_amount_cents>0 LIMIT 1"
                ).fetchone()
                campaign_id, = connection.execute(
                    "SELECT campaign_id FROM campaign_attributions WHERE order_id=? LIMIT 1", (order_id,)
                ).fetchone()
                connection.execute(
                    "UPDATE campaign_attributions SET weight=weight / 2 WHERE order_id=? AND campaign_id=?",
                    (order_id, campaign_id),
                )
                connection.executemany("INSERT INTO refunds VALUES (?,?,?,?,?,?)", [
                    ("quality-orphan", "missing-order", "2026-11-01T00:00:00Z",
                     "2026-11-01T00:00:00Z", 1, "rejected"),
                    ("quality-over-refund", order_id, "2026-11-01T00:00:00Z",
                     "2026-11-01T00:00:00Z", paid_cents + 1, "approved"),
                ])
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(
                        "INSERT INTO campaign_attributions VALUES (?,?,?)",
                        ("quality-invalid-weight", "cmp01", 0),
                    )
                connection.commit()
            finally:
                connection.close()

            report = quality_report(database)
            self.assertEqual(report["quality"]["orphan_refunds"], 1)
            self.assertEqual(report["quality"]["approved_over_refund_orders"], 1)
            self.assertEqual(report["quality"]["attribution_weight_sum_mismatches"], 1)
            self.assertEqual(report["quality"]["weights_outside_0_1"], 0)


if __name__ == "__main__":
    unittest.main()
