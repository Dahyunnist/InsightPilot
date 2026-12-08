from __future__ import annotations

import tempfile
import subprocess
import sys
import json
import hashlib
import unittest
from pathlib import Path

from insightpilot.planner import QueryPlan
from insightpilot.query_engine import SQLiteQueryEngine
from insightpilot.sql import compile_query
from scripts.verify_ip1_sqlite_postgres_parity import (
    create_sqlite_fixture, strict_rows_equal, tenant_rls_passes,
)


class IP1SqlitePostgresParityTests(unittest.TestCase):
    def test_public_host_report_is_passed_and_redacted(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-sqlite-postgres-parity-public-2026-11-30.json")
                            .read_text(encoding="utf-8"))
        serialized = json.dumps(report)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["source_git_sha"], "3ab872f301c630964682f6a6f2b8c368ffe1f874")
        self.assertEqual(report["model_calls"], 0)
        self.assertTrue(all(row["strict_equal"] for row in report["parity"]["tenants"]))
        self.assertEqual(report["tenant_rls"]["tenant_a_foreign_snapshots"], 0)
        self.assertEqual(report["tenant_rls"]["tenant_b_foreign_cogs"], 0)
        self.assertFalse(report["roles"]["app_superuser"])
        self.assertFalse(report["roles"]["app_bypass_rls"])
        self.assertEqual(report["cleanup"]["containers_remaining"], 0)
        self.assertEqual(report["cleanup"]["networks_remaining"], 0)
        self.assertFalse(report["cleanup"]["volumes_removed"])
        self.assertNotIn("E:\\\\job", serialized)
        self.assertNotIn("127.0.0.1", serialized)
        self.assertNotIn("password", serialized.lower())

    def test_declarative_postgres_join_host_report_matches_both_tenant_oracles(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-07.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["declarative_join_parity"]["metric_id"], "refund_amount_by_status")
        self.assertTrue(report["declarative_join_parity"]["sql_contains_approved_join"])
        self.assertTrue(all(item["strict_equal_to_independent_oracle"] for item in
                            report["declarative_join_parity"]["tenants"].values()))
        self.assertEqual(report["tenant_rls"]["status"], "passed")
        self.assertRegex(report["semantic_model_sha256"], r"^[0-9a-f]{64}$")
        self.assertRegex(report["verifier_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(report["semantic_model_sha256"], hashlib.sha256(
            (root / "config/semantic_model.yaml").read_bytes()).hexdigest())
        self.assertEqual(report["verifier_sha256"], hashlib.sha256(
            (root / "scripts/verify_ip1_sqlite_postgres_parity.py").read_bytes()).hexdigest())

    def test_verifier_imports_project_from_an_external_working_directory(self):
        root = Path(__file__).resolve().parents[1]
        script = root / "scripts/verify_ip1_sqlite_postgres_parity.py"
        with tempfile.TemporaryDirectory(prefix="ip1-parity-cwd-") as temp_dir:
            result = subprocess.run([sys.executable, str(script)], cwd=temp_dir,
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertNotIn("ModuleNotFoundError", result.stderr)

    def test_small_synthetic_metric_query_runs_on_sqlite(self):
        with tempfile.TemporaryDirectory(prefix="ip1-parity-") as temp_dir:
            database = Path(temp_dir) / "tenant-a.sqlite"
            create_sqlite_fixture(database, "tenant-a")
            plan = QueryPlan("inventory_turnover", "2026-11-01", "2026-11-03", None,
                             "inventory_category")
            rows, data_version = SQLiteQueryEngine(database).execute_readonly(compile_query(plan))

        self.assertEqual(data_version, "insightpilot-inventory-v1")
        self.assertEqual(rows, [
            {"group_value": "alpha", "numerator_cents": 10_000,
             "denominator_cents": 20_000.0, "value": 0.5},
            {"group_value": "nulls", "numerator_cents": 0,
             "denominator_cents": None, "value": None},
            {"group_value": "zero", "numerator_cents": 100,
             "denominator_cents": 0.0, "value": None},
        ])

    def test_metric_results_require_exact_row_equality(self):
        sqlite_rows = [
            {"group_value": "alpha", "numerator_cents": 10_000,
             "denominator_cents": 20_000.0, "value": 0.5}
        ]
        self.assertTrue(strict_rows_equal(sqlite_rows, [dict(sqlite_rows[0])]))
        self.assertFalse(strict_rows_equal(sqlite_rows, [{**sqlite_rows[0], "value": 0.5000001}]))
        self.assertFalse(strict_rows_equal(sqlite_rows, []))

    def test_tenant_rls_gate_fails_on_foreign_or_unscoped_rows(self):
        probes = {
            "tenant-a": {"own_snapshots": 2, "own_cogs": 2,
                         "foreign_snapshots": 0, "foreign_cogs": 0},
            "tenant-b": {"own_snapshots": 2, "own_cogs": 2,
                         "foreign_snapshots": 0, "foreign_cogs": 0},
            "missing": {"visible_snapshots": 0, "visible_cogs": 0},
        }
        self.assertTrue(tenant_rls_passes(probes))
        probes["tenant-a"]["foreign_cogs"] = 1
        self.assertFalse(tenant_rls_passes(probes))
        probes["tenant-a"]["foreign_cogs"] = 0
        probes["missing"]["visible_snapshots"] = 1
        self.assertFalse(tenant_rls_passes(probes))

    def test_dedicated_runner_is_local_bounded_and_never_removes_volumes(self):
        root = Path(__file__).resolve().parents[1]
        compose = (root / "docker-compose.ip1-parity.yml").read_text(encoding="utf-8")
        runner = (root / "scripts/run_ip1_sqlite_postgres_parity.ps1").read_text(encoding="utf-8")
        self.assertIn("pull_policy: never", compose)
        self.assertIn("127.0.0.1:", compose)
        self.assertIn("tmpfs:", compose)
        self.assertNotIn("volumes:", compose)
        self.assertIn("--env-file $envFile", runner)
        self.assertIn("--wait-timeout 60 --pull never", runner)
        self.assertIn("-TimeoutMs 60000", runner)
        self.assertIn("-TimeoutMs 30000", runner)
        self.assertIn("down', '--remove-orphans'", runner)
        self.assertNotIn("down -v", runner.lower())


if __name__ == "__main__":
    unittest.main()
