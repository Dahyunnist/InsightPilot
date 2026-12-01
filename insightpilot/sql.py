"""Compile validated plans into parameterized, read-only SQL templates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from .planner import QueryPlan


@dataclass(frozen=True)
class CompiledQuery:
    sql: str
    params: tuple[str, ...]


DIMENSIONS = {
    None: ("'全部'", None),
    "category": ("p.category", "category"),
    "channel": ("o.channel", "channel"),
    "region": ("o.region", "region"),
    "month_utc": ("substr(o.ordered_at, 1, 7)", "month_utc"),
}


def compile_query(plan: QueryPlan) -> CompiledQuery:
    if plan.metric_id == "inventory_turnover":
        if (plan.dimension not in (None, "inventory_category") or plan.region is not None
                or len(plan.periods) > 1
                or plan.periods and plan.periods[0] != (plan.start_date, plan.end_date)):
            raise ValueError("Inventory turnover supports one local date range and optional category grouping")
        local_tz = ZoneInfo("Asia/Shanghai")
        start_local = datetime.combine(datetime.fromisoformat(plan.start_date).date(), time.min, tzinfo=local_tz)
        end_local = datetime.combine(datetime.fromisoformat(plan.end_date).date(), time.min, tzinfo=local_tz)
        start_utc = start_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_utc = end_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        dim = plan.dimension == "inventory_category"
        inventory_select = "i.category AS group_value, " if dim else "'全部' AS group_value, "
        cogs_group = "e.category" if dim else "group_value"
        cogs_select = "e.category AS group_value, " if dim else "'全部' AS group_value, "
        daily_group = "group_value, local_day" if dim else "local_day"
        sql = f"""WITH daily_inventory AS (
    SELECT {inventory_select}i.local_date AS local_day,
           SUM(i.inventory_value_cents) AS inventory_value_cents
    FROM inventory_daily_snapshots i
    WHERE i.snapshot_at >= ? AND i.snapshot_at < ?
    GROUP BY {daily_group}
), average_inventory AS (
    SELECT group_value, AVG(inventory_value_cents) AS denominator_cents
    FROM daily_inventory GROUP BY group_value
), period_cogs AS (
    SELECT {cogs_select}SUM(e.cogs_cents) AS numerator_cents
    FROM inventory_cogs_events e
    WHERE e.sold_at >= ? AND e.sold_at < ?
    GROUP BY {cogs_group}
), groups AS (
    SELECT group_value FROM average_inventory
    UNION SELECT group_value FROM period_cogs
)
SELECT g.group_value, COALESCE(c.numerator_cents, 0) AS numerator_cents,
       a.denominator_cents,
       1.0 * COALESCE(c.numerator_cents, 0) / NULLIF(a.denominator_cents, 0) AS value
FROM groups g
LEFT JOIN average_inventory a ON a.group_value = g.group_value
LEFT JOIN period_cogs c ON c.group_value = g.group_value
ORDER BY g.group_value LIMIT 100"""
        return CompiledQuery(sql, (start_utc, end_utc, start_utc, end_utc))

    if plan.metric_id == "marketing_net_roi":
        if plan.dimension not in (None, "campaign") or plan.region is not None:
            raise ValueError("Marketing net ROI only supports campaign grouping")
        filters = ["o.status = 'paid'", "o.ordered_at >= ?", "o.ordered_at < ?"]
        params = [plan.start_date + "T00:00:00Z", plan.end_date + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region = ?")
            params.append(plan.region)
        sql = f"""WITH eligible_orders AS (
    SELECT o.order_id, o.paid_amount_cents
    FROM orders o WHERE {' AND '.join(filters)}
), valid_refunds AS (
    SELECT r.refund_id, r.order_id, r.amount_cents
    FROM refunds r CROSS JOIN data_meta m
    WHERE r.status = 'approved' AND m.key = 'snapshot_at'
      AND r.refunded_at < m.value AND r.recorded_at <= m.value
), refund_reversals_by_refund AS (
    SELECT rv.refund_id, SUM(rv.amount_cents) AS reversed_cents
    FROM refund_reversals rv CROSS JOIN data_meta m
    WHERE m.key = 'snapshot_at' AND rv.recorded_at <= m.value
    GROUP BY rv.refund_id
), net_refunds AS (
    SELECT r.order_id, SUM(r.amount_cents - COALESCE(rv.reversed_cents, 0)) AS refund_cents
    FROM valid_refunds r LEFT JOIN refund_reversals_by_refund rv ON rv.refund_id = r.refund_id
    GROUP BY r.order_id
), touch_revenue AS (
    SELECT COALESCE(c.campaign_name, '未归因') AS group_value,
           SUM((o.paid_amount_cents - COALESCE(r.refund_cents, 0)) *
               CASE WHEN a.campaign_id IS NULL THEN 1.0 ELSE a.weight END) AS net_revenue_cents
    FROM eligible_orders o
    LEFT JOIN net_refunds r ON r.order_id = o.order_id
    LEFT JOIN campaign_attributions a ON a.order_id = o.order_id
    LEFT JOIN campaigns c ON c.campaign_id = a.campaign_id
    GROUP BY COALESCE(c.campaign_name, '未归因')
), spend_ranked AS (
    SELECT s.business_event_id, s.revision, s.recorded_at, s.event_id, s.spend_cents,
           s.event_status, s.campaign_id, ROW_NUMBER() OVER (
        PARTITION BY s.business_event_id ORDER BY s.revision DESC, s.recorded_at DESC, s.event_id DESC
    ) AS revision_rank
    FROM campaign_spend_events s CROSS JOIN data_meta m
    WHERE m.key = 'snapshot_at' AND s.spent_at >= ? AND s.spent_at < ? AND s.recorded_at <= m.value
), valid_spend AS (
    SELECT s.campaign_id, s.spend_cents
    FROM spend_ranked s WHERE s.revision_rank = 1 AND s.event_status = 'active'
), spend_totals AS (
    SELECT c.campaign_name AS group_value, SUM(s.spend_cents) AS spend_cents
    FROM valid_spend s JOIN campaigns c ON c.campaign_id = s.campaign_id
    GROUP BY c.campaign_name
), campaign_keys AS (
    SELECT group_value FROM touch_revenue UNION SELECT group_value FROM spend_totals
), combined AS (
    SELECT k.group_value, COALESCE(r.net_revenue_cents, 0) AS net_revenue_cents,
           COALESCE(s.spend_cents, 0) AS spend_cents
    FROM campaign_keys k
    LEFT JOIN touch_revenue r ON r.group_value = k.group_value
    LEFT JOIN spend_totals s ON s.group_value = k.group_value
)
{("SELECT group_value, net_revenue_cents, spend_cents, "
  "(net_revenue_cents - spend_cents) * 1.0 / NULLIF(spend_cents, 0) AS value "
  "FROM combined ORDER BY group_value LIMIT 100") if plan.dimension == "campaign" else
 ("SELECT '全部' AS group_value, SUM(net_revenue_cents) AS net_revenue_cents, "
  "SUM(spend_cents) AS spend_cents, "
  "(SUM(net_revenue_cents) - SUM(spend_cents)) * 1.0 / NULLIF(SUM(spend_cents), 0) AS value "
  "FROM combined LIMIT 1")}"""
        params.extend([plan.start_date + "T00:00:00Z", plan.end_date + "T00:00:00Z"])
        return CompiledQuery(sql, tuple(params))

    if plan.metric_id == "approved_refund_campaign_attribution":
        if plan.dimension not in (None, "campaign"):
            raise ValueError("Campaign attribution only supports campaign grouping")
        filters = ["o.status = 'paid'", "o.ordered_at >= ?", "o.ordered_at < ?"]
        params = [plan.start_date + "T00:00:00Z", plan.end_date + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region = ?")
            params.append(plan.region)
        sql = f"""WITH eligible_orders AS MATERIALIZED (
    SELECT o.order_id
    FROM orders o WHERE {' AND '.join(filters)}
), approved_refunds AS (
    SELECT r.order_id, SUM(r.amount_cents) AS refund_cents
    FROM eligible_orders e CROSS JOIN refunds r ON r.order_id=e.order_id
    WHERE r.status='approved' GROUP BY r.order_id
), base AS (
    SELECT e.order_id, COALESCE(r.refund_cents,0) AS refund_cents
    FROM eligible_orders e LEFT JOIN approved_refunds r ON r.order_id=e.order_id
), attributed_refunds AS (
    SELECT b.order_id, b.refund_cents,
           CASE WHEN a.campaign_id IS NULL THEN '未归因' ELSE c.campaign_name END AS group_value,
           CASE WHEN a.campaign_id IS NULL THEN 1.0 ELSE a.weight END AS attribution_weight
    FROM base b
    LEFT JOIN campaign_attributions a ON a.order_id=b.order_id
    LEFT JOIN campaigns c ON c.campaign_id=a.campaign_id
), campaign_totals AS (
    SELECT group_value, SUM(refund_cents*attribution_weight) AS numerator_cents
    FROM attributed_refunds GROUP BY group_value
)
SELECT group_value, numerator_cents, SUM(numerator_cents) OVER () AS denominator_cents,
       1.0*numerator_cents/NULLIF(SUM(numerator_cents) OVER (),0) AS value
FROM campaign_totals ORDER BY group_value LIMIT 100"""
        return CompiledQuery(sql, tuple(params))

    if plan.metric_id == "approved_refund_event_amount":
        start, end = plan.periods[0] if plan.periods else (plan.start_date, plan.end_date)
        filters = ["r.status = 'approved'", "r.refunded_at >= ?", "r.refunded_at < ?", "o.status = 'paid'"]
        params = [start + "T00:00:00Z", end + "T00:00:00Z"]
        if plan.region:
            filters.append("o.region = ?")
            params.append(plan.region)
        if plan.dimension not in (None, "refund_day_utc"):
            raise ValueError("Event amount only supports UTC refund-day grouping")
        group_expr = "substr(r.refunded_at, 1, 10)" if plan.dimension == "refund_day_utc" else "'全部'"
        group_select = "group_value, " if plan.dimension else ""
        grouped = "GROUP BY group_value" if plan.dimension else ""
        order_by = "ORDER BY group_value" if plan.dimension else ""
        sql = f"""SELECT {group_select}SUM(r.amount_cents) AS amount_cents
FROM refunds r JOIN orders o ON o.order_id = r.order_id
WHERE {' AND '.join(filters)}
{grouped}
{order_by}
LIMIT 100"""
        if plan.dimension:
            sql = sql.replace("SELECT group_value,", f"SELECT {group_expr} AS group_value,")
        return CompiledQuery(sql, tuple(params))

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
    FROM eligible_orders e CROSS JOIN refunds r ON r.order_id = e.order_id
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
