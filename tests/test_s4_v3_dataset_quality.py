import hashlib
import json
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


if __name__ == "__main__":
    unittest.main()
