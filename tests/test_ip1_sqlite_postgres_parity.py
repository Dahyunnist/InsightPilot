from __future__ import annotations

import tempfile
import subprocess
import sys
import json
import hashlib
import unittest
from pathlib import Path

from insightpilot.planner import QueryPlan
from insightpilot.marketing_oracle import calculate_marketing_net_roi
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

    def test_historical_declarative_postgres_join_report_binds_its_source_model(self):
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
        self.assertEqual(report["source_git_sha"], "f284efe175110f0762c56ff758539e1f71a281ac")
        self.assertEqual(report["semantic_model_sha256"],
                         "2e7a619e624fa16da5e7a4c4ff9ef2d08f5b808da35286277f26d9855d9ecc79")
        historical_verifier_sha256 = "085ec986472b42ccc028a147021547f4e4dc3a32f9a28f0727986235024a1524"
        self.assertEqual(report["verifier_sha256"], historical_verifier_sha256)
        self.assertNotEqual(report["semantic_model_sha256"], hashlib.sha256(
            (root / "config/semantic_model.yaml").read_bytes()).hexdigest())
        self.assertNotEqual(report["verifier_sha256"], hashlib.sha256(
            (root / "scripts/verify_ip1_sqlite_postgres_parity.py").read_bytes()).hexdigest())

    def test_postgres_parity_report_binds_source_at_host_run_time(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-08.json")
                            .read_text(encoding="utf-8"))
        cleanup = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-08.cleanup.json")
                             .read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["synthetic_only"])
        self.assertEqual(report["model_calls"], 0)
        self.assertTrue(report["source_worktree_dirty"])
        self.assertEqual(report["semantic_model_sha256"],
                         "7a8aa90b75c6653f2b2be10861463838af308d850df53964dd88be215802a84c")
        self.assertNotEqual(report["semantic_model_sha256"], hashlib.sha256(
            (root / "config/semantic_model.yaml").read_bytes()).hexdigest())
        self.assertTrue(all(row["strict_equal"] for row in report["parity"].values()))
        self.assertTrue(all(row["strict_equal_to_independent_oracle"] for row in
                            report["declarative_join_parity"]["tenants"].values()))
        self.assertEqual(report["tenant_rls"]["status"], "passed")
        self.assertEqual(cleanup["status"], "passed")
        self.assertEqual(cleanup["container_count"], 0)
        self.assertEqual(cleanup["network_count"], 0)
        self.assertFalse(cleanup["volumes_removed"])
        serialized = json.dumps(report)
        self.assertNotIn("postgresql://", serialized.lower())
        self.assertNotIn("password", serialized.lower())

    def test_20261209_inventory_yaml_sql_parity_binds_current_model_and_cleanup(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09.json")
                            .read_text(encoding="utf-8"))
        cleanup = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09.cleanup.json")
                             .read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["synthetic_only"])
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["metric"]["id"], "inventory_turnover")
        self.assertEqual(report["source_git_sha"], "6269a8ddf90fc81b0a7d43f0c28008340ec7ff63")
        self.assertEqual(report["semantic_model_sha256"], hashlib.sha256(
            (root / "config/semantic_model.yaml").read_bytes()).hexdigest())
        self.assertEqual(report["implementation_sha256"]["sql_compiler"], hashlib.sha256(
            (root / "insightpilot/sql.py").read_bytes()).hexdigest())
        self.assertTrue(all(row["strict_equal"] for row in report["parity"].values()))
        self.assertEqual(report["tenant_rls"]["status"], "passed")
        self.assertEqual(cleanup["status"], "passed")
        self.assertEqual(cleanup["container_count"], 0)
        self.assertEqual(cleanup["network_count"], 0)
        self.assertFalse(cleanup["volumes_removed"])

    def test_20261209_declarative_join_postgres_report_matches_independent_oracle(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09.json")
                            .read_text(encoding="utf-8"))
        cleanup = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09.cleanup.json")
                             .read_text(encoding="utf-8"))
        model = json.loads((root / "config/semantic_model.yaml").read_text(encoding="utf-8"))
        metric_id = report["declarative_join_parity"]["metric_id"]
        template = model["query_templates"][metric_id]
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["synthetic_only"])
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["source_git_sha"], "6269a8ddf90fc81b0a7d43f0c28008340ec7ff63")
        self.assertTrue(report["source_worktree_dirty"])
        self.assertEqual(report["verifier_sha256"],
                         "718e45546943893b85fcc166cf1cf545205fd4053d0c2b37b0e4d5227a0329f1")
        self.assertNotEqual(report["verifier_sha256"], hashlib.sha256(
            (root / "scripts/verify_ip1_sqlite_postgres_parity.py").read_bytes()).hexdigest())
        self.assertEqual(report["semantic_model_sha256"], hashlib.sha256(
            (root / "config/semantic_model.yaml").read_bytes()).hexdigest())
        self.assertEqual(report["implementation_sha256"]["sql_compiler"], hashlib.sha256(
            (root / "insightpilot/sql.py").read_bytes()).hexdigest())
        self.assertEqual(template["kind"], "aggregate")
        self.assertTrue(template["joins"])
        self.assertTrue(report["declarative_join_parity"]["sql_contains_approved_join"])
        for tenant in ("tenant-a", "tenant-b"):
            parity = report["declarative_join_parity"]["tenants"][tenant]
            self.assertTrue(parity["strict_equal_to_independent_oracle"])
            self.assertEqual(parity["postgres_rows"], parity["oracle_rows"])
        self.assertEqual(report["tenant_rls"]["status"], "passed")
        self.assertEqual(cleanup["status"], "passed")
        self.assertEqual(cleanup["container_count"], 0)
        self.assertEqual(cleanup["network_count"], 0)
        self.assertFalse(cleanup["volumes_removed"])

    def test_20261209_r2_host_run_verifies_join_oracle_and_order_refund_rls(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09-r2.json")
                            .read_text(encoding="utf-8"))
        cleanup = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09-r2.cleanup.json")
                             .read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["synthetic_only"])
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["source_git_sha"], "144d5efde6a9587d395b9c32c41a2c17559802a8")
        self.assertTrue(report["source_worktree_dirty"])
        self.assertEqual(report["verifier_sha256"], hashlib.sha256(
            (root / "scripts/verify_ip1_sqlite_postgres_parity.py").read_bytes()).hexdigest())
        self.assertEqual(report["semantic_model_sha256"], hashlib.sha256(
            (root / "config/semantic_model.yaml").read_bytes()).hexdigest())
        for name, path in (("sql_compiler", "insightpilot/sql.py"),
                           ("semantic_model_validator", "insightpilot/semantic_model.py"),
                           ("sql_policy", "insightpilot/sql_policy.py")):
            self.assertEqual(report["implementation_sha256"][name], hashlib.sha256(
                (root / path).read_bytes()).hexdigest())
        join = report["declarative_join_parity"]
        self.assertEqual(join["metric_id"], "refund_amount_by_status")
        for tenant in ("tenant-a", "tenant-b"):
            self.assertTrue(join["tenants"][tenant]["strict_equal_to_independent_oracle"])
        self.assertEqual(report["tenant_rls"]["status"], "passed")
        for tenant in ("tenant-a", "tenant-b"):
            probes = report["tenant_rls"]["probes"][tenant]
            self.assertGreater(probes["own_orders"], 0)
            self.assertGreater(probes["own_refunds"], 0)
            self.assertEqual(probes["foreign_orders"], 0)
            self.assertEqual(probes["foreign_refunds"], 0)
        self.assertEqual(report["tenant_rls"]["probes"]["missing"]["visible_orders"], 0)
        self.assertEqual(report["tenant_rls"]["probes"]["missing"]["visible_refunds"], 0)
        self.assertEqual(cleanup["status"], "passed")
        self.assertEqual(cleanup["container_count"], 0)
        self.assertEqual(cleanup["network_count"], 0)
        self.assertFalse(cleanup["volumes_removed"])

    def test_20261209_r3_host_report_binds_runner_and_cleanup(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09-r3.json")
                            .read_text(encoding="utf-8-sig"))
        cleanup = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09-r3.cleanup.json")
                             .read_text(encoding="utf-8-sig"))
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["source_git_sha"], "144d5efde6a9587d395b9c32c41a2c17559802a8")
        self.assertTrue(report["source_worktree_dirty"])
        self.assertEqual(report["runner_sha256"], hashlib.sha256(
            (root / "scripts/run_ip1_sqlite_postgres_parity.ps1").read_bytes()).hexdigest())
        self.assertEqual(report["declarative_join_parity"]["metric_id"], "refund_amount_by_status")
        self.assertTrue(report["tenant_rls"]["status"] == "passed")
        self.assertEqual(cleanup["status"], "passed")
        self.assertEqual(cleanup["container_count"], 0)
        self.assertEqual(cleanup["network_count"], 0)
        self.assertFalse(cleanup["volumes_removed"])

    def test_20261209_r4_host_report_binds_latest_source_and_cleanup(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09-r4.json")
                            .read_text(encoding="utf-8-sig"))
        cleanup = json.loads((root / "reports/ip1-semantic-join-postgres-host-2026-12-09-r4.cleanup.json")
                             .read_text(encoding="utf-8-sig"))
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["source_git_sha"], "3a72914302da7f98ae58585d7ebc8a224cb3edd1")
        self.assertTrue(report["source_worktree_dirty"])
        self.assertEqual(report["runner_sha256"], hashlib.sha256(
            (root / "scripts/run_ip1_sqlite_postgres_parity.ps1").read_bytes()).hexdigest())
        self.assertEqual(report["verifier_sha256"], hashlib.sha256(
            (root / "scripts/verify_ip1_sqlite_postgres_parity.py").read_bytes()).hexdigest())
        self.assertEqual(report["declarative_join_parity"]["metric_id"], "refund_amount_by_status")
        for tenant in ("tenant-a", "tenant-b"):
            self.assertTrue(report["declarative_join_parity"]["tenants"][tenant]
                            ["strict_equal_to_independent_oracle"])
            probes = report["tenant_rls"]["probes"][tenant]
            self.assertEqual(probes["foreign_orders"], 0)
            self.assertEqual(probes["foreign_refunds"], 0)
        self.assertEqual(report["tenant_rls"]["probes"]["missing"]["visible_orders"], 0)
        self.assertEqual(report["tenant_rls"]["probes"]["missing"]["visible_refunds"], 0)
        self.assertEqual(report["model_calls"], 0)
        readme = (root / "README.md").read_text(encoding="utf-8")
        assert "(DEVELOPMENT.md)" in readme
        readme = (root / "DEVELOPMENT.md").read_text(encoding="utf-8")
        self.assertIn("PostgreSQL schema 只在合成 fixture 验证，未在生产数据库验收", readme)
        self.assertEqual(cleanup["status"], "passed")
        self.assertEqual(cleanup["container_count"], 0)
        self.assertEqual(cleanup["network_count"], 0)
        self.assertFalse(cleanup["volumes_removed"])

    def test_20261209_marketing_yaml_sql_parity_binds_run_time_sources_and_cleanup(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports/ip1-marketing-net-roi-postgres-host-2026-12-09.json")
                            .read_text(encoding="utf-8"))
        cleanup = json.loads((root / "reports/ip1-marketing-net-roi-postgres-host-2026-12-09.cleanup.json")
                             .read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "passed")
        self.assertTrue(report["synthetic_only"])
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["source_git_sha"], "688851ef637b20c4495ab2617e8dfd9386f70dfa")
        self.assertTrue(report["source_worktree_dirty"])
        self.assertEqual(report["semantic_model_sha256"], hashlib.sha256(
            (root / "config/semantic_model.yaml").read_bytes()).hexdigest())
        self.assertEqual(report["verifier_sha256"],
                         "c696c5ab3ad280d88ebfa02fe36b4d240b1fc623b4cf55484291bf6a3c59684e")
        self.assertNotEqual(report["verifier_sha256"], hashlib.sha256(
            (root / "scripts/verify_ip1_sqlite_postgres_parity.py").read_bytes()).hexdigest())
        self.assertEqual(report["implementation_sha256"]["sql_compiler"], hashlib.sha256(
            (root / "insightpilot/sql.py").read_bytes()).hexdigest())
        parity = report["marketing_net_roi_parity"]
        self.assertEqual(parity["metric_id"], "marketing_net_roi")
        for tenant in ("tenant-a", "tenant-b"):
            self.assertTrue(parity["tenants"][tenant]["sqlite_postgres_strict_equal"])
            self.assertTrue(parity["tenants"][tenant]["sqlite_matches_independent_oracle"])
        self.assertEqual(report["tenant_rls"]["status"], "passed")
        self.assertEqual(report["roles"]["status"], "passed")
        self.assertEqual(report["host_run_cleanup"]["status"], "passed")
        self.assertEqual(cleanup["status"], "passed")
        self.assertTrue(cleanup["empty_resources_verified"])
        self.assertEqual(cleanup["container_count"], 0)
        self.assertEqual(cleanup["network_count"], 0)
        self.assertFalse(cleanup["volumes_removed"])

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

    def test_marketing_reviewed_sql_matches_independent_oracle_for_both_tenants(self):
        plan = QueryPlan("marketing_net_roi", "2026-11-01", "2026-11-03", None, "campaign")
        with tempfile.TemporaryDirectory(prefix="ip1-marketing-parity-") as temp_dir:
            for tenant in ("tenant-a", "tenant-b"):
                with self.subTest(tenant=tenant):
                    database = Path(temp_dir) / f"{tenant}.sqlite"
                    create_sqlite_fixture(database, tenant)
                    rows, _ = SQLiteQueryEngine(database).execute_readonly(compile_query(plan))
                    oracle_rows = calculate_marketing_net_roi(plan, database)
                    self.assertEqual(rows, oracle_rows)
                    if tenant == "tenant-a":
                        self.assertIn(1200, [row["spend_cents"] for row in rows])
                        self.assertIn(0, [row["spend_cents"] for row in rows])
                        self.assertEqual(len(rows), 2)
                    else:
                        self.assertEqual([row["spend_cents"] for row in rows], [700])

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
                         "foreign_snapshots": 0, "foreign_cogs": 0,
                         "own_orders": 3, "own_refunds": 2,
                         "foreign_orders": 0, "foreign_refunds": 0,
                         "own_campaigns": 2, "own_spend": 2,
                         "foreign_campaigns": 0, "foreign_spend": 0},
            "tenant-b": {"own_snapshots": 2, "own_cogs": 2,
                         "foreign_snapshots": 0, "foreign_cogs": 0,
                         "own_orders": 2, "own_refunds": 1,
                         "foreign_orders": 0, "foreign_refunds": 0,
                         "own_campaigns": 2, "own_spend": 1,
                         "foreign_campaigns": 0, "foreign_spend": 0},
            "missing": {"visible_snapshots": 0, "visible_cogs": 0,
                        "visible_orders": 0, "visible_refunds": 0,
                        "visible_campaigns": 0, "visible_spend": 0},
        }
        self.assertTrue(tenant_rls_passes(probes))
        probes["tenant-a"]["foreign_cogs"] = 1
        self.assertFalse(tenant_rls_passes(probes))
        probes["tenant-a"]["foreign_cogs"] = 0
        probes["missing"]["visible_snapshots"] = 1
        self.assertFalse(tenant_rls_passes(probes))
        probes["missing"]["visible_snapshots"] = 0
        probes["tenant-b"]["foreign_refunds"] = 1
        self.assertFalse(tenant_rls_passes(probes))
        probes["tenant-b"]["foreign_refunds"] = 0
        probes["missing"]["visible_refunds"] = 1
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
        self.assertIn("$dockerVersion = & docker version --format", runner)
        self.assertIn("$dockerVersionExitCode = $LASTEXITCODE", runner)
        self.assertIn("$postgresImageId = & docker image inspect", runner)
        self.assertNotIn("docker version --format '{{.Server.Version}}' *> $null", runner)
        self.assertIn("NotePropertyName runner_sha256", runner)
        self.assertIn("-TimeoutMs 60000", runner)
        self.assertIn("-TimeoutMs 30000", runner)
        self.assertIn("$process.WaitForExit()", runner)
        self.assertIn("Parity verifier did not write a passed report.", runner)
        self.assertIn("empty_resources_verified = $resourcesEmpty", runner)
        self.assertIn("down', '--remove-orphans'", runner)
        self.assertNotIn("down -v", runner.lower())


if __name__ == "__main__":
    unittest.main()
