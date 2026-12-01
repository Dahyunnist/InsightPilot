import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import psycopg
from insightpilot.planner import QueryPlan
from insightpilot.query_engine import PostgresQueryEngine, QueryEngine, SQLiteQueryEngine
from insightpilot.runner import QueryExecutionError, QueryTimeoutError
from insightpilot.sql import compile_query


class FakeConnection:
    def __init__(self, rows=(), error=None):
        self.rows = list(rows)
        self.error = error
        self.calls = []
        self.description = [SimpleNamespace(name="group_value"), SimpleNamespace(name="value")]

    @contextmanager
    def transaction(self):
        yield

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        if self.error and "FROM orders" in sql:
            raise self.error
        if sql.startswith("SELECT ") and "FROM orders" in sql:
            return self
        return self

    def fetchmany(self, size):
        return self.rows[:size]


class FakePool:
    def __init__(self, connection):
        self.value = connection

    @contextmanager
    def connection(self):
        yield self.value


class MetadataConnection(FakeConnection):
    def __init__(self, error=None):
        super().__init__(error=error)
        self.metadata = [("data_version", "insightpilot-multidomain-v1"),
                         ("data_fingerprint", "f" * 64)]

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        if self.error and "FROM data_meta" in sql:
            raise self.error
        return self

    def fetchall(self):
        return self.metadata


class QueryEngineTests(unittest.TestCase):
    def test_refund_queries_use_postgres_compatible_join_syntax(self):
        plans = (
            QueryPlan("approved_refund_amount_rate", "2026-10-05", "2026-10-12", None, None),
            QueryPlan("approved_refund_campaign_attribution", "2026-10-05", "2026-10-12", None, "campaign"),
        )
        for plan in plans:
            with self.subTest(metric=plan.metric_id):
                sql = compile_query(plan).sql
                self.assertIn("JOIN refunds r ON", sql)
                self.assertNotIn("CROSS JOIN refunds r ON", sql)

    def test_postgres_adapter_is_query_engine_and_binds_scope_and_parameters(self):
        connection = FakeConnection([("全部", 0.25)])
        engine = PostgresQueryEngine("unused", tenant_id="tenant-a", pool=FakePool(connection))
        query = compile_query(QueryPlan("approved_refund_order_rate", "2026-10-01", "2026-10-08", None, None))
        self.assertIsInstance(engine, QueryEngine)
        self.assertEqual(engine.backend_name, "postgresql")
        self.assertTrue(engine.requires_tenant_scope)

        rows, version = engine.execute_readonly(query)

        self.assertEqual(rows, [{"group_value": "全部", "value": 0.25}])
        self.assertEqual(version, "postgresql")
        self.assertIn(("SET TRANSACTION READ ONLY", ()), connection.calls)
        self.assertIn(("SET LOCAL ROLE insightpilot_reader", ()), connection.calls)
        self.assertIn(("SELECT set_config('app.tenant_id', %s, true)", ("tenant-a",)), connection.calls)
        self.assertIn(("SELECT set_config('statement_timeout', %s, true)", ("2000ms",)), connection.calls)
        statement, params = connection.calls[-1]
        self.assertIn("LIMIT 100", statement)
        self.assertEqual(params, query.params)

    def test_reused_pool_rebinds_local_tenant_scope_for_each_request(self):
        connection = FakeConnection([("全部", 0.25)])
        engine = PostgresQueryEngine("unused", pool=FakePool(connection))
        query = compile_query(QueryPlan("approved_refund_order_rate", "2026-10-01", "2026-10-08", None, None))

        engine.execute_readonly(query, tenant_id="tenant-a")
        engine.execute_readonly(query, tenant_id="tenant-b")

        scope_calls = [call for call in connection.calls
                       if call[0] == "SELECT set_config('app.tenant_id', %s, true)"]
        self.assertEqual(scope_calls, [
            ("SELECT set_config('app.tenant_id', %s, true)", ("tenant-a",)),
            ("SELECT set_config('app.tenant_id', %s, true)", ("tenant-b",)),
        ])
        query_calls = [index for index, (sql, _params) in enumerate(connection.calls)
                       if "FROM orders" in sql and "LIMIT 100" in sql]
        scope_indexes = [index for index, (sql, _params) in enumerate(connection.calls)
                         if sql == "SELECT set_config('app.tenant_id', %s, true)"]
        self.assertEqual(len(query_calls), 2)
        self.assertEqual(len(scope_indexes), 2)
        self.assertTrue(all(scope_index < query_index
                            for scope_index, query_index in zip(scope_indexes, query_calls)))

    def test_postgres_reads_dataset_identity_inside_tenant_scoped_readonly_transaction(self):
        connection = MetadataConnection()
        engine = PostgresQueryEngine("unused", tenant_id="tenant-a", pool=FakePool(connection))
        self.assertEqual(engine.read_data_identity(), ("insightpilot-multidomain-v1", "f" * 64))
        self.assertIn(("SET TRANSACTION READ ONLY", ()), connection.calls)
        self.assertIn(("SET LOCAL ROLE insightpilot_reader", ()), connection.calls)
        self.assertIn(("SELECT set_config('statement_timeout', %s, true)", ("2000ms",)), connection.calls)
        self.assertIn(("SELECT set_config('app.tenant_id', %s, true)", ("tenant-a",)), connection.calls)

        missing_tenant = PostgresQueryEngine("unused", pool=FakePool(MetadataConnection()))
        with self.assertRaises(QueryExecutionError) as raised:
            missing_tenant.read_data_identity()
        self.assertEqual(raised.exception.failure_code, "tenant_scope_missing")

    def test_postgres_data_identity_timeout_uses_statement_budget_and_maps_timeout(self):
        timeout = RuntimeError("canceling statement due to statement timeout")
        timeout.sqlstate = "57014"
        connection = MetadataConnection(error=timeout)
        engine = PostgresQueryEngine("unused", tenant_id="tenant-a", pool=FakePool(connection),
                                     statement_timeout_ms=75)

        with self.assertRaises(QueryTimeoutError) as raised:
            engine.read_data_identity()

        self.assertEqual(raised.exception.failure_code, "statement_timeout")
        self.assertIn(("SELECT set_config('statement_timeout', %s, true)", ("75ms",)), connection.calls)

    def test_postgres_data_identity_maps_rls_permission_failure_separately_from_schema_errors(self):
        denied = RuntimeError("permission denied for table data_meta")
        denied.sqlstate = "42501"
        engine = PostgresQueryEngine("unused", tenant_id="tenant-a",
                                     pool=FakePool(MetadataConnection(error=denied)))

        with self.assertRaises(QueryExecutionError) as raised:
            engine.read_data_identity()

        self.assertEqual(raised.exception.failure_code, "permission_denied")

    def test_postgres_requires_trusted_tenant_and_rejects_mutations_before_pool(self):
        pool = MagicMock()
        engine = PostgresQueryEngine("unused", pool=pool)
        query = compile_query(QueryPlan("approved_refund_order_rate", "2026-10-01", "2026-10-08", None, None))
        with self.assertRaises(QueryExecutionError) as missing_context:
            engine.execute_readonly(query)
        self.assertEqual(missing_context.exception.failure_code, "tenant_scope_missing")
        for sql in ("DELETE FROM orders", "DROP TABLE orders", "SELECT customer_id FROM orders LIMIT 1",
                    "SELECT email FROM customers LIMIT 1", "SELECT phone FROM customers LIMIT 1"):
            with self.subTest(sql=sql), self.assertRaises(QueryExecutionError) as policy_error:
                engine.execute_readonly(type(query)(sql, ()), tenant_id="tenant-a")
            self.assertEqual(policy_error.exception.failure_code, "sql_policy")
        with self.assertRaises(QueryExecutionError):
            engine.execute_readonly(type(query)(query.sql, ("one-value",)), tenant_id="tenant-a")
        pool.connection.assert_not_called()

    def test_postgres_maps_statement_timeout_and_enforces_result_budget(self):
        timeout = RuntimeError("canceling statement due to statement timeout")
        timeout.sqlstate = "57014"
        engine = PostgresQueryEngine("unused", tenant_id="tenant-a", pool=FakePool(FakeConnection(error=timeout)))
        query = compile_query(QueryPlan("approved_refund_order_rate", "2026-10-01", "2026-10-08", None, None))
        with self.assertRaises(QueryTimeoutError) as raised:
            engine.execute_readonly(query)
        self.assertEqual(raised.exception.failure_code, "statement_timeout")

        engine = PostgresQueryEngine("unused", tenant_id="tenant-a", pool=FakePool(FakeConnection([(str(i), 0.1) for i in range(3)])), max_rows=2)
        with self.assertRaises(QueryExecutionError):
            engine.execute_readonly(query)

    def test_postgres_close_does_not_close_caller_owned_pool(self):
        pool = MagicMock()
        engine = PostgresQueryEngine("unused", pool=pool)
        engine.close()
        pool.close.assert_not_called()

    def test_owned_pool_is_discarded_after_connection_error(self):
        pool = MagicMock()
        engine = PostgresQueryEngine("unused")
        engine._pool = pool

        engine._reset_pool_after_connection_error(pool, psycopg.OperationalError("server connection lost"))

        self.assertIsNone(engine._pool)
        pool.close.assert_called_once_with(timeout=0)

    def test_owned_pool_is_kept_after_non_connection_error(self):
        pool = MagicMock()
        engine = PostgresQueryEngine("unused")
        engine._pool = pool

        engine._reset_pool_after_connection_error(pool, ValueError("invalid local query"))

        self.assertIs(engine._pool, pool)
        pool.close.assert_not_called()

    def test_owned_pool_is_kept_after_statement_timeout(self):
        pool = MagicMock()
        engine = PostgresQueryEngine("unused")
        engine._pool = pool

        engine._reset_pool_after_connection_error(pool, psycopg.errors.QueryCanceled("statement timeout"))

        self.assertIs(engine._pool, pool)
        pool.close.assert_not_called()

    def test_sqlite_compatibility_adapter_rejects_unsupported_tenant_scope(self):
        engine = SQLiteQueryEngine(None)
        with self.assertRaises(QueryExecutionError):
            engine.execute_readonly(compile_query(QueryPlan("approved_refund_order_rate", "2026-10-01", "2026-10-08", None, None)), tenant_id="tenant-a")


if __name__ == "__main__":
    unittest.main()
