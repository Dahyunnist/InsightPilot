"""Opt-in PostgreSQL adapter for one full, bounded order-rate reconciliation."""
from datetime import date
from math import isclose

from sqlglot import transpile

from .dialogue import ORDER
from .metrics import METRICS
from .runner import QueryExecutionError
from .sql import compile_query
from .sql_policy import validate_sql


def verify_order_rate(engine, plan, actor):
    metric = METRICS[ORDER]
    if (not actor.tenant.strip() or not actor.owner or not set(metric.access_scopes) <= set(actor.scopes)
            or actor.region or plan.region or plan.dimension or plan.periods or plan.metric_id != ORDER
            or plan.metric_version != metric.definition_version or plan.start_date < metric.effective_from
            or date.fromisoformat(plan.start_date) >= date.fromisoformat(plan.end_date)):
        raise PermissionError("Unsupported snapshot scope")
    query = compile_query(plan)
    validate_sql(query.sql)
    statement = transpile(query.sql, read="sqlite", write="postgres")[0]
    pool = engine._connection_pool()
    with pool.connection() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL ROLE insightpilot_reader")
        db.execute("SET LOCAL statement_timeout = '2s'")
        db.execute("SELECT set_config('app.tenant_id', %s, true)", (actor.tenant,))
        db.execute("SET LOCAL search_path = pg_catalog, public")
        engine._validate_schema_once(db, pool)
        version = db.execute("SELECT value FROM data_meta WHERE key='data_version'").fetchone()
        if not version or version[0] not in metric.required_data_versions:
            raise QueryExecutionError("Unsupported snapshot data version")
        result = db.execute(statement, query.params).fetchmany(2)
        # Deliberately no aggregate or status predicates. Deduplicate split refunds in Python.
        source = db.execute(
            "SELECT o.order_id, o.status, r.status FROM orders o LEFT JOIN refunds r "
            "ON o.order_id=r.order_id WHERE o.ordered_at >= %s AND o.ordered_at < %s LIMIT 5001",
            (plan.start_date+"T00:00:00Z", plan.end_date+"T00:00:00Z")).fetchmany(5001)
        if len(source) > 5000:
            return {"verification": "unverified", "reason": "source_limit"}
        paid = {k for k, status, _ in source if status == "paid"}
        refunded = {k for k, status, refund in source if status == "paid" and refund == "approved"}
        expected = len(refunded)/len(paid) if paid else None
        if len(result) == 1:
            group, n, d, value = result[0]
            if group != "全部":
                return {"verification": "failed", "reason": "unexpected_group"}
            if (n, d) == (len(refunded), len(paid)) and (
                    value is expected is None or value is not None and expected is not None
                    and isclose(float(value), expected, rel_tol=1e-12)):
                return {"verification": "passed", "value": expected}
        return {"verification": "failed", "reason": "independent_mismatch"}
