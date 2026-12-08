"""Independent scalar checks for the fixed S0/S4 refund metrics."""

from __future__ import annotations

from decimal import Decimal
import sqlite3
from threading import Event

from .planner import QueryPlan
from .marketing_oracle import calculate_marketing_net_roi
from .inventory_oracle import calculate_inventory_turnover
from .metrics import METRICS
from .runner import execute_readonly
from .sql import CompiledQuery
from .semantic_model import _validate_declarative_template, load_semantic_model


def _order_filters(plan: QueryPlan, alias: str = "o") -> tuple[str, list[str]]:
    filters = [f"{alias}.status = 'paid'", f"{alias}.ordered_at >= ?", f"{alias}.ordered_at < ?"]
    params = [plan.start_date + "T00:00:00Z", plan.end_date + "T00:00:00Z"]
    if plan.region:
        filters.append(f"{alias}.region = ?")
        params.append(plan.region)
    return " AND ".join(filters), params


def compile_verification_query(plan: QueryPlan) -> CompiledQuery:
    if plan.metric_id == "approved_refund_campaign_attribution":
        where, params = _order_filters(plan)
        sql = f"""WITH eligible_orders AS MATERIALIZED (
 SELECT o.order_id FROM orders o WHERE {where}
), refunds_by_order AS (
 SELECT r.order_id,SUM(r.amount_cents) AS refund_cents
 FROM eligible_orders e JOIN refunds r ON r.order_id=e.order_id
 WHERE r.status='approved' GROUP BY r.order_id
), grouped AS (
 SELECT COALESCE(c.campaign_name,'未归因') AS group_value,
        SUM(r.refund_cents*CASE WHEN a.campaign_id IS NULL THEN 1.0 ELSE a.weight END) AS numerator_cents
 FROM refunds_by_order r LEFT JOIN campaign_attributions a ON a.order_id=r.order_id
 LEFT JOIN campaigns c ON c.campaign_id=a.campaign_id
 GROUP BY COALESCE(c.campaign_name,'未归因')
), campaign_keys AS (
 SELECT c.campaign_name AS group_value FROM eligible_orders e
 JOIN campaign_attributions a ON a.order_id=e.order_id
 JOIN campaigns c ON c.campaign_id=a.campaign_id
 UNION SELECT '未归因' FROM eligible_orders e
 WHERE NOT EXISTS (SELECT 1 FROM campaign_attributions a WHERE a.order_id=e.order_id)
), totals AS (
 SELECT k.group_value,COALESCE(g.numerator_cents,0) AS numerator_cents
 FROM campaign_keys k LEFT JOIN grouped g ON g.group_value=k.group_value
)
SELECT group_value,numerator_cents,SUM(numerator_cents) OVER () AS denominator_cents
FROM totals ORDER BY group_value LIMIT 100"""
        return CompiledQuery(sql, tuple(params), vm_step_budget=1_000_000)
    if plan.metric_id == "refund_amount_by_status" and plan.dimension == "refund_status":
        start, end = plan.periods[0] if plan.periods else (plan.start_date, plan.end_date)
        filters = ["r.refunded_at>=?", "r.refunded_at<?", "o.status='paid'"]
        params = [start + "T00:00:00Z", end + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region=?")
            params.append(plan.region)
        return CompiledQuery(f"SELECT r.status AS group_value,SUM(r.amount_cents) AS amount_cents FROM refunds r JOIN orders o ON o.order_id=r.order_id WHERE {' AND '.join(filters)} GROUP BY r.status ORDER BY group_value LIMIT 100", tuple(params))
    if plan.dimension is not None and plan.metric_id != "approved_refund_event_amount":
        expressions = {"category": "p.category", "channel": "o.channel", "region": "o.region",
                      "month_utc": "substr(o.ordered_at,1,7)"}
        expression = expressions.get(plan.dimension)
        if expression is None:
            raise ValueError("No grouped verifier exists for this dimension")
        where, params = _order_filters(plan)
        join_product = " LEFT JOIN products p ON p.product_id=o.product_id" if plan.dimension == "category" else ""
        if plan.metric_id == "approved_refund_order_rate":
            value_expr = "1.0*SUM(CASE WHEN r.order_id IS NULL THEN 0 ELSE 1 END)/NULLIF(COUNT(*),0)"
        else:
            value_expr = "SUM(COALESCE(r.refund_cents,0))*1.0/NULLIF(SUM(o.paid_amount_cents),0)"
        sql = f"""WITH eligible_orders AS (
 SELECT o.order_id,o.paid_amount_cents,o.region,o.channel,o.ordered_at,o.product_id
 FROM orders o WHERE {where}
), refund_by_order AS (
 SELECT r.order_id,SUM(r.amount_cents) AS refund_cents
 FROM eligible_orders e CROSS JOIN refunds r ON r.order_id=e.order_id
 WHERE r.status='approved' GROUP BY r.order_id
)
SELECT {expression} AS group_value,
       COUNT(*) AS paid_orders,
       SUM(CASE WHEN r.order_id IS NULL THEN 0 ELSE 1 END) AS refunded_orders,
       SUM(CASE WHEN r.order_id IS NULL THEN 0 ELSE 1 END) AS numerator,
       COUNT(*) AS denominator,
       SUM(COALESCE(r.refund_cents,0)) AS numerator_cents,
       SUM(o.paid_amount_cents) AS denominator_cents,
       {value_expr} AS value,
       SUM(COALESCE(r.refund_cents,0)) AS amount_cents
FROM eligible_orders o{join_product}
LEFT JOIN refund_by_order r ON r.order_id=o.order_id
GROUP BY {expression} ORDER BY group_value LIMIT 100"""
        return CompiledQuery(sql, tuple(params))
    if plan.metric_id == "approved_refund_event_amount" and plan.dimension == "refund_day_utc":
        start, end = plan.periods[0] if plan.periods else (plan.start_date, plan.end_date)
        filters = ["r.status='approved'", "r.refunded_at>=?", "r.refunded_at<?", "o.status='paid'"]
        params = [start + "T00:00:00Z", end + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region=?")
            params.append(plan.region)
        return CompiledQuery(f"SELECT substr(r.refunded_at,1,10) AS group_value,SUM(r.amount_cents) AS amount_cents FROM refunds r JOIN orders o ON o.order_id=r.order_id WHERE {' AND '.join(filters)} GROUP BY group_value ORDER BY group_value LIMIT 100", tuple(params))
    if plan.metric_id == "approved_refund_order_rate" and len(plan.periods) > 1:
        if len(plan.periods) != 2:
            raise ValueError("Period comparison requires two ranges")
        values = []
        params: list[str] = []
        for index, (start, end) in enumerate(plan.periods, start=1):
            values.append("(?, ?, ?)")
            params.extend([f"period_{index}", start + "T00:00:00Z", end + "T00:00:00Z"])
        region_filter = " AND o.region = ?" if plan.region else ""
        if plan.region:
            params.extend([plan.region, plan.region])
        numerator = (
            "SELECT COUNT(*) FROM orders o WHERE o.status = 'paid' "
            "AND o.ordered_at >= p.start_at AND o.ordered_at < p.end_at" + region_filter +
            " AND EXISTS (SELECT 1 FROM refunds r WHERE r.order_id = o.order_id AND r.status = 'approved')"
        )
        denominator = (
            "SELECT COUNT(*) FROM orders o WHERE o.status = 'paid' "
            "AND o.ordered_at >= p.start_at AND o.ordered_at < p.end_at" + region_filter
        )
        sql = f"""WITH periods(period_label, start_at, end_at) AS (VALUES {', '.join(values)})
SELECT p.period_label AS group_value, ({numerator}) AS numerator, ({denominator}) AS denominator,
       1.0 * ({numerator}) / NULLIF(({denominator}), 0) AS value
FROM periods p LIMIT 100"""
        # The ratio repeats both scalar subqueries.
        if plan.region:
            params.extend([plan.region, plan.region])
        return CompiledQuery(sql, tuple(params))

    if plan.metric_id in ("approved_refund_order_rate", "approved_refund_amount_rate"):
        where, params = _order_filters(plan)
        if plan.metric_id == "approved_refund_order_rate":
            aggregates = "COUNT(r.order_id) AS numerator, COUNT(*) AS denominator"
            ratio = "1.0 * COUNT(r.order_id) / NULLIF(COUNT(*), 0)"
        else:
            aggregates = ("SUM(COALESCE(r.refund_cents, 0)) AS numerator_cents, "
                          "SUM(e.paid_amount_cents) AS denominator_cents")
            ratio = ("1.0 * SUM(COALESCE(r.refund_cents, 0)) / "
                     "NULLIF(SUM(e.paid_amount_cents), 0)")
        sql = f"""WITH eligible_orders AS (
 SELECT o.order_id,o.paid_amount_cents FROM orders o WHERE {where}
), approved_refunds AS (
 SELECT r.order_id,SUM(r.amount_cents) AS refund_cents
 FROM refunds r JOIN eligible_orders e ON e.order_id=r.order_id
 WHERE r.status='approved' GROUP BY r.order_id
)
SELECT {aggregates}, {ratio} AS value
FROM eligible_orders e LEFT JOIN approved_refunds r ON r.order_id=e.order_id
LIMIT 1"""
        return CompiledQuery(sql, tuple(params))

    if plan.metric_id == "approved_refund_event_amount":
        start, end = plan.periods[0] if plan.periods else (plan.start_date, plan.end_date)
        filters = ["r.status = 'approved'", "r.refunded_at >= ?", "r.refunded_at < ?", "o.status = 'paid'"]
        params = [start + "T00:00:00Z", end + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region = ?")
            params.append(plan.region)
        return CompiledQuery(
            f"SELECT SUM(r.amount_cents) AS amount_cents FROM refunds r JOIN orders o ON o.order_id = r.order_id WHERE {' AND '.join(filters)} LIMIT 1",
            tuple(params),
        )

    if plan.metric_id == "refund_amount_by_status":
        start, end = plan.periods[0] if plan.periods else (plan.start_date, plan.end_date)
        filters = ["r.refunded_at >= ?", "r.refunded_at < ?", "o.status = 'paid'"]
        params = [start + "T00:00:00Z", end + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region = ?")
            params.append(plan.region)
        sql = f"SELECT r.status AS group_value, SUM(r.amount_cents) AS amount_cents FROM refunds r JOIN orders o ON o.order_id = r.order_id WHERE {' AND '.join(filters)} GROUP BY r.status ORDER BY r.status LIMIT 100"
        return CompiledQuery(sql, tuple(params))

    if plan.metric_id in ("approved_refund_amount", "approved_refund_amount_contribution"):
        where, params = _order_filters(plan)
        amount = (
            "SELECT SUM(r.amount_cents) FROM refunds r JOIN orders o ON o.order_id = r.order_id WHERE "
            + where + " AND r.status = 'approved'"
        )
        if plan.metric_id == "approved_refund_amount_contribution":
            sql = f"SELECT ({amount}) AS numerator_cents, ({amount}) AS denominator_cents, 1.0 * ({amount}) / NULLIF(({amount}), 0) AS value LIMIT 1"
            params *= 4
        else:
            sql = f"SELECT ({amount}) AS amount_cents LIMIT 1"
        return CompiledQuery(sql, tuple(params))

    if plan.metric_id == "approved_refund_order_counts":
        where, params = _order_filters(plan)
        refunded = where + " AND EXISTS (SELECT 1 FROM refunds r WHERE r.order_id = o.order_id AND r.status = 'approved')"
        sql = (
            f"SELECT (SELECT COUNT(*) FROM orders o WHERE {where}) AS paid_orders, "
            f"(SELECT COUNT(*) FROM orders o WHERE {refunded}) AS refunded_orders LIMIT 1"
        )
        return CompiledQuery(sql, tuple(params * 2))

    if plan.metric_id == "approved_refund_cohort_summary":
        where, params = _order_filters(plan)
        refunded = where + " AND EXISTS (SELECT 1 FROM refunds r WHERE r.order_id = o.order_id AND r.status = 'approved')"
        amount = (
            "SELECT SUM(r.amount_cents) FROM refunds r JOIN orders o ON o.order_id = r.order_id WHERE "
            + where + " AND r.status = 'approved'"
        )
        sql = (
            f"SELECT ({amount}) AS numerator_cents, "
            f"(SELECT COUNT(*) FROM orders o WHERE {refunded}) AS refunded_orders, "
            f"(SELECT COUNT(*) FROM orders o WHERE {where}) AS paid_orders LIMIT 1"
        )
        return CompiledQuery(sql, tuple(params * 3))

    where, params = _order_filters(plan)
    if plan.metric_id == "approved_refund_order_rate":
        numerator = (
            "SELECT COUNT(*) FROM orders o WHERE " + where +
            " AND EXISTS (SELECT 1 FROM refunds r WHERE r.order_id = o.order_id AND r.status = 'approved')"
        )
        denominator = "SELECT COUNT(*) FROM orders o WHERE " + where
        sql = f"SELECT ({numerator}) AS numerator, ({denominator}) AS denominator, 1.0 * ({numerator}) / NULLIF(({denominator}), 0) AS value LIMIT 1"
        return CompiledQuery(sql, tuple(params * 4))
    if plan.metric_id == "approved_refund_amount_rate":
        numerator = (
            "SELECT SUM(r.amount_cents) FROM refunds r JOIN orders o ON o.order_id = r.order_id "
            "WHERE " + where + " AND r.status = 'approved'"
        )
        denominator = "SELECT SUM(o.paid_amount_cents) FROM orders o WHERE " + where
        sql = f"SELECT ({numerator}) AS numerator_cents, ({denominator}) AS denominator_cents, 1.0 * ({numerator}) / NULLIF(({denominator}), 0) AS value LIMIT 1"
        return CompiledQuery(sql, tuple(params * 4))
    raise ValueError("No verifier exists for this metric")


def _verify_declarative_aggregate(plan: QueryPlan, rows: list[dict], database_path,
                                 semantic_model: dict, cancel_event: Event | None,
                                 backend_name: str, reference_identity_verified: bool) -> dict:
    """Verify templates against the independent SQLite reference when identities match."""
    template = semantic_model.get("query_templates", {}).get(plan.metric_id)
    reference_allowed = backend_name == "sqlite" or (
        backend_name == "postgresql" and reference_identity_verified
    )
    if not isinstance(template, dict) or not reference_allowed:
        return {"passed": False, "method": "declarative_oracle_unsupported",
                "checks": {"reference_identity_verified": reference_identity_verified}}
    metric = next((item for item in semantic_model.get("metrics", [])
                   if item.get("metric_id") == plan.metric_id), None)
    if metric is None:
        return {"passed": False, "method": "declarative_oracle_invalid_template",
                "checks": {"metric_contract": False}}
    approved_joins = {(item["left"], item["right"], item["type"])
                      for item in semantic_model.get("allowed_joins", [])}
    try:
        _validate_declarative_template(template, metric, semantic_model, approved_joins)
    except (KeyError, TypeError, ValueError):
        return {"passed": False, "method": "declarative_oracle_invalid_template",
                "checks": {"validated_template": False}}
    source = template.get("source_table")
    if cancel_event is not None and cancel_event.is_set():
        from .runner import QueryCancelledError
        raise QueryCancelledError("分析已取消。")
    references = [template["value_field"], template["time_field"]]
    references.extend(item["field"] for item in template["filters"])
    for join in template["joins"]:
        references.extend((join["left"], join["right"]))
    dimension_field = template["dimensions"].get(plan.dimension) if plan.dimension else None
    if plan.dimension and dimension_field is None:
        return {"passed": False, "method": "declarative_oracle_unsupported",
                "checks": {"dimension_supported": False}}
    if dimension_field:
        references.append(dimension_field)
    if plan.region is not None:
        region_field = template["dimensions"].get("region")
        if region_field is None:
            return {"passed": False, "method": "declarative_oracle_unsupported",
                    "checks": {"region_supported": False}}
        references.append(region_field)
    columns_by_table: dict[str, list[str]] = {}
    for reference in references:
        table, column = reference.split(".", 1)
        if column not in columns_by_table.setdefault(table, []):
            columns_by_table[table].append(column)
    uri = database_path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        table_rows = {}
        for table, columns in columns_by_table.items():
            sql = f'SELECT {", ".join(chr(34) + name + chr(34) for name in columns)} FROM "{table}"'
            table_rows[table] = [dict(row) for row in connection.execute(sql)]
    finally:
        connection.close()

    joined_rows = [{f"{source}.{column}": value for column, value in row.items()}
                   for row in table_rows[source]]
    for join in template["joins"]:
        left_ref, right_ref = join["left"], join["right"]
        right_table = right_ref.split(".", 1)[0]
        join_index = right_ref.split(".", 1)[1]
        right_fields = columns_by_table[right_table]
        expanded = []
        for left_row in joined_rows:
            matched = False
            left_value = left_row.get(left_ref)
            if left_value is not None:
                for right_row in table_rows[right_table]:
                    if right_row.get(join_index) == left_value:
                        expanded.append({**left_row, **{
                            f"{right_table}.{column}": value for column, value in right_row.items()
                        }})
                        matched = True
            if not matched and join["type"] == "left":
                expanded.append({**left_row, **{f"{right_table}.{column}": None for column in right_fields}})
        joined_rows = expanded

    time_field = template["time_field"]
    value_field = template["value_field"]
    start, end = plan.start_date + "T00:00:00Z", plan.end_date + "T00:00:00Z"
    groups: dict[object, list[object]] = {}
    for source_row in joined_rows:
        if cancel_event is not None and cancel_event.is_set():
            from .runner import QueryCancelledError
            raise QueryCancelledError("分析已取消。")
        timestamp = source_row.get(time_field)
        if timestamp is None or not start <= str(timestamp) < end:
            continue
        accepted = True
        for item in template["filters"]:
            value = source_row.get(item["field"])
            if item["operator"] == "eq" and value != item["value"]:
                accepted = False
                break
            if item["operator"] == "in" and value not in item["value"]:
                accepted = False
                break
        if not accepted:
            continue
        if plan.region is not None and source_row.get(
                template["dimensions"]["region"].split(".", 1)[1]) != plan.region:
            continue
        group = source_row.get(dimension_field) if dimension_field else "全部"
        groups.setdefault(group, []).append(source_row.get(value_field))

    if not dimension_field and not groups:
        groups["全部"] = []
    aggregate = template["aggregation"]
    expected = {}
    for group, values in groups.items():
        present = [value for value in values if value is not None]
        if aggregate == "count":
            result = len(present)
        elif not present:
            result = None
        elif aggregate == "sum":
            result = sum(present)
        elif aggregate == "avg":
            result = sum(present) / len(present)
        elif aggregate == "min":
            result = min(present)
        else:
            result = max(present)
        expected[group] = result
    actual = {row.get("group_value"): row.get("amount_cents" if aggregate == "sum" else "value")
              for row in rows}
    groups_match = actual.keys() == expected.keys()
    values_match = groups_match and all(
        (actual[key] is None and expected[key] is None)
        or (actual[key] is not None and expected[key] is not None
            and abs(float(actual[key]) - float(expected[key])) <= 1e-9)
        for key in expected
    )
    return {"passed": groups_match and values_match, "method": "independent_python_declarative_aggregate",
            "checks": {"groups_match": groups_match, "aggregate_values_match": values_match}}


def verify_result(plan: QueryPlan, rows: list[dict], database_path, cancel_event: Event | None = None,
                  *, semantic_model: dict | None = None, backend_name: str = "sqlite",
                  reference_identity_verified: bool = False) -> dict:
    # psycopg returns PostgreSQL NUMERIC as Decimal; SQLite returns int/float.
    rows = [{key: float(value) if isinstance(value, Decimal) else value for key, value in row.items()}
            for row in rows]
    model = semantic_model or load_semantic_model()
    if plan.metric_id in model.get("query_templates", {}) and plan.metric_id not in METRICS:
        return _verify_declarative_aggregate(plan, rows, database_path, model, cancel_event,
                                             backend_name, reference_identity_verified)
    if plan.metric_id == "inventory_turnover":
        if cancel_event is not None and cancel_event.is_set():
            from .runner import QueryCancelledError

            raise QueryCancelledError("分析已取消。")
        control_rows = calculate_inventory_turnover(plan, database_path)
        actual = {row.get("group_value"): row for row in rows}
        expected = {row.get("group_value"): row for row in control_rows}
        groups_match = actual.keys() == expected.keys()
        values_match = groups_match and all(
            all(actual[key].get(field) == expected[key].get(field)
                if actual[key].get(field) is None or expected[key].get(field) is None
                else abs(actual[key][field] - expected[key][field]) <= 1e-9
                for field in ("numerator_cents", "denominator_cents", "value"))
            for key in actual
        )
        checks = {"groups_match": groups_match, "inventory_and_turnover_match": values_match}
        return {"passed": all(checks.values()), "method": "independent_python_inventory_ledger",
                "checks": checks, "control": control_rows}
    if plan.metric_id == "marketing_net_roi":
        if cancel_event is not None and cancel_event.is_set():
            from .runner import QueryCancelledError

            raise QueryCancelledError("分析已取消。")
        control_rows = calculate_marketing_net_roi(plan, database_path)
        actual = {row.get("group_value"): row for row in rows}
        expected = {row.get("group_value"): row for row in control_rows}
        checks = {"groups_match": actual.keys() == expected.keys()}
        if checks["groups_match"]:
            checks["amounts_match"] = all(
                abs((actual[key].get(field) or 0) - (expected[key].get(field) or 0)) <= 1e-7
                for key in actual for field in ("net_revenue_cents", "spend_cents")
            )
            checks["roi_matches"] = all(
                (actual[key].get("value") is None and expected[key].get("value") is None)
                or (actual[key].get("value") is not None and expected[key].get("value") is not None
                    and abs(actual[key]["value"] - expected[key]["value"]) <= 1e-9)
                for key in actual
            )
        return {"passed": all(checks.values()), "method": "independent_python_marketing_roi",
                "checks": checks, "control": control_rows}

    control_rows, _ = execute_readonly(database_path, compile_verification_query(plan), cancel_event)
    if not control_rows:
        empty_match = not rows
        return {"passed": empty_match, "method": "independent_empty_group_set",
                "checks": {"empty_results_match": empty_match}}

    if plan.dimension is not None and plan.metric_id != "approved_refund_campaign_attribution":
        actual = {row.get("group_value"): row for row in rows}
        expected = {row.get("group_value"): row for row in control_rows}
        checks = {"groups_match": actual.keys() == expected.keys()}
        if checks["groups_match"]:
            if plan.metric_id == "approved_refund_amount_contribution":
                total = sum(row.get("numerator_cents") or 0 for row in control_rows)
                checks["group_values_match"] = all(
                    actual[key].get("numerator_cents") == expected[key].get("numerator_cents")
                    and actual[key].get("denominator_cents") == total
                    and (total == 0 and actual[key].get("value") is None
                         or total != 0 and abs(actual[key].get("value") - expected[key].get("numerator_cents") / total) <= 1e-9)
                    for key in actual
                )
                passed = all(checks.values())
                return {"passed": passed, "method": "independent_grouped_aggregation", "checks": checks, "control": control_rows}
            fields = {
                "approved_refund_order_rate": ("numerator", "denominator", "value"),
                "approved_refund_amount_rate": ("numerator_cents", "denominator_cents", "value"),
                "approved_refund_amount_contribution": ("numerator_cents", "denominator_cents", "value"),
                "approved_refund_amount": ("amount_cents",),
                "approved_refund_order_counts": ("paid_orders", "refunded_orders"),
                "approved_refund_cohort_summary": ("numerator_cents", "refunded_orders", "paid_orders"),
                "approved_refund_event_amount": ("amount_cents",),
                "refund_amount_by_status": ("amount_cents",),
            }.get(plan.metric_id, ())
            checks["group_values_match"] = bool(fields) and all(
                (actual[key].get(field) == expected[key].get(field)
                 or field == "value" and actual[key].get(field) is not None and expected[key].get(field) is not None
                 and abs(actual[key][field] - expected[key][field]) <= 1e-9)
                for key in actual for field in fields
            )
        passed = all(checks.values())
        return {"passed": passed, "method": "independent_grouped_aggregation", "checks": checks, "control": control_rows}

    if plan.metric_id == "approved_refund_campaign_attribution":
        actual = {row["group_value"]: row.get("numerator_cents") for row in rows}
        expected = {row["group_value"]: row.get("numerator_cents") for row in control_rows}
        passed = actual.keys() == expected.keys() and all(abs((actual[key] or 0) - (expected[key] or 0)) < 1e-7 for key in actual)
        denominator = control_rows[0].get("denominator_cents") or 0
        ratios_sum = sum(row.get("value") or 0 for row in rows)
        passed = passed and abs(sum(actual.values()) - denominator) < 1e-7 and (denominator == 0 or abs(ratios_sum - 1.0) < 1e-9)
        return {"passed": passed, "method": "independent_weighted_campaign_aggregation",
                "checks": {"campaign_amounts_match": actual.keys() == expected.keys() and all(abs((actual[key] or 0) - (expected[key] or 0)) < 1e-7 for key in actual),
                           "attributed_total_matches": abs(sum(actual.values()) - denominator) < 1e-7,
                           "contribution_sums_to_one": denominator == 0 or abs(ratios_sum - 1.0) < 1e-9},
                "control": control_rows}

    if plan.metric_id == "refund_amount_by_status" or (
        plan.metric_id == "approved_refund_order_rate" and len(plan.periods) > 1
    ):
        key_fields = (
            ("group_value", "amount_cents") if plan.metric_id == "refund_amount_by_status"
            else ("group_value", "numerator", "denominator", "value")
        )
        actual = {row["group_value"]: tuple(row.get(key) for key in key_fields[1:]) for row in rows}
        expected = {row["group_value"]: tuple(row.get(key) for key in key_fields[1:]) for row in control_rows}
        passed = actual.keys() == expected.keys()
        if passed:
            for key in actual:
                left, right = actual[key], expected[key]
                if len(left) == 1:
                    passed = passed and left == right
                else:
                    passed = passed and left[:2] == right[:2]
                    passed = passed and (
                        left[2] is None and right[2] is None
                        or left[2] is not None and right[2] is not None and abs(left[2] - right[2]) <= 1e-9
                    )
        return {"passed": passed, "method": "independent_group_comparison", "checks": {"groups_match": passed}, "control": control_rows}

    control = control_rows[0]
    if plan.metric_id in ("approved_refund_amount", "approved_refund_event_amount"):
        actual_amount = sum(row.get("amount_cents") or 0 for row in rows)
        expected_amount = control.get("amount_cents") or 0
        passed = actual_amount == expected_amount
        return {"passed": passed, "method": "independent_scalar_sum", "checks": {"amount_matches": passed}, "control": control}

    if plan.metric_id == "approved_refund_order_counts":
        fields = ("paid_orders", "refunded_orders")
        passed = all(rows and rows[0].get(field) == control.get(field) for field in fields)
        return {"passed": passed, "method": "independent_exists_counts", "checks": {field: rows and rows[0].get(field) == control.get(field) for field in fields}, "control": control}

    if plan.metric_id == "approved_refund_cohort_summary":
        fields = ("numerator_cents", "refunded_orders", "paid_orders")
        passed = all(rows and rows[0].get(field) == control.get(field) for field in fields)
        return {"passed": passed, "method": "independent_cohort_aggregation", "checks": {field: rows and rows[0].get(field) == control.get(field) for field in fields}, "control": control}

    numerator_key = "numerator" if plan.metric_id == "approved_refund_order_rate" else "numerator_cents"
    denominator_key = "denominator" if plan.metric_id == "approved_refund_order_rate" else "denominator_cents"
    grouped_numerator = sum((row.get(numerator_key) or 0) for row in rows)
    grouped_denominator = sum((row.get(denominator_key) or 0) for row in rows)
    control_numerator = control.get(numerator_key) or 0
    control_denominator = control.get(denominator_key) or 0
    denominator_match = (
        all((row.get(denominator_key) or 0) == control_denominator for row in rows)
        if plan.metric_id == "approved_refund_amount_contribution"
        else grouped_denominator == control_denominator
    )
    totals_match = grouped_numerator == control_numerator and denominator_match
    values_match = True
    if plan.metric_id == "approved_refund_amount_contribution" and control_denominator:
        values = [row.get("value") for row in rows]
        values_match = all(value is not None for value in values) and abs(sum(values) - 1.0) <= 1e-9
    elif plan.metric_id != "approved_refund_amount_contribution" and control_denominator:
        calculated = grouped_numerator / grouped_denominator
        expected = control.get("value")
        values_match = expected is not None and abs(calculated - expected) <= 1e-9
    return {
        "passed": totals_match and values_match,
        "method": "independent_scalar_aggregation",
        "checks": {
            "numerator_total_matches": grouped_numerator == control_numerator,
            "denominator_total_matches": denominator_match,
            "ratio_or_contribution_matches": values_match,
        },
        "control": control,
    }
