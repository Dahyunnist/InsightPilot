from __future__ import annotations

import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from data.ip3_reliability_fixture import DATA_FINGERPRINT, DATA_VERSION, create_fixture
from scripts.verify_ip3_postgres_service_outage import (
    _decode_api_response,
    _read_fixture_identity,
    _wait_api,
)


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

    def test_api_startup_probe_retries_transient_non_json_response(self):
        with patch("scripts.verify_ip3_postgres_service_outage._api", side_effect=[
            json.JSONDecodeError("invalid startup response", "", 0),
            (200, {"status": "ok"}, {}),
        ]) as api, patch("scripts.verify_ip3_postgres_service_outage.time.sleep"):
            _wait_api(timeout=1)
        self.assertEqual(api.call_count, 2)

    def test_api_startup_probe_timeout_reports_error_class_without_response_body(self):
        with patch(
            "scripts.verify_ip3_postgres_service_outage._api",
            side_effect=json.JSONDecodeError("private response body", "", 0),
        ), patch("scripts.verify_ip3_postgres_service_outage.time.sleep"), patch(
            "scripts.verify_ip3_postgres_service_outage.time.monotonic", side_effect=[0, 0, 1]
        ):
            with self.assertRaisesRegex(TimeoutError, "JSONDecodeError") as raised:
                _wait_api(timeout=0.5)
        self.assertNotIn("private response body", str(raised.exception))

    def test_invalid_api_response_is_redacted_and_keeps_only_protocol_metadata(self):
        body, headers = _decode_api_response(b"private response body", {"Content-Type": "text/plain"})
        self.assertEqual(body, {})
        self.assertEqual(headers["api-protocol-error"], "invalid_json")
        self.assertEqual(headers["api-response-bytes"], str(len(b"private response body")))
        self.assertNotIn("private response body", str(headers))

    def test_json_array_is_rejected_as_non_object_response(self):
        body, headers = _decode_api_response(b"[]", {"Content-Type": "application/json"})
        self.assertEqual(body, {})
        self.assertEqual(headers["api-protocol-error"], "json_not_object")


if __name__ == "__main__":
    unittest.main()
