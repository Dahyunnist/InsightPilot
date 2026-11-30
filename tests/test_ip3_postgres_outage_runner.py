from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from data.ip3_reliability_fixture import DATA_FINGERPRINT, DATA_VERSION, create_fixture
from scripts.verify_ip3_postgres_service_outage import _read_fixture_identity


class IP3PostgresOutageRunnerTests(unittest.TestCase):
    def test_fixture_identity_reader_uses_only_the_synthetic_sqlite_metadata(self):
        with tempfile.TemporaryDirectory(prefix="ip3-outage-fixture-") as directory:
            fixture = create_fixture(Path(directory) / "fixture.sqlite")
            self.assertEqual(_read_fixture_identity(fixture), (DATA_VERSION, DATA_FINGERPRINT))

    def test_database_preparation_runs_in_existing_compose_image(self):
        root = Path(__file__).resolve().parents[1]
        runner = (root / "scripts/verify_ip3_postgres_service_outage.py").read_text(encoding="utf-8")
        compose = (root / "docker-compose.ip3-db-outage.yml").read_text(encoding="utf-8")
        self.assertIn("_prepare_postgres_in_image()", runner)
        self.assertIn('"-e", "INSIGHTPILOT_IP4_ADMIN_DSN"', runner)
        self.assertIn('"--env-file"', runner)
        self.assertIn("prepare_ip4_postgres.py:/workspace/scripts/prepare_ip4_postgres.py:ro", compose)
        self.assertIn("postgresql-ip3-reliability-bootstrap.sql:ro", compose)
        self.assertNotIn("from insightpilot.runner import read_data_identity", runner)
        self.assertNotIn("from scripts.prepare_ip4_postgres import prepare", runner)


if __name__ == "__main__":
    unittest.main()
