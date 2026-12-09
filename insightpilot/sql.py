"""Compile validated plans into parameterized, read-only SQL templates."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from .planner import QueryPlan
from .semantic_model import REVIEWED_QUERY_TEMPLATES, load_semantic_model, validate_semantic_model
from .sql_policy import validate_sql


@dataclass(frozen=True)
class CompiledQuery:
    sql: str
    params: tuple[str, ...]
    vm_step_budget: int | None = None
    max_ast_nodes: int = 500


DIMENSIONS = {
    None: ("'全部'", None),
    "category": ("p.category", "category"),
    "channel": ("o.channel", "channel"),
    "region": ("o.region", "region"),
    "month_utc": ("substr(o.ordered_at, 1, 7)", "month_utc"),
}


def compile_query(plan: QueryPlan, *, semantic_model: dict | None = None) -> CompiledQuery:
    model = semantic_model if semantic_model is not None else load_semantic_model()
    template = model.get("query_templates", {}).get(plan.metric_id)
    if isinstance(template, dict):
        if template.get("kind") == "aggregate":
            return _compile_declarative_query(plan, template, model)
        if template.get("kind") == "reviewed_sql":
            return _compile_reviewed_sql_query(plan, template, model)
        raise ValueError("Unsupported semantic query template kind")
    template_id = template
    if template_id not in REVIEWED_QUERY_TEMPLATES:
        raise ValueError(f"No reviewed SQL template for metric: {plan.metric_id}")
    plan = replace(plan, metric_id=template_id)
    if plan.metric_id == "approved_refund_campaign_attribution":
        if plan.dimension not in (None, "campaign"):
            raise ValueError("Campaign attribution only supports campaign grouping")
        filters = ["o.status = 'paid'", "o.ordered_at >= ?", "o.ordered_at < ?"]
        params = [plan.start_date + "T00:00:00Z", plan.end_date + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region = ?")
            params.append(plan.region)
        sql = f"""WITH eligible_orders AS MATERIALIZED (
    SELECT o.order_id FROM orders o WHERE {' AND '.join(filters)}
), refunds_by_order AS (
    SELECT r.order_id, SUM(r.amount_cents) AS refund_cents
    FROM eligible_orders e JOIN refunds r ON r.order_id=e.order_id
    WHERE r.status='approved'
    GROUP BY r.order_id
), attributed_refunds AS (
    SELECT r.order_id, r.refund_cents,
           CASE WHEN a.campaign_id IS NULL THEN '未归因' ELSE c.campaign_name END AS group_value,
           CASE WHEN a.campaign_id IS NULL THEN 1.0 ELSE a.weight END AS attribution_weight
    FROM refunds_by_order r
    LEFT JOIN campaign_attributions a ON a.order_id=r.order_id
    LEFT JOIN campaigns c ON c.campaign_id=a.campaign_id
), campaign_totals AS (
    SELECT group_value, SUM(refund_cents*attribution_weight) AS numerator_cents
    FROM attributed_refunds GROUP BY group_value
), campaign_keys AS (
    SELECT c.campaign_name AS group_value
    FROM eligible_orders e JOIN campaign_attributions a ON a.order_id=e.order_id
    JOIN campaigns c ON c.campaign_id=a.campaign_id
    UNION SELECT '未归因' FROM eligible_orders e
    WHERE NOT EXISTS (SELECT 1 FROM campaign_attributions a WHERE a.order_id=e.order_id)
), totals AS (
    SELECT k.group_value, COALESCE(t.numerator_cents,0) AS numerator_cents
    FROM campaign_keys k LEFT JOIN campaign_totals t ON t.group_value=k.group_value
)
SELECT group_value, numerator_cents, SUM(numerator_cents) OVER () AS denominator_cents,
       1.0*numerator_cents/NULLIF(SUM(numerator_cents) OVER (),0) AS value
FROM totals ORDER BY group_value LIMIT 100"""
        return CompiledQuery(sql, tuple(params), vm_step_budget=1_000_000)

    if plan.metric_id == "refund_amount_by_status":
        start, end = plan.periods[0] if plan.periods else (plan.start_date, plan.end_date)
        filters = ["r.refunded_at >= ?", "r.refunded_at < ?", "o.status = 'paid'"]
        params = [start + "T00:00:00Z", end + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region = ?")
            params.append(plan.region)
        sql = f"""SELECT r.status AS group_value, SUM(r.amount_cents) AS amount_cents
FROM refunds r JOIN orders o ON o.order_id = r.order_id
WHERE {' AND '.join(filters)}
GROUP BY r.status
ORDER BY r.status
LIMIT 100"""
        return CompiledQuery(sql, tuple(params))

    if plan.metric_id == "approved_refund_order_rate" and len(plan.periods) > 1:
        if len(plan.periods) != 2 or plan.dimension is not None:
            raise ValueError("Period comparison supports exactly two periods without a dimension")
        values = []
        params = []
        for index, (start, end) in enumerate(plan.periods, start=1):
            values.append("(?, ?, ?)")
            params.extend([f"period_{index}", start + "T00:00:00Z", end + "T00:00:00Z"])
        region_filter = " AND o.region = ?" if plan.region else ""
        if plan.region:
            params.append(plan.region)
        sql = f"""WITH periods(period_label, start_at, end_at) AS (VALUES {', '.join(values)}),
eligible_orders AS (
    SELECT o.order_id, p.period_label AS group_value
    FROM orders o JOIN periods p ON o.ordered_at >= p.start_at AND o.ordered_at < p.end_at
    WHERE o.status = 'paid'{region_filter}
), approved_refunds AS (
    SELECT order_id FROM refunds WHERE status = 'approved' GROUP BY order_id
)
SELECT b.group_value, COUNT(r.order_id) AS numerator, COUNT(*) AS denominator,
       1.0 * COUNT(r.order_id) / NULLIF(COUNT(*), 0) AS value
FROM eligible_orders b LEFT JOIN approved_refunds r ON r.order_id = b.order_id
GROUP BY b.group_value ORDER BY b.group_value LIMIT 100"""
        return CompiledQuery(sql, tuple(params))

    if plan.dimension not in DIMENSIONS:
        raise ValueError("Unsupported dimension")
    dim_expr, dim_alias = DIMENSIONS[plan.dimension]
    selected_dim = f", {dim_expr} AS group_value" if dim_alias else ", '全部' AS group_value"
    grouped = "GROUP BY group_value" if dim_alias else ""
    order_by = "ORDER BY group_value" if dim_alias else ""
    filters = ["o.status = 'paid'", "o.ordered_at >= ?", "o.ordered_at < ?"]
    params = [plan.start_date + "T00:00:00Z", plan.end_date + "T00:00:00Z"]
    if plan.region:
        filters.append("o.region = ?")
        params.append(plan.region)
    join_product = " LEFT JOIN products p ON p.product_id = o.product_id" if dim_alias == "category" else ""
    group_select = "group_value, " if dim_alias else ""
    filter_sql = " AND ".join(filters)

    if plan.metric_id in ("approved_refund_order_rate", "approved_refund_order_counts"):
        if plan.metric_id == "approved_refund_order_counts":
            select_values = "COUNT(*) AS paid_orders, COUNT(r.order_id) AS refunded_orders"
        else:
            select_values = (
                "COUNT(r.order_id) AS numerator, "
                "COUNT(*) AS denominator, "
                "1.0 * COUNT(r.order_id) / NULLIF(COUNT(*), 0) AS value"
            )
    elif plan.metric_id == "approved_refund_cohort_summary":
        select_values = (
            "SUM(COALESCE(r.refund_cents, 0)) AS numerator_cents, "
            "COUNT(r.order_id) AS refunded_orders, COUNT(*) AS paid_orders"
        )
    elif plan.metric_id == "approved_refund_amount":
        select_values = "SUM(COALESCE(r.refund_cents, 0)) AS amount_cents"
    elif plan.metric_id == "approved_refund_amount_rate":
        select_values = (
            "SUM(COALESCE(r.refund_cents, 0)) AS numerator_cents, "
            "SUM(b.paid_amount_cents) AS denominator_cents, "
            "1.0 * SUM(COALESCE(r.refund_cents, 0)) / NULLIF(SUM(b.paid_amount_cents), 0) AS value"
        )
    elif plan.metric_id == "approved_refund_amount_contribution":
        select_values = (
            "SUM(COALESCE(r.refund_cents, 0)) AS numerator_cents, "
            "(SELECT SUM(COALESCE(r2.refund_cents, 0)) FROM eligible_orders b2 "
            "LEFT JOIN approved_refunds r2 ON r2.order_id = b2.order_id) AS denominator_cents, "
            "1.0 * SUM(COALESCE(r.refund_cents, 0)) / NULLIF((SELECT SUM(COALESCE(r2.refund_cents, 0)) "
            "FROM eligible_orders b2 LEFT JOIN approved_refunds r2 ON r2.order_id = b2.order_id), 0) AS value"
        )
    else:
        raise ValueError("Unsupported S1 metric")

    sql = f"""WITH eligible_orders AS (
    SELECT o.order_id, o.paid_amount_cents{selected_dim}
    FROM orders o{join_product}
    WHERE {filter_sql}
), approved_refunds AS (
    SELECT r.order_id, SUM(r.amount_cents) AS refund_cents
    FROM eligible_orders e JOIN refunds r ON r.order_id = e.order_id
    WHERE r.status = 'approved'
    GROUP BY r.order_id
), base AS (
    SELECT b.order_id, b.paid_amount_cents, b.group_value
    FROM eligible_orders b
)
SELECT {group_select}{select_values}
FROM base b
LEFT JOIN approved_refunds r ON r.order_id = b.order_id
{grouped}
{order_by}
LIMIT 100"""
    return CompiledQuery(sql, tuple(params))


def _compile_reviewed_sql_query(plan: QueryPlan, template: dict, model: dict) -> CompiledQuery:
    """Bind a checked-in read-only SQL variant using only validated plan values."""
    validate_semantic_model(model)
    if len(plan.periods) > 1 or plan.periods and plan.periods[0] != (plan.start_date, plan.end_date):
        raise ValueError("Reviewed SQL templates support one plan date range")
    if plan.region is not None and not template["allow_region"]:
        raise ValueError("Region filtering is not supported by reviewed SQL template")
    selector = plan.dimension or "all"
    if selector not in template["variants"]:
        raise ValueError("Dimension is not supported by reviewed SQL template")

    zone = ZoneInfo(template["date_timezone"])

    def boundary(value: str) -> str:
        local = datetime.combine(datetime.fromisoformat(value).date(), time.min, tzinfo=zone)
        return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    values = {
        "start_boundary_utc": boundary(plan.start_date),
        "end_boundary_utc": boundary(plan.end_date),
    }
    params = tuple(values[name] for name in template["bindings"])
    sql = template["variants"][selector]
    validate_sql(sql, max_ast_nodes=600)
    if sql.count("?") != len(params):
        raise ValueError("Reviewed SQL placeholder count differs from bindings")
    return CompiledQuery(sql, params, max_ast_nodes=600)


def _compile_declarative_query(plan: QueryPlan, template: dict, model: dict) -> CompiledQuery:
    """Compile restricted aggregate AST. Identifiers come only from the validated model."""
    if len(plan.periods) > 1:
        raise ValueError("Declarative query templates do not support period comparisons")
    if plan.periods and plan.periods[0] != (plan.start_date, plan.end_date):
        raise ValueError("Declarative query period does not match plan date range")
    metric = next((item for item in model["metrics"] if item["metric_id"] == plan.metric_id), None)
    if metric is None:
        raise ValueError(f"Unknown semantic metric: {plan.metric_id}")
    approved_joins = {
        (item["left"], item["right"], item["type"]) for item in model["allowed_joins"]
    }
    from .semantic_model import _validate_declarative_template

    _validate_declarative_template(template, metric, model, approved_joins)
    source = template["source_table"]
    aliases = {source: "t0"}
    from_sql = f'FROM "{source}" t0'
    joins_sql = []
    join_params: list[object] = []
    for index, join in enumerate(template["joins"], start=1):
        table = join["right"].split(".", 1)[0]
        alias = f"t{index}"
        left_table, left_column = join["left"].split(".", 1)
        _, right_column = join["right"].split(".", 1)
        aliases[table] = alias
        join_keyword = "LEFT JOIN" if join["type"] == "left" else "JOIN"
        on_clause = f'{aliases[left_table]}."{left_column}" = {alias}."{right_column}"'
        for item in template.get("join_filters", []):
            if item["join_index"] == index - 1:
                _, column = item["field"].split(".", 1)
                on_clause += f' AND {alias}."{column}" = ?'
                join_params.append(item["value"])
        joins_sql.append(f'{join_keyword} "{table}" {alias} ON {on_clause}')

    def sql_field(reference: str) -> str:
        table, column = reference.split(".", 1)
        return f'{aliases[table]}."{column}"'

    aggregate_specs = template.get("aggregates")
    aggregate_expressions: dict[str, str] = {}
    if aggregate_specs:
        aggregate_select = []
        for item in aggregate_specs:
            value_expression = sql_field(item["field"])
            if "weight_field" in item:
                value_expression = (
                    f'COALESCE({value_expression}, 0) * '
                    f'COALESCE({sql_field(item["weight_field"])}, {item["null_weight"]})'
                )
            expression = f'{item["aggregation"].upper()}('
            if item.get("distinct", False):
                expression += "DISTINCT "
            expression += f'{value_expression})'
            if "empty_value" in template and item["aggregation"] != "count":
                expression = f'COALESCE({expression}, {template["empty_value"]})'
            aggregate_expressions[item["alias"]] = expression
            aggregate_select.append(f'{expression} AS "{item["alias"]}"')
    else:
        aggregate = template["aggregation"].upper()
        value_expr = f'{aggregate}({sql_field(template["value_field"])})'
        if "empty_value" in template:
            value_expr = f'COALESCE({value_expr}, {template["empty_value"]})'
        result_column = "amount_cents" if template["aggregation"] == "sum" else "value"
        aggregate_select = [f'{value_expr} AS {result_column}']
    dimension_field = template["dimensions"].get(plan.dimension) if plan.dimension is not None else None
    if plan.dimension is not None and dimension_field is None:
        raise ValueError("Dimension is not supported by declarative query template")
    group_expr = sql_field(dimension_field) if dimension_field else None
    if group_expr and plan.dimension in template.get("dimension_defaults", {}):
        default = template["dimension_defaults"][plan.dimension].replace("'", "''")
        group_expr = f"COALESCE({group_expr}, '{default}')"
    expression = model["dimensions"].get(plan.dimension, {}).get("expression") if plan.dimension else None
    if group_expr and expression == "utc_day":
        group_expr = f"substr({group_expr}, 1, 10)"
    elif group_expr and expression == "utc_month":
        group_expr = f"substr({group_expr}, 1, 7)"
    select_expr = f"{group_expr} AS group_value" if group_expr else "'全部' AS group_value"
    predicates = [f"{sql_field(template['time_field'])} >= ?", f"{sql_field(template['time_field'])} < ?"]
    params: list[object] = [
        *join_params, plan.start_date + "T00:00:00Z", plan.end_date + "T00:00:00Z",
    ]
    for item in template["filters"]:
        field = sql_field(item["field"])
        if item["operator"] == "eq":
            predicates.append(f"{field} = ?")
            params.append(item["value"])
        elif item["operator"] == "in":
            values = item["value"]
            predicates.append(f"{field} IN ({', '.join('?' for _ in values)})")
            params.extend(values)
    if plan.region is not None:
        region_field = template.get("region_field") or template["dimensions"].get("region")
        if region_field is None:
            raise ValueError("Region filter is not supported by declarative query template")
        predicates.append(f"{sql_field(region_field)} = ?")
        params.append(plan.region)
    group_clause = f" GROUP BY {group_expr}" if group_expr else ""
    derived_select = []
    for item in template.get("derived", []):
        numerator = aggregate_expressions[item["numerator"]]
        if item["operation"] == "share":
            expression = f"1.0 * {numerator} / NULLIF(SUM({numerator}) OVER (), 0)"
        elif item["operation"] == "total":
            expression = f"SUM({numerator}) OVER ()"
        else:
            expression = (f'1.0 * {numerator} / '
                          f'NULLIF({aggregate_expressions[item["denominator"]]}, 0)')
        derived_select.append(f'{expression} AS "{item["alias"]}"')
    if template.get("grain_field"):
        grain_expr = sql_field(template["grain_field"])
        grain_group_fields = [group_expr or "'全部'", grain_expr]
        inner_sql = (
            f"SELECT {select_expr}, {', '.join(aggregate_select)} {from_sql} "
            + " ".join(joins_sql)
            + f" WHERE {' AND '.join(predicates)} GROUP BY {', '.join(grain_group_fields)}"
        )
        outer_aggregates = [
            f'SUM(grain_rows."{item["alias"]}") AS "{item["alias"]}"'
            for item in aggregate_specs
        ]
        outer_derived = [
            f'1.0 * SUM(grain_rows."{item["numerator"]}") / '
            f'NULLIF(SUM(grain_rows."{item["denominator"]}"), 0) AS "{item["alias"]}"'
            for item in template.get("derived", [])
        ]
        outer_group_value = "grain_rows.group_value" if group_expr else "'全部' AS group_value"
        outer_group_clause = " GROUP BY grain_rows.group_value" if group_expr else ""
        base_sql = (
            f"SELECT {outer_group_value}, {', '.join([*outer_aggregates, *outer_derived])} "
            f"FROM ({inner_sql}) grain_rows{outer_group_clause}"
        )
    else:
        base_sql = (
            f"SELECT {', '.join([select_expr, *aggregate_select, *derived_select])} {from_sql} "
            + " ".join(joins_sql)
            + f" WHERE {' AND '.join(predicates)}{group_clause}"
        )
    sql = f"{base_sql} ORDER BY group_value LIMIT 100"
    validate_sql(sql)
    return CompiledQuery(sql, tuple(params), vm_step_budget=template.get("vm_step_budget"))
