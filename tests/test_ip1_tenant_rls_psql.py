from __future__ import annotations

import unittest
from pathlib import Path


class IP1TenantRlsPsqlRunnerTests(unittest.TestCase):
    def test_psql_canary_uses_real_postgres_rls_without_sql_compiler(self):
        root = Path(__file__).resolve().parents[1]
        runner = (root / "scripts/verify_ip1_tenant_rls_psql.py").read_text(encoding="utf-8")
        self.assertIn("current_setting('app.tenant_id', true)", runner)
        self.assertIn("ENABLE ROW LEVEL SECURITY", runner)
        self.assertIn("FORCE ROW LEVEL SECURITY", runner)
        self.assertIn("tenant-a RLS assertion failed", runner)
        self.assertIn("tenant-b RLS assertion failed", runner)
        self.assertIn("missing tenant context exposed rows", runner)
        self.assertIn("postgres:16-alpine", runner)
        self.assertIn('"--pull", "never"', runner)
        self.assertIn('"down", "--remove-orphans"', runner)
        self.assertIn('base + ["down", "--remove-orphans"]', runner)
        self.assertNotIn("sqlglot", runner.lower())
        self.assertNotIn("gold", runner.lower())
        self.assertNotIn("ledger", runner.lower())


if __name__ == "__main__":
    unittest.main()
