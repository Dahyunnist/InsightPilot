import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import psycopg
from insightpilot.planner import QueryPlan
from insightpilot.query_engine import PostgresQueryEngine, QueryEngine, SQLiteQueryEngine
from insightpilot.runner import QueryExecutionError, QueryTimeoutError
from insightpilot.semantic_model import load_semantic_model
from insightpilot.sql import compile_query


class FakeConnection:
    def __init__(self, rows=(), error=None):
        self.rows = list(rows)
        self.error = error
        self.calls = []
        self.description = [SimpleNamespace(name="group_value"), SimpleNamespace(name="value")]
        model = load_semantic_model()
        self.schema_rows = [(table, column) for table, columns in model["tables"].items()
                            for column in model["allowed_fields"][table]]
        self.data_version = model["data_contract_version"]

    @contextmanager
    def transaction(self):
        yield

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        if "FROM data_meta" in sql:
            return self
        if self.error and ("FROM orders" in sql or 'FROM "orders"' in sql):
            raise self.error
        if "information_schema.columns" in sql:
            return self
        if sql.startswith("SELECT ") and ("FROM orders" in sql or 'FROM "orders"' in sql):
            return self
        return self

    def fetchmany(self, size):
        return self.rows[:size]

    def fetchone(self):
        return (self.data_version,)

    def fetchall(self):
        if self.calls and "information_schema.columns" in self.calls[-1][0]:
            return self.schema_rows
        return []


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
        self.data_version = "insightpilot-multidomain-v1"

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        if self.error and "FROM data_meta" in sql:
            raise self.error
        return self

    def fetchall(self):
        if self.calls and "information_schema.columns" in self.calls[-1][0]:
            return self.schema_rows
        return self.metadata


class QueryEngineTests(unittest.TestCase):
    def test_declarative_query_rejects_period_comparison_instead_of_dropping_period(self):
        plan = QueryPlan(
            "refund_amount_by_status", "2026-01-01", "2026-01-08", None, "refund_status",
            (("2026-01-01", "2026-01-08"), ("2026-02-01", "2026-02-08")),
        )
        with self.assertRaisesRegex(ValueError, "do not support period comparisons"):
            compile_query(plan)

    def test_declarative_query_rejects_mismatched_period_and_date_range(self):
        plan = QueryPlan(
            "refund_amount_by_status", "2026-01-01", "2026-01-08", None, "refund_status",
            (("2025-12-01", "2026-01-01"),),
        )
        with self.assertRaisesRegex(ValueError, "does not match plan date range"):
            compile_query(plan)

    def test_postgres_startup_schema_check_is_read_only_and_cached_per_pool(self):
        connection = FakeConnection()
        pool = FakePool(connection)
        engine = PostgresQueryEngine("unused", pool=pool)

        engine.validate_schema_at_startup()
        engine.validate_schema_at_startup()

        statements = [sql for sql, _params in connection.calls]
        self.assertEqual(2, statements.count("SET TRANSACTION READ ONLY"))
        self.assertEqual(2, statements.count("SET LOCAL ROLE insightpilot_reader"))
        self.assertEqual(1, sum("information_schema.columns" in sql for sql in statements))

    def test_refund_queries_use_postgres_compatible_join_syntax(self):
        plans = (
            QueryPlan("approved_refund_amount_rate", "2026-10-05", "2026-10-12", None, None),
            QueryPlan("approved_refund_campaign_attribution", "2026-10-05", "2026-10-12", None, "campaign"),
        )
        for plan in plans:
            with self.subTest(metric=plan.metric_id):
                sql = compile_query(plan).sql
                if plan.metric_id == "approved_refund_amount_rate":
                    self.assertIn('LEFT JOIN "refunds" t1 ON', sql)
                else:
                    self.assertIn('LEFT JOIN "refunds" t1 ON', sql)
                    self.assertIn('LEFT JOIN "campaign_attributions" t2 ON', sql)
                    self.assertIn('LEFT JOIN "campaigns" t3 ON', sql)
                    self.assertIn("COALESCE(t3.\"campaign_name\", '未归因')", sql)
                    self.assertIn("approved", compile_query(plan).params)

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

    def test_declarative_join_compiles_and_binds_parameters_for_postgres_adapter(self):
        model = load_semantic_model()
        metric_id = "synthetic_paid_amount_total"
        metric = {
            "metric_id": metric_id, "result_unit": "cents", "label": "合成品类实付金额",
            "formula": "合成订单实付金额求和", "time_basis": "下单时间（UTC）",
            "refund_status": "仅 paid", "definition_version": "1.0.0",
            "effective_from": "2026-10-01", "grain": "订单 × 品类",
            "source_tables": ["orders", "products"],
            "lineage": ["orders.product_id", "orders.paid_amount_cents", "orders.ordered_at",
                        "orders.status", "orders.region", "products.product_id", "products.category"],
            "valid_dimensions": ["category", "region"], "access_scopes": ["refund:read"],
            "definition_source": "synthetic-test", "example_question": "合成品类实付金额？",
            "required_data_versions": ["insightpilot-s0-v1"], "business_domain": "synthetic",
            "numerator_definition": "实付金额总和", "denominator_definition": "无",
            "timezone": "UTC", "freshness": "synthetic fixture",
        }
        model["metrics"].append(metric)
        model["allowed_joins"].append(
            {"left": "orders.product_id", "right": "products.product_id", "type": "inner"}
        )
        model["query_templates"][metric_id] = {
            "kind": "aggregate", "source_table": "orders", "value_field": "orders.paid_amount_cents",
            "aggregation": "sum", "time_field": "orders.ordered_at",
            "joins": [{"left": "orders.product_id", "right": "products.product_id", "type": "inner"}],
            "filters": [{"field": "orders.status", "operator": "eq", "value": "paid"}],
            "dimensions": {"category": "products.category", "region": "orders.region"},
        }
        plan = QueryPlan(metric_id, "2026-10-01", "2026-10-08", "华东", "category")
        query = compile_query(plan, semantic_model=model)
        self.assertEqual(query.params, ("2026-10-01T00:00:00Z", "2026-10-08T00:00:00Z", "paid", "华东"))
        self.assertEqual(query.sql.count("?"), len(query.params))

        connection = FakeConnection([("A", 100)])
        connection.description = [SimpleNamespace(name="group_value"), SimpleNamespace(name="amount_cents")]
        engine = PostgresQueryEngine("unused", tenant_id="tenant-a", pool=FakePool(connection))
        rows, backend = engine.execute_readonly(query)

        statement, params = next(
            (sql, bound) for sql, bound in connection.calls if 'FROM "orders"' in sql and '"products"' in sql
        )
        self.assertEqual(backend, "postgresql")
        self.assertEqual(rows, [{"group_value": "A", "amount_cents": 100}])
        self.assertIn("JOIN", statement)
        self.assertNotIn("?", statement)
        self.assertEqual(statement.count("%s"), len(query.params))
        self.assertEqual(params, query.params)
        self.assertIn(("SET LOCAL ROLE insightpilot_reader", ()), connection.calls)
        self.assertIn(("SELECT set_config('app.tenant_id', %s, true)", ("tenant-a",)), connection.calls)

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
                       if ('FROM orders' in sql or 'FROM "orders"' in sql) and "LIMIT 100" in sql]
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

    def test_postgres_schema_mismatch_fails_before_dataset_identity_or_planning(self):
        connection = MetadataConnection()
        connection.schema_rows = [row for row in connection.schema_rows
                                  if row != ("orders", "order_id")]
        engine = PostgresQueryEngine("unused", tenant_id="tenant-a", pool=FakePool(connection))

        with self.assertRaises(QueryExecutionError) as raised:
            engine.read_data_identity()

        self.assertEqual(raised.exception.failure_code, "schema_error")
        self.assertFalse(any("FROM data_meta" in sql for sql, _ in connection.calls))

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
