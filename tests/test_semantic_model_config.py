import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from insightpilot.metrics import METRICS, catalog_document, required_access_scopes
from insightpilot.agent import InsightPilot, _visualization
from insightpilot.metrics import retrieve_metrics
from insightpilot.query_engine import SQLiteQueryEngine
from insightpilot.runner import QueryExecutionError
from insightpilot.semantic_model import load_semantic_model, validate_database_schema, validate_postgres_schema
from insightpilot.planner import OpenAICompatiblePlanner, QueryPlan
from insightpilot.sql import compile_query
from insightpilot.sql_policy import validate_sql
from insightpilot.verification import verify_result
from data.seed import create_database


ROOT = Path(__file__).resolve().parents[1]
MODEL_PATH = ROOT / "config" / "semantic_model.yaml"


class FakePostgresSchemaCatalog:
    def __init__(self, *, data_version, missing=()):
        model = load_semantic_model(MODEL_PATH.resolve())
        missing = set(missing)
        self.catalog_rows = [
            (table, column)
            for table, columns in model["allowed_fields"].items()
            for column in columns
            if (table, column) not in missing
        ]
        self.data_version = data_version
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append((statement, params))
        if "information_schema.columns" in statement:
            return FakePostgresCursor(self.catalog_rows)
        if "FROM data_meta WHERE key = %s" in statement:
            return FakePostgresCursor([(self.data_version,)])
        raise AssertionError("Unexpected PostgreSQL schema probe")


class FakePostgresCursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None


class SemanticModelConfigTests(unittest.TestCase):
    def setUp(self):
        self.model = json.loads(MODEL_PATH.read_text(encoding="utf-8"))

    def _load_copy(self, mutate):
        model = json.loads(json.dumps(self.model))
        mutate(model)
        path = Path(tempfile.mkdtemp()) / "semantic_model.yaml"
        path.write_text(json.dumps(model, ensure_ascii=False), encoding="utf-8")
        return load_semantic_model(path.resolve())

    def test_repository_config_uses_validated_declarative_join_for_refund_status(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        template = model["query_templates"]["refund_amount_by_status"]
        self.assertIsInstance(template, dict)
        plan = QueryPlan("refund_amount_by_status", "2026-11-01", "2026-11-03", None,
                         "refund_status")
        compiled = compile_query(plan, semantic_model=model)
        self.assertIn('FROM "orders" t0 JOIN "refunds" t1', compiled.sql)
        self.assertIn('t0."status" = ?', compiled.sql)
        self.assertEqual(compiled.params, ("2026-11-01T00:00:00Z", "2026-11-03T00:00:00Z", "paid"))

    def test_refund_event_amount_uses_yaml_declarative_query_and_bound_region(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        template = model["query_templates"]["approved_refund_event_amount"]
        self.assertIsInstance(template, dict)
        plan = QueryPlan("approved_refund_event_amount", "2026-11-01", "2026-11-03",
                         "华东", "refund_day_utc")
        compiled = compile_query(plan, semantic_model=model)
        self.assertIn('substr(t1."refunded_at", 1, 10) AS group_value', compiled.sql)
        self.assertIn('t0."region" = ?', compiled.sql)
        self.assertIn('t1."status" = ?', compiled.sql)
        self.assertEqual(compiled.params, (
            "2026-11-01T00:00:00Z", "2026-11-03T00:00:00Z", "approved", "paid", "华东",
        ))
        self.assertEqual(compiled.sql.count("?"), len(compiled.params))
        self.assertEqual(compiled.sql.count(";"), 0)
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "refund-events.sqlite"
            connection = sqlite3.connect(database)
            try:
                connection.executescript(
                    "CREATE TABLE orders(order_id TEXT, status TEXT, region TEXT);"
                    "CREATE TABLE refunds(order_id TEXT, status TEXT, refunded_at TEXT, amount_cents INTEGER);"
                    "INSERT INTO orders VALUES ('o1','paid','华东'), ('o2','paid','华南'), ('o3','cancelled','华东');"
                    "INSERT INTO refunds VALUES "
                    "('o1','approved','2026-11-01T12:00:00Z',100), "
                    "('o1','rejected','2026-11-01T13:00:00Z',50), "
                    "('o2','approved','2026-11-01T14:00:00Z',200), "
                    "('o3','approved','2026-11-01T15:00:00Z',300);"
                )
                cursor = connection.execute(compiled.sql, compiled.params)
                rows = [dict(zip((column[0] for column in cursor.description), row))
                        for row in cursor.fetchall()]
            finally:
                connection.close()
        self.assertEqual(rows, [{"group_value": "2026-11-01", "amount_cents": 100}])

    def test_approved_refund_amount_is_yaml_driven_and_keeps_zero_groups(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        self.assertIsInstance(model["query_templates"]["approved_refund_amount"], dict)
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "refund-amount.sqlite"
            connection = sqlite3.connect(database)
            try:
                connection.executescript(
                    "CREATE TABLE orders(order_id TEXT, product_id TEXT, region TEXT, channel TEXT, "
                    "ordered_at TEXT, status TEXT, paid_amount_cents INTEGER);"
                    "CREATE TABLE products(product_id TEXT, category TEXT);"
                    "CREATE TABLE refunds(refund_id TEXT, order_id TEXT, refunded_at TEXT, "
                    "amount_cents INTEGER, status TEXT);"
                    "CREATE TABLE data_meta(key TEXT, value TEXT);"
                    "INSERT INTO data_meta VALUES ('data_version','insightpilot-enterprise-v1'), "
                    "('order_count','4');"
                    "INSERT INTO products VALUES ('p1','A'), ('p2','B');"
                    "INSERT INTO orders VALUES "
                    "('o1','p1','华东','web','2026-11-01T10:00:00Z','paid',1000), "
                    "('o2','p2','华东','store','2026-11-02T10:00:00Z','paid',2000), "
                    "('o3','p1','华东','web','2026-11-02T10:00:00Z','cancelled',3000), "
                    "('o4','p2','华南','store','2026-12-01T10:00:00Z','paid',4000);"
                    "INSERT INTO refunds VALUES "
                    "('r1','o1','2026-11-03T10:00:00Z',100,'approved'), "
                    "('r2','o1','2026-11-03T11:00:00Z',50,'approved'), "
                    "('r3','o1','2026-11-03T12:00:00Z',200,'rejected'), "
                    "('r4','o2','2026-11-03T10:00:00Z',25,'rejected'), "
                    "('r5','o3','2026-11-03T10:00:00Z',500,'approved'), "
                    "('r6','o4','2026-12-02T10:00:00Z',700,'approved');"
                )
                connection.commit()
                plan = QueryPlan("approved_refund_amount", "2026-11-01", "2026-11-03",
                                 "华东", "category")
                compiled = compile_query(plan, semantic_model=model)
                rows = [dict(zip((column[0] for column in cursor.description), row))
                        for cursor in [connection.execute(compiled.sql, compiled.params)]
                        for row in cursor.fetchall()]
                verification = verify_result(plan, rows, database, semantic_model=model)
                month_plan = QueryPlan("approved_refund_amount", "2026-11-01", "2026-11-03",
                                       None, "month_utc")
                month_query = compile_query(month_plan, semantic_model=model)
            finally:
                connection.close()
        self.assertIn('substr(t0."ordered_at", 1, 7) AS group_value', month_query.sql)
        self.assertEqual({row["group_value"]: row["amount_cents"] for row in rows}, {"A": 150, "B": 0})
        self.assertTrue(verification["passed"], verification)
        self.assertEqual(compiled.params, (
            "approved", "2026-11-01T00:00:00Z", "2026-11-03T00:00:00Z", "paid", "华东",
        ))
        self.assertEqual(compiled.sql.count("?"), len(compiled.params))

    def test_missing_required_section_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "missing required sections"):
            self._load_copy(lambda model: model.pop("metrics"))

    def test_semantic_yaml_schema_rejects_unknown_fields_and_allowlist_drift(self):
        cases = (
            (lambda model: model.update(unreviewed_section={}), "Unknown semantic model fields"),
            (lambda model: model["metrics"][0].update(unreviewed_field="value"),
             "Semantic metric fields do not match schema"),
            (lambda model: model["dimensions"]["region"].update(unreviewed_field="value"),
             "Invalid semantic dimension source"),
            (lambda model: model["allowed_fields"]["orders"].remove("region"),
             "Semantic lineage exceeds field allowlist"),
        )
        for mutate, expected_error in cases:
            with self.subTest(expected_error=expected_error), self.assertRaisesRegex(ValueError, expected_error):
                self._load_copy(mutate)

    def test_loader_returns_a_defensive_copy_of_cached_model(self):
        first = load_semantic_model(MODEL_PATH.resolve())
        original_scope = first["metrics"][0]["access_scopes"][:]
        first["metrics"][0]["access_scopes"].clear()
        second = load_semantic_model(MODEL_PATH.resolve())
        self.assertEqual(second["metrics"][0]["access_scopes"], original_scope)

    def test_agent_revalidates_injected_semantic_model(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        model["allowed_fields"]["orders"].append("customer_email")
        with self.assertRaisesRegex(ValueError, "allowlist exceeds declared tables"):
            InsightPilot(object(), Path("unused.sqlite"), semantic_model=model, tracer=None)

    def test_unknown_lineage_field_fails_closed(self):
        def corrupt(model):
            model["metrics"][0]["lineage"].append("orders.customer_email")

        with self.assertRaisesRegex(ValueError, "Unknown semantic lineage field"):
            self._load_copy(corrupt)

    def test_region_aliases_come_from_semantic_model(self):
        model = self._load_copy(lambda candidate: candidate["dimensions"]["region"]["aliases"].update(
            {"合成东区": "华东"}
        ))
        planner = OpenAICompatiblePlanner.__new__(OpenAICompatiblePlanner)
        planner.configure_semantic_model(model)
        self.assertEqual(planner._requested_regions("合成东区退款率"), ["华东"])

    def test_region_alias_cannot_map_to_unknown_value(self):
        def corrupt(model):
            model["dimensions"]["region"]["aliases"]["虚构地区"] = "未知地区"

        with self.assertRaisesRegex(ValueError, "Invalid semantic region values or aliases"):
            self._load_copy(corrupt)

    def test_semantic_result_unit_controls_value_visualization(self):
        plan = QueryPlan("synthetic", "2026-10-01", "2026-10-08", None, "region")
        chart = _visualization(plan, [{"group_value": "fixture", "value": 125}], "cents")
        self.assertEqual({"field": "value", "unit": "cents"}, chart["y"])
        self.assertIsNone(_visualization(plan, [{"group_value": "fixture", "value": 1}], "mixed"))

    def test_unknown_semantic_result_unit_fails_closed(self):
        def corrupt(model):
            model["metrics"][0]["result_unit"] = "widgets"

        with self.assertRaisesRegex(ValueError, "Invalid semantic result unit"):
            self._load_copy(corrupt)

    def test_yaml_template_mapping_selects_reviewed_compiler_implementation(self):
        plan = QueryPlan("approved_refund_amount_rate", "2026-10-01", "2026-10-08", None, None)
        model = load_semantic_model(MODEL_PATH.resolve())
        normal_sql = compile_query(plan, semantic_model=model).sql
        alternate = self._load_copy(
            lambda candidate: candidate["query_templates"].update(
                {plan.metric_id: "approved_refund_amount"}
            )
        )
        selected_sql = compile_query(plan, semantic_model=alternate).sql
        self.assertNotEqual(normal_sql, selected_sql)
        selected = compile_query(plan, semantic_model=alternate)
        validate_sql(selected.sql)
        self.assertTrue(selected.params)
        self.assertIn("?", selected.sql)

    def test_unknown_yaml_template_is_rejected(self):
        def corrupt(model):
            model["query_templates"][model["metrics"][0]["metric_id"]] = "unreviewed_template"

        with self.assertRaisesRegex(ValueError, "Missing reviewed query template"):
            self._load_copy(corrupt)

    def _new_metric_template(self, model):
        metric_id = "synthetic_paid_amount_total"
        model["metrics"].append({
            "metric_id": metric_id,
            "result_unit": "cents",
            "label": "合成实付金额总和",
            "formula": "实付金额求和",
            "time_basis": "下单时间（UTC）",
            "refund_status": "仅 paid",
            "definition_version": "1.0.0",
            "effective_from": "2026-10-01",
            "grain": "订单",
            "source_tables": ["orders"],
            "lineage": ["orders.paid_amount_cents", "orders.ordered_at", "orders.status", "orders.region"],
            "valid_dimensions": ["region"],
            "access_scopes": ["refund:read"],
            "definition_source": "synthetic-test",
            "example_question": "合成测试指标",
            "required_data_versions": ["insightpilot-s0-v1"],
            "business_domain": "synthetic",
            "numerator_definition": "实付金额总和",
            "denominator_definition": "无",
            "timezone": "UTC",
            "freshness": "synthetic fixture",
        })
        model["query_templates"][metric_id] = {
            "kind": "aggregate",
            "source_table": "orders",
            "value_field": "orders.paid_amount_cents",
            "aggregation": "sum",
            "time_field": "orders.ordered_at",
            "joins": [],
            "filters": [{"field": "orders.status", "operator": "eq", "value": "paid"}],
            "dimensions": {"region": "orders.region"},
        }
        return metric_id

    def test_yaml_only_metric_compiles_parameterized_sql(self):
        model = self._load_copy(self._new_metric_template)
        metric_id = "synthetic_paid_amount_total"
        plan = QueryPlan(metric_id, "2026-10-01", "2026-10-08", "华东", "region")
        compiled = compile_query(plan, semantic_model=model)
        validate_sql(compiled.sql)
        self.assertEqual(compiled.params, ("2026-10-01T00:00:00Z", "2026-10-08T00:00:00Z", "paid", "华东"))
        self.assertIn("SUM(t0.\"paid_amount_cents\") AS amount_cents", compiled.sql)
        self.assertEqual(compiled.sql.count("?"), len(compiled.params))

    def test_order_counts_metric_is_yaml_driven_with_distinct_aggregates(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        plan = QueryPlan("approved_refund_order_counts", "2026-10-01", "2026-11-01", "华东", None)
        compiled = compile_query(plan, semantic_model=model)
        validate_sql(compiled.sql)
        self.assertIn('COUNT(DISTINCT t0."order_id") AS "paid_orders"', compiled.sql)
        self.assertIn('COUNT(DISTINCT t1."order_id") AS "refunded_orders"', compiled.sql)
        self.assertEqual(compiled.sql.count("?"), len(compiled.params))

        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "orders.sqlite"
            connection = sqlite3.connect(database)
            connection.executescript(
                "CREATE TABLE orders(order_id TEXT, status TEXT, ordered_at TEXT, region TEXT);"
                "CREATE TABLE refunds(refund_id TEXT, order_id TEXT, status TEXT);"
                "INSERT INTO orders VALUES "
                "('o1','paid','2026-10-05T00:00:00Z','华东'),"
                "('o2','paid','2026-10-06T00:00:00Z','华东'),"
                "('o3','cancelled','2026-10-07T00:00:00Z','华东');"
                "INSERT INTO refunds VALUES "
                "('r1','o1','approved'),('r2','o1','approved'),"
                "('r3','o2','declined'),('r4','o3','approved');"
            )
            connection.row_factory = sqlite3.Row
            rows = [dict(row) for row in connection.execute(compiled.sql, compiled.params)]
            connection.close()
            result = verify_result(plan, rows, database, semantic_model=model)

        self.assertEqual(rows, [{"group_value": "全部", "paid_orders": 2, "refunded_orders": 1}])
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["method"], "independent_python_declarative_aggregate")

    def test_declarative_multi_aggregates_reject_untrusted_fields_and_aliases(self):
        attacks = (
            lambda template: template["aggregates"][0].update(field="orders.customer_email"),
            lambda template: template["aggregates"][0].update(alias='x"; DROP TABLE orders;--'),
            lambda template: template["aggregates"][0].update(distinct="yes"),
            lambda template: template["aggregates"][0].update(aggregation="sum", distinct=True),
        )
        for attack in attacks:
            def corrupt(model):
                attack(model["query_templates"]["approved_refund_order_counts"])

            with self.subTest(attack=attack), self.assertRaises(ValueError):
                self._load_copy(corrupt)

    def test_weighted_refund_attribution_is_yaml_driven_and_independently_verified(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        template = model["query_templates"]["approved_refund_campaign_attribution"]
        self.assertIsInstance(template, dict)
        plan = QueryPlan("approved_refund_campaign_attribution", "2026-10-01", "2026-10-10",
                         None, "campaign")
        compiled = compile_query(plan, semantic_model=model)
        self.assertEqual(compiled.vm_step_budget, 1_000_000)
        self.assertIn('COALESCE(t3."campaign_name", \'未归因\')', compiled.sql)
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "campaign-attribution.sqlite"
            connection = sqlite3.connect(database)
            connection.executescript(
                "CREATE TABLE orders(order_id TEXT, status TEXT, ordered_at TEXT, region TEXT);"
                "CREATE TABLE refunds(order_id TEXT, status TEXT, amount_cents INTEGER);"
                "CREATE TABLE campaign_attributions(order_id TEXT, campaign_id TEXT, weight REAL);"
                "CREATE TABLE campaigns(campaign_id TEXT, campaign_name TEXT);"
                "INSERT INTO orders VALUES "
                "('o1','paid','2026-10-02T00:00:00Z','华东'),"
                "('o2','paid','2026-10-03T00:00:00Z','华东'),"
                "('o3','paid','2026-10-04T00:00:00Z','华东');"
                "INSERT INTO refunds VALUES "
                "('o1','approved',60),('o2','approved',20),('o3','declined',90);"
                "INSERT INTO campaign_attributions VALUES "
                "('o1','a',0.25),('o1','b',0.75),('o3','c',1.0);"
                "INSERT INTO campaigns VALUES ('a','A'),('b','B'),('c','C');"
            )
            connection.row_factory = sqlite3.Row
            rows = [dict(row) for row in connection.execute(compiled.sql, compiled.params)]
            result = verify_result(plan, rows, database, semantic_model=model)
            connection.close()
        indexed = {row["group_value"]: row for row in rows}
        self.assertEqual(set(indexed), {"A", "B", "C", "未归因"})
        self.assertEqual(indexed["A"]["numerator_cents"], 15)
        self.assertEqual(indexed["B"]["numerator_cents"], 45)
        self.assertEqual(indexed["未归因"]["numerator_cents"], 20)
        self.assertEqual(indexed["C"]["numerator_cents"], 0)
        self.assertEqual({row["denominator_cents"] for row in rows}, {80})
        self.assertAlmostEqual(sum(row["value"] for row in rows), 1.0, places=9)
        self.assertTrue(result["passed"], result)

    def test_weighted_declarative_aggregate_rejects_untrusted_weight_configuration(self):
        attacks = (
            lambda item: item.update(weight_field="campaign_attributions.email"),
            lambda item: item.update(null_weight=True),
            lambda item: item.pop("weight_field"),
        )
        for attack in attacks:
            def corrupt(model):
                attack(model["query_templates"]["approved_refund_campaign_attribution"]["aggregates"][0])

            with self.subTest(attack=attack), self.assertRaises(ValueError):
                self._load_copy(corrupt)

    def test_refund_cohort_summary_is_yaml_driven_for_multi_refund_and_zero_cases(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        template = model["query_templates"]["approved_refund_cohort_summary"]
        self.assertIsInstance(template, dict)
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "cohort.sqlite"
            connection = sqlite3.connect(database)
            connection.executescript(
                "CREATE TABLE orders(order_id TEXT, status TEXT, ordered_at TEXT, region TEXT);"
                "CREATE TABLE refunds(refund_id TEXT, order_id TEXT, status TEXT, amount_cents INTEGER);"
                "INSERT INTO orders VALUES "
                "('o1','paid','2026-10-05T00:00:00Z','华东'),"
                "('o2','paid','2026-10-06T00:00:00Z','华东'),"
                "('o3','paid','2026-10-07T00:00:00Z','华南'),"
                "('o4','cancelled','2026-10-08T00:00:00Z','华东');"
                "INSERT INTO refunds VALUES "
                "('r1','o1','approved',100),('r2','o1','approved',50),"
                "('r3','o1','declined',500),('r4','o2','declined',300),"
                "('r5','o4','approved',700);"
            )
            connection.row_factory = sqlite3.Row
            for region, expected in (
                ("华东", {"numerator_cents": 150, "refunded_orders": 1, "paid_orders": 2}),
                ("华南", {"numerator_cents": 0, "refunded_orders": 0, "paid_orders": 1}),
            ):
                plan = QueryPlan("approved_refund_cohort_summary", "2026-10-01", "2026-11-01",
                                 region, None)
                compiled = compile_query(plan, semantic_model=model)
                validate_sql(compiled.sql)
                rows = [dict(row) for row in connection.execute(compiled.sql, compiled.params)]
                verification = verify_result(plan, rows, database, semantic_model=model)
                with self.subTest(region=region):
                    self.assertEqual(rows, [{"group_value": "全部", **expected}])
                    self.assertTrue(verification["passed"], verification)
                    self.assertEqual(verification["method"], "independent_python_declarative_aggregate")
            connection.close()

    def test_order_refund_rate_uses_declarative_distinct_counts_and_safe_ratio(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        self.assertIsInstance(model["query_templates"]["approved_refund_order_rate"], dict)
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "order-rate.sqlite"
            connection = sqlite3.connect(database)
            connection.executescript(
                "CREATE TABLE orders(order_id TEXT, product_id TEXT, status TEXT, ordered_at TEXT, "
                "region TEXT, channel TEXT);"
                "CREATE TABLE refunds(refund_id TEXT, order_id TEXT, status TEXT);"
                "CREATE TABLE products(product_id TEXT, category TEXT);"
                "INSERT INTO products VALUES ('p1','A'),('p2','B');"
                "INSERT INTO orders VALUES "
                "('o1','p1','paid','2026-10-05T00:00:00Z','华东','web'),"
                "('o2','p1','paid','2026-10-06T00:00:00Z','华东','web'),"
                "('o3','p2','paid','2026-10-07T00:00:00Z','华东','store'),"
                "('o4','p2','cancelled','2026-10-08T00:00:00Z','华东','store');"
                "INSERT INTO refunds VALUES "
                "('r1','o1','approved'),('r2','o1','approved'),"
                "('r3','o3','approved'),('r4','o4','approved');"
            )
            connection.row_factory = sqlite3.Row
            plan = QueryPlan("approved_refund_order_rate", "2026-10-01", "2026-11-01",
                             None, "category")
            compiled = compile_query(plan, semantic_model=model)
            validate_sql(compiled.sql)
            self.assertIn('NULLIF(COUNT(DISTINCT t0."order_id"), 0)', compiled.sql)
            rows = [dict(row) for row in connection.execute(compiled.sql, compiled.params)]
            connection.close()
            result = verify_result(plan, rows, database, semantic_model=model)

        self.assertEqual({row["group_value"]: (row["numerator"], row["denominator"], row["value"])
                          for row in rows}, {"A": (1, 2, 0.5), "B": (1, 1, 1.0)})
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["method"], "independent_python_declarative_aggregate")

    def test_yaml_only_metric_flows_from_catalog_to_execution_and_independent_oracle(self):
        model = self._load_copy(self._new_metric_template)
        metric_id = "synthetic_paid_amount_total"
        question = "2026-10-05 至 2026-10-13 合成实付金额总和，按地区统计"
        candidates = retrieve_metrics(question, semantic_model=model)
        self.assertEqual([metric.metric_id for metric in candidates], [metric_id])

        class CatalogPlanner:
            def __init__(self):
                self.calls = 0

            def configure_semantic_model(self, semantic_model):
                self.semantic_model = semantic_model

            def plan(self, _question):
                self.calls += 1
                selected = retrieve_metrics(_question, semantic_model=self.semantic_model)[0]
                return QueryPlan(selected.metric_id, "2026-10-05", "2026-10-13", None, "region",
                                 metric_version=selected.definition_version)

        with tempfile.TemporaryDirectory() as directory:
            database = create_database(Path(directory) / "fixture.sqlite")
            planner = CatalogPlanner()
            pilot = InsightPilot(planner, database, semantic_model=model, tracer=None)
            result = pilot.analyze(question)
            self.assertEqual(result["status"], "answered")
            self.assertEqual(result["metric"]["id"], metric_id)
            self.assertTrue(result["verification"]["passed"])
            self.assertEqual(result["verification"]["method"], "independent_python_declarative_aggregate")
            self.assertIn("SUM(t0.\"paid_amount_cents\")", result["sql"])
            self.assertEqual(result["sql"].count("?"), len(result["parameters"]))
            self.assertEqual(result["cache_hit"], False)
            cached = pilot.analyze(question)
            self.assertEqual(cached["status"], "answered")
            self.assertTrue(cached["cache_hit"])
            self.assertEqual(planner.calls, 1)

    def test_declarative_join_aggregate_matches_independent_oracle(self):
        def add_join_metric(model):
            metric_id = self._new_metric_template(model)
            model["allowed_joins"].append(
                {"left": "orders.product_id", "right": "products.product_id", "type": "left"}
            )
            metric = model["metrics"][-1]
            metric.update({
                "label": "合成品类实付金额",
                "example_question": "合成品类实付金额",
                "source_tables": ["orders", "products"],
                "lineage": ["orders.product_id", "orders.paid_amount_cents", "orders.ordered_at",
                            "orders.status", "products.product_id", "products.category"],
                "valid_dimensions": ["category"],
            })
            model["query_templates"][metric_id].update({
                "joins": [{"left": "orders.product_id", "right": "products.product_id", "type": "inner"}],
                "dimensions": {"category": "products.category"},
            })

        model = self._load_copy(add_join_metric)
        metric_id = "synthetic_paid_amount_total"
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "join-fixture.sqlite"
            connection = sqlite3.connect(database)
            connection.executescript(
                "CREATE TABLE orders(order_id TEXT, product_id TEXT, region TEXT, channel TEXT, "
                "ordered_at TEXT, status TEXT, paid_amount_cents INTEGER);"
                "CREATE TABLE products(product_id TEXT, category TEXT);"
                "CREATE TABLE refunds(refund_id TEXT, order_id TEXT, refunded_at TEXT, amount_cents INTEGER, status TEXT);"
                "CREATE TABLE data_meta(key TEXT, value TEXT);"
                "INSERT INTO products VALUES ('p1', 'A'), ('p2', 'B');"
                "INSERT INTO orders VALUES "
                "('o1', 'p1', '华东', 'web', '2026-10-05T00:00:00Z', 'paid', 100),"
                "('o2', 'p2', '华东', 'web', '2026-10-06T00:00:00Z', 'paid', 200),"
                "('o3', 'missing', '华东', 'web', '2026-10-07T00:00:00Z', 'paid', 300),"
                "('o4', 'p1', '华东', 'web', '2026-10-08T00:00:00Z', 'cancelled', 900);"
            )
            connection.close()
            plan = QueryPlan(metric_id, "2026-10-01", "2026-10-10", None, "category")
            for join_type, expected in (
                ("inner", {"A": 100, "B": 200}),
                ("left", {"A": 100, "B": 200, None: 300}),
            ):
                with self.subTest(join_type=join_type):
                    model["query_templates"][metric_id]["joins"][0]["type"] = join_type
                    compiled = compile_query(plan, semantic_model=model)
                    validate_sql(compiled.sql)
                    rows, _ = SQLiteQueryEngine(database).execute_readonly(compiled)
                    result = verify_result(plan, rows, database, semantic_model=model)
                    self.assertTrue(result["passed"], result)
                    self.assertEqual(result["method"], "independent_python_declarative_aggregate")
                    self.assertEqual({row["group_value"]: row["amount_cents"] for row in rows}, expected)
                    postgres_result = verify_result(
                        plan, rows, database, semantic_model=model, backend_name="postgresql",
                        reference_identity_verified=True,
                    )
                    self.assertTrue(postgres_result["passed"], postgres_result)
                    self.assertEqual(postgres_result["method"],
                                     "independent_python_declarative_aggregate")

    def test_refund_amount_rate_rolls_up_order_grain_without_repeating_denominator(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        plan = QueryPlan("approved_refund_amount_rate", "2026-10-01", "2026-10-10", None, None)
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "refund-grain.sqlite"
            connection = sqlite3.connect(database)
            connection.executescript(
                "CREATE TABLE orders(order_id TEXT, product_id TEXT, region TEXT, channel TEXT, "
                "ordered_at TEXT, status TEXT, paid_amount_cents INTEGER);"
                "CREATE TABLE refunds(refund_id TEXT, order_id TEXT, refunded_at TEXT, amount_cents INTEGER, status TEXT);"
                "CREATE TABLE products(product_id TEXT, category TEXT);"
                "CREATE TABLE data_meta(key TEXT, value TEXT);"
                "INSERT INTO products VALUES ('p1', 'A'), ('p2', 'B');"
                "INSERT INTO orders VALUES "
                "('o1', 'p1', '华东', 'web', '2026-10-05T00:00:00Z', 'paid', 100),"
                "('o2', 'p2', '华东', 'web', '2026-10-06T00:00:00Z', 'paid', 300);"
                "INSERT INTO refunds VALUES "
                "('r1', 'o1', '2026-10-05T01:00:00Z', 10, 'approved'),"
                "('r2', 'o1', '2026-10-05T02:00:00Z', 20, 'approved'),"
                "('r3', 'o2', '2026-10-06T01:00:00Z', 30, 'approved'),"
                "('r4', 'o2', '2026-10-06T02:00:00Z', 500, 'rejected');"
            )
            connection.close()
            compiled = compile_query(plan, semantic_model=model)
            validate_sql(compiled.sql)
            self.assertIn(', t0."order_id"', compiled.sql)
            self.assertIn("NULLIF(SUM(grain_rows.\"denominator_cents\"), 0)", compiled.sql)
            rows, _ = SQLiteQueryEngine(database).execute_readonly(compiled)
            self.assertEqual(rows[0]["numerator_cents"], 60)
            self.assertEqual(rows[0]["denominator_cents"], 400)
            self.assertAlmostEqual(rows[0]["value"], 0.15)
            result = verify_result(plan, rows, database, semantic_model=model)
            self.assertTrue(result["passed"], result)
            category_plan = QueryPlan(
                "approved_refund_amount_rate", "2026-10-01", "2026-10-10", None, "category"
            )
            category_query = compile_query(category_plan, semantic_model=model)
            category_rows, _ = SQLiteQueryEngine(database).execute_readonly(category_query)
            category_result = verify_result(category_plan, category_rows, database, semantic_model=model)
            self.assertTrue(category_result["passed"], category_result)
            self.assertEqual(
                {row["group_value"]: row["value"] for row in category_rows},
                {"A": 0.3, "B": 0.1},
            )

    def test_grain_aware_declarative_template_requires_rollup_for_every_aggregate(self):
        def remove_rollup(model):
            model["query_templates"]["approved_refund_amount_rate"]["aggregates"][0].pop("rollup")

        with self.assertRaisesRegex(ValueError, "Grain-aware aggregates require joined grain field and rollups"):
            self._load_copy(remove_rollup)

    def test_refund_amount_contribution_uses_share_of_total_and_independent_oracle(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        plan = QueryPlan("approved_refund_amount_contribution", "2026-10-01", "2026-10-10", None, "category")
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "refund-contribution.sqlite"
            connection = sqlite3.connect(database)
            connection.executescript(
                "CREATE TABLE orders(order_id TEXT, product_id TEXT, region TEXT, channel TEXT, "
                "ordered_at TEXT, status TEXT, paid_amount_cents INTEGER);"
                "CREATE TABLE refunds(refund_id TEXT, order_id TEXT, refunded_at TEXT, amount_cents INTEGER, status TEXT);"
                "CREATE TABLE products(product_id TEXT, category TEXT);"
                "CREATE TABLE data_meta(key TEXT, value TEXT);"
                "INSERT INTO products VALUES ('p1', 'A'), ('p2', 'B');"
                "INSERT INTO orders VALUES "
                "('o1', 'p1', 'east', 'web', '2026-10-05T00:00:00Z', 'paid', 100),"
                "('o2', 'p2', 'east', 'web', '2026-10-06T00:00:00Z', 'paid', 100);"
                "INSERT INTO refunds VALUES "
                "('r1', 'o1', '2026-10-05T01:00:00Z', 10, 'approved'),"
                "('r2', 'o1', '2026-10-05T02:00:00Z', 20, 'approved'),"
                "('r3', 'o2', '2026-10-06T01:00:00Z', 30, 'approved'),"
                "('r4', 'o2', '2026-10-06T02:00:00Z', 900, 'rejected');"
            )
            connection.close()
            compiled = compile_query(plan, semantic_model=model)
            validate_sql(compiled.sql)
            self.assertIn("OVER ()", compiled.sql)
            rows, _ = SQLiteQueryEngine(database).execute_readonly(compiled)
            result = verify_result(plan, rows, database, semantic_model=model)
            self.assertTrue(result["passed"], result)
            self.assertEqual({row["group_value"]: row["numerator_cents"] for row in rows}, {"A": 30, "B": 30})
            self.assertEqual({row["group_value"]: row["value"] for row in rows}, {"A": 0.5, "B": 0.5})

    def test_postgres_declarative_join_requires_verified_reference_identity(self):
        def add_join_metric(model):
            metric_id = self._new_metric_template(model)
            model["metrics"][-1].update({
                "source_tables": ["orders", "products"],
                "lineage": ["orders.product_id", "orders.paid_amount_cents", "orders.ordered_at",
                            "orders.status", "products.product_id", "products.category"],
                "valid_dimensions": ["category"],
            })
            model["query_templates"][metric_id].update({
                "joins": [{"left": "orders.product_id", "right": "products.product_id", "type": "inner"}],
                "dimensions": {"category": "products.category"},
            })

        model = self._load_copy(add_join_metric)
        plan = QueryPlan("synthetic_paid_amount_total", "2026-10-01", "2026-10-10", None, "category")
        result = verify_result(plan, [], Path("unused.sqlite"), semantic_model=model, backend_name="postgresql")
        self.assertFalse(result["passed"])
        self.assertEqual(result["method"], "declarative_oracle_unsupported")

    def test_yaml_only_metric_is_published_and_supplies_its_access_scope(self):
        def add_private_metric(model):
            metric_id = self._new_metric_template(model)
            model["metrics"][-1]["access_scopes"] = ["finance:read"]

        model = self._load_copy(add_private_metric)
        question = "查询合成实付金额总和"
        catalog = catalog_document(model)
        self.assertIn("synthetic_paid_amount_total", {item["metric_id"] for item in catalog["metrics"]})
        self.assertEqual(required_access_scopes(question, semantic_model=model), {"finance:read"})

    def test_declarative_template_rejects_untrusted_identifiers_and_operators(self):
        attacks = (
            lambda template: template.update(source_table="secret_table"),
            lambda template: template.update(value_field="orders.customer_id"),
            lambda template: template["filters"][0].update(operator="; DROP TABLE orders"),
        )
        for attack in attacks:
            def corrupt(model):
                metric_id = self._new_metric_template(model)
                attack(model["query_templates"][metric_id])

            with self.subTest(attack=attack), self.assertRaises(ValueError):
                self._load_copy(corrupt)

    def test_missing_metric_formula_fails_closed(self):
        def corrupt(model):
            model["metrics"][0]["formula"] = "  "

        with self.assertRaisesRegex(ValueError, "Invalid semantic formula"):
            self._load_copy(corrupt)

    def test_missing_required_schema_section_fails_closed(self):
        def corrupt(model):
            model.pop("required_fields")

        with self.assertRaisesRegex(ValueError, "missing required sections"):
            self._load_copy(corrupt)

    def test_catalog_metrics_are_loaded_from_semantic_model(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        self.assertEqual(set(METRICS), {metric["metric_id"] for metric in model["metrics"]})
        catalog = catalog_document()
        self.assertEqual(catalog["dimensions"], model["dimensions"])
        self.assertEqual(catalog["catalog_version"], model["catalog_version"])
        for metric in model["metrics"]:
            loaded = METRICS[metric["metric_id"]]
            self.assertEqual(loaded.formula, metric["formula"])
            self.assertEqual(list(loaded.valid_dimensions), metric["valid_dimensions"])

    def test_sqlite_schema_accepts_core_fields_and_absent_optional_tables(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        required = {
            "orders": {"order_id", "product_id", "region", "channel", "ordered_at", "status", "paid_amount_cents"},
            "refunds": {"refund_id", "order_id", "refunded_at", "recorded_at", "amount_cents", "status"},
            "products": {"product_id", "category"},
            "data_meta": {"key", "value"},
        }
        connection = sqlite3.connect(":memory:")
        try:
            for table in required:
                columns = model["allowed_fields"][table]
                declaration = ", ".join(f'"{name}" TEXT' for name in columns)
                connection.execute(f'CREATE TABLE "{table}" ({declaration})')
            connection.execute("INSERT INTO data_meta(key, value) VALUES ('data_version', 'insightpilot-s0-v1')")
            validate_database_schema(connection)
        finally:
            connection.close()

    def test_sqlite_schema_requires_active_metric_join_tables_for_data_version(self):
        model = load_semantic_model(MODEL_PATH.resolve())
        connection = sqlite3.connect(":memory:")
        try:
            for table in ("orders", "refunds", "products", "data_meta"):
                declaration = ", ".join(f'"{name}" TEXT' for name in model["allowed_fields"][table])
                connection.execute(f'CREATE TABLE "{table}" ({declaration})')
            connection.execute(
                "INSERT INTO data_meta(key, value) VALUES ('data_version', 'insightpilot-multidomain-v1')"
            )
            with self.assertRaisesRegex(ValueError, "schema is missing required fields: campaign_attributions"):
                validate_database_schema(connection)
        finally:
            connection.close()

    def test_sqlite_schema_missing_core_field_fails_engine_construction(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "broken.sqlite"
            connection = sqlite3.connect(path)
            connection.executescript(
                "CREATE TABLE orders(order_id TEXT);"
                "CREATE TABLE refunds(refund_id TEXT);"
                "CREATE TABLE products(product_id TEXT);"
                "CREATE TABLE data_meta(key TEXT, value TEXT);"
                "INSERT INTO data_meta VALUES ('data_version', 'insightpilot-s0-v1');"
            )
            connection.close()
            with self.assertRaisesRegex(QueryExecutionError, "schema does not match"):
                SQLiteQueryEngine(path)

    def test_postgres_schema_validator_accepts_fake_active_catalog_without_connection(self):
        connection = FakePostgresSchemaCatalog(data_version="insightpilot-enterprise-v1")
        validate_postgres_schema(connection)
        self.assertEqual(len(connection.statements), 2)
        self.assertIn("information_schema.columns", connection.statements[0][0])
        self.assertEqual(connection.statements[1][1], ("data_version",))

    def test_postgres_schema_validator_rejects_missing_active_lineage_field(self):
        connection = FakePostgresSchemaCatalog(
            data_version="insightpilot-multidomain-v1",
            missing={("campaign_attributions", "weight")},
        )
        with self.assertRaisesRegex(ValueError, "schema is missing required fields: campaign_attributions"):
            validate_postgres_schema(connection)

    def test_postgres_schema_validator_requires_active_join_keys(self):
        connection = FakePostgresSchemaCatalog(
            data_version="insightpilot-enterprise-v1",
            missing={("campaign_attributions", "order_id")},
        )
        with self.assertRaisesRegex(ValueError, "schema is missing required fields: campaign_attributions"):
            validate_postgres_schema(connection)

    def test_postgres_schema_validator_allows_inactive_optional_tables(self):
        connection = FakePostgresSchemaCatalog(
            data_version="insightpilot-s0-v1",
            missing={("campaign_attributions", "weight"),
                     ("inventory_daily_snapshots", "snapshot_at")},
        )
        validate_postgres_schema(connection)


if __name__ == "__main__":
    unittest.main()
