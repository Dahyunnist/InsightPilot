"""Compare tiny synthetic metrics across SQLite and PostgreSQL RLS."""

from __future__ import annotations

import argparse
from contextlib import closing
from decimal import Decimal
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from insightpilot.planner import QueryPlan
from insightpilot.marketing_oracle import calculate_marketing_net_roi
from insightpilot.query_engine import PostgresQueryEngine, SQLiteQueryEngine
from insightpilot.sql import compile_query


TENANTS = ("tenant-a", "tenant-b")
CAMPAIGNS = {
    "tenant-a": [("a-c1", "合成活动甲"), ("a-c2", "合成活动乙")],
    "tenant-b": [("b-c1", "合成活动丙"), ("b-c2", "合成活动丁")],
}
ATTRIBUTIONS = {
    "tenant-a": [("a-order-1", "a-c1", 0.75), ("a-order-1", "a-c2", 0.25),
                 ("a-order-2", "a-c2", 1.0)],
    "tenant-b": [("b-order-1", "b-c1", 1.0)],
}
SPEND = {
    "tenant-a": [("a-se1", "a-spend-1", 1, "a-c1", "2026-11-01T12:00:00Z",
                   "2026-11-01T12:00:00Z", 1000, "active"),
                 ("a-se1-retry", "a-spend-1", 1, "a-c1", "2026-11-01T12:00:00Z",
                  "2026-11-01T12:00:00Z", 1000, "active"),
                 ("a-se2", "a-spend-1", 2, "a-c1", "2026-11-01T12:00:00Z",
                  "2026-11-02T12:00:00Z", 1200, "active"),
                 ("a-se3", "a-spend-void", 1, "a-c2", "2026-11-02T12:00:00Z",
                  "2026-11-02T12:00:00Z", 500, "active"),
                 ("a-se4", "a-spend-void", 2, "a-c2", "2026-11-02T12:00:00Z",
                  "2026-11-03T12:00:00Z", 0, "void")],
    "tenant-b": [("b-se1", "b-spend-1", 1, "b-c1", "2026-11-01T12:00:00Z",
                   "2026-11-01T12:00:00Z", 700, "active")],
}
REVERSALS = {
    "tenant-a": [("a-rv1", "a-refund-1", "2026-11-02T12:00:00Z",
                  "2026-11-02T12:00:00Z", 500)],
    "tenant-b": [],
}
SNAPSHOTS = {
    "tenant-a": [
        ("a-alpha-1", "alpha", "2026-11-01T10:00:00Z", "2026-11-01", 10_000),
        ("a-alpha-2", "alpha", "2026-11-02T10:00:00Z", "2026-11-02", 30_000),
        ("a-zero-1", "zero", "2026-11-01T10:00:00Z", "2026-11-01", 0),
        ("a-zero-2", "zero", "2026-11-02T10:00:00Z", "2026-11-02", 0),
    ],
    "tenant-b": [
        ("b-alpha-1", "alpha", "2026-11-01T10:00:00Z", "2026-11-01", 50_000),
        ("b-alpha-2", "alpha", "2026-11-02T10:00:00Z", "2026-11-02", 10_000),
        ("b-beta-1", "beta", "2026-11-01T10:00:00Z", "2026-11-01", 4_000),
        ("b-beta-2", "beta", "2026-11-02T10:00:00Z", "2026-11-02", 6_000),
        ("b-zero-1", "zero", "2026-11-01T10:00:00Z", "2026-11-01", 0),
        ("b-zero-2", "zero", "2026-11-02T10:00:00Z", "2026-11-02", 0),
    ],
}
COGS = {
    "tenant-a": [
        ("a-alpha-1", "alpha", "2026-11-01T12:00:00Z", 5_000),
        ("a-alpha-2", "alpha", "2026-11-02T12:00:00Z", 5_000),
        ("a-zero", "zero", "2026-11-01T12:00:00Z", 100),
        ("a-null", "nulls", "2026-11-01T12:00:00Z", 0),
    ],
    "tenant-b": [
        ("b-alpha-1", "alpha", "2026-11-01T12:00:00Z", 30_000),
        ("b-alpha-2", "alpha", "2026-11-02T12:00:00Z", 30_000),
        ("b-beta", "beta", "2026-11-01T12:00:00Z", 1_000),
        ("b-zero", "zero", "2026-11-01T12:00:00Z", 100),
        ("b-null", "nulls", "2026-11-01T12:00:00Z", 0),
    ],
}
ORDERS = {
    "tenant-a": [
        ("a-order-1", "p1", "华东", "web", "2026-11-01T10:00:00Z", "paid", 5000),
        ("a-order-2", "p1", "华东", "web", "2026-11-02T10:00:00Z", "paid", 6000),
        ("a-order-3", "p1", "华东", "web", "2026-11-02T11:00:00Z", "cancelled", 7000),
    ],
    "tenant-b": [("b-order-1", "p1", "华南", "app", "2026-11-01T10:00:00Z", "paid", 9000)],
}
REFUNDS = {
    "tenant-a": [
        ("a-refund-1", "a-order-1", "2026-11-01T12:00:00Z", 3000, "approved", "2026-11-01T12:05:00Z"),
        ("a-refund-2", "a-order-1", "2026-11-02T12:00:00Z", 1000, "rejected", "2026-11-02T12:05:00Z"),
        ("a-refund-3", "a-order-3", "2026-11-02T12:00:00Z", 7000, "approved", "2026-11-02T12:05:00Z"),
    ],
    "tenant-b": [
        ("b-refund-1", "b-order-1", "2026-11-01T12:00:00Z", 9000, "approved", "2026-11-01T12:05:00Z"),
    ],
}


def strict_rows_equal(left: list[dict], right: list[dict]) -> bool:
    return left == right


def tenant_rls_passes(probes: dict) -> bool:
    if set(probes) != {"tenant-a", "tenant-b", "missing"}:
        return False
    for tenant in TENANTS:
        row = probes[tenant]
        if row.get("own_snapshots", 0) <= 0 or row.get("own_cogs", 0) <= 0:
            return False
        if row.get("foreign_snapshots") != 0 or row.get("foreign_cogs") != 0:
            return False
        if row.get("own_orders", 0) <= 0 or row.get("own_refunds", 0) <= 0:
            return False
        if row.get("foreign_orders") != 0 or row.get("foreign_refunds") != 0:
            return False
        if row.get("own_campaigns", 0) <= 0 or row.get("own_spend", 0) <= 0:
            return False
        if row.get("foreign_campaigns") != 0 or row.get("foreign_spend") != 0:
            return False
    missing = probes["missing"]
    return (missing.get("visible_snapshots") == 0 and missing.get("visible_cogs") == 0
            and missing.get("visible_orders") == 0 and missing.get("visible_refunds") == 0
            and missing.get("visible_campaigns") == 0 and missing.get("visible_spend") == 0)


def create_sqlite_fixture(path: Path, tenant: str) -> None:
    if path.exists():
        raise FileExistsError("Refusing to overwrite a SQLite parity fixture")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("""
            CREATE TABLE data_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE orders (
                order_id TEXT PRIMARY KEY,
                product_id TEXT,
                region TEXT,
                channel TEXT,
                ordered_at TEXT,
                status TEXT,
                paid_amount_cents INTEGER
            );
            CREATE TABLE refunds (
                refund_id TEXT PRIMARY KEY,
                order_id TEXT,
                refunded_at TEXT,
                amount_cents INTEGER,
                status TEXT,
                recorded_at TEXT
            );
            CREATE TABLE products (product_id TEXT PRIMARY KEY, category TEXT);
            CREATE TABLE inventory_daily_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                snapshot_at TEXT NOT NULL,
                local_date TEXT NOT NULL,
                inventory_value_cents INTEGER
            );
            CREATE TABLE inventory_cogs_events (
                event_id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                sold_at TEXT NOT NULL,
                cogs_cents INTEGER NOT NULL
            );
            CREATE TABLE campaigns (campaign_id TEXT PRIMARY KEY, campaign_name TEXT NOT NULL);
            CREATE TABLE campaign_attributions (
                order_id TEXT NOT NULL, campaign_id TEXT NOT NULL, weight REAL NOT NULL
            );
            CREATE TABLE campaign_spend_events (
                event_id TEXT PRIMARY KEY, business_event_id TEXT NOT NULL, revision INTEGER NOT NULL,
                campaign_id TEXT NOT NULL, spent_at TEXT NOT NULL, recorded_at TEXT NOT NULL,
                spend_cents INTEGER NOT NULL, event_status TEXT NOT NULL
            );
            CREATE TABLE refund_reversals (
                reversal_id TEXT PRIMARY KEY, refund_id TEXT NOT NULL, reversed_at TEXT NOT NULL,
                recorded_at TEXT NOT NULL, amount_cents INTEGER NOT NULL
            );
        """)
        connection.execute(
            "INSERT INTO data_meta (key, value) VALUES ('data_version', 'insightpilot-inventory-v1')")
        connection.execute(
            "INSERT INTO data_meta (key, value) VALUES ('snapshot_at', '2026-11-05T00:00:00Z')")
        connection.executemany(
            "INSERT INTO inventory_daily_snapshots VALUES (?, ?, ?, ?, ?)", SNAPSHOTS[tenant])
        connection.executemany(
            "INSERT INTO inventory_cogs_events VALUES (?, ?, ?, ?)", COGS[tenant])
        connection.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)", ORDERS[tenant])
        connection.executemany("INSERT INTO campaigns VALUES (?, ?)", CAMPAIGNS[tenant])
        connection.executemany("INSERT INTO campaign_attributions VALUES (?, ?, ?)", ATTRIBUTIONS[tenant])
        connection.executemany("INSERT INTO campaign_spend_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)", SPEND[tenant])
        connection.executemany("INSERT INTO refund_reversals VALUES (?, ?, ?, ?, ?)", REVERSALS[tenant])
        connection.executemany("INSERT INTO refunds VALUES (?, ?, ?, ?, ?, ?)", REFUNDS[tenant])
        connection.commit()


def prepare_postgres(admin_dsn: str, app_role: str, app_password: str) -> dict:
    import psycopg
    from psycopg import sql

    if not re.fullmatch(r"ip1_parity_app_[0-9a-f]{12}", app_role):
        raise ValueError("Refusing an unexpected PostgreSQL parity role")
    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as connection:
        if connection.execute("SELECT current_database()").fetchone()[0] != "insightpilot_ip1_parity":
            raise RuntimeError("Refusing to prepare a non-dedicated parity database")
        existing = connection.execute(
            "SELECT to_regclass('public.inventory_daily_snapshots'), "
            "to_regclass('public.inventory_cogs_events')").fetchone()
        if any(existing):
            raise RuntimeError("Parity tables already exist; refusing to overwrite them")
        for role in ("insightpilot_reader", app_role):
            if connection.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                raise RuntimeError("Parity role already exists; refusing to alter it")

        connection.execute(sql.SQL(
            "CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS"
        ).format(sql.Identifier("insightpilot_reader")))
        connection.execute(sql.SQL(
            "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE "
            "NOINHERIT NOBYPASSRLS"
        ).format(sql.Identifier(app_role), sql.Literal(app_password)))
        connection.execute(sql.SQL("GRANT insightpilot_reader TO {}").format(sql.Identifier(app_role)))
        connection.execute("GRANT USAGE ON SCHEMA public TO insightpilot_reader")
        connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC, insightpilot_reader")
        connection.execute("""
            CREATE TABLE public.inventory_daily_snapshots (
                snapshot_id TEXT NOT NULL,
                category TEXT NOT NULL,
                snapshot_at TEXT NOT NULL,
                local_date TEXT NOT NULL,
                inventory_value_cents BIGINT,
                tenant_id TEXT NOT NULL,
                PRIMARY KEY (tenant_id, snapshot_id)
            )
        """)
        connection.execute("""
            CREATE TABLE public.inventory_cogs_events (
                event_id TEXT NOT NULL,
                category TEXT NOT NULL,
                sold_at TEXT NOT NULL,
                cogs_cents BIGINT NOT NULL,
                tenant_id TEXT NOT NULL,
                PRIMARY KEY (tenant_id, event_id)
            )
        """)
        connection.execute("CREATE TABLE public.data_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO public.data_meta (key, value) VALUES "
                           "('data_version', 'insightpilot-inventory-v1'), "
                           "('snapshot_at', '2026-11-05T00:00:00Z')")
        connection.execute("""
            CREATE TABLE public.orders (
                order_id TEXT NOT NULL, product_id TEXT, region TEXT, channel TEXT,
                ordered_at TEXT, status TEXT NOT NULL, paid_amount_cents BIGINT,
                tenant_id TEXT NOT NULL, PRIMARY KEY (tenant_id, order_id)
            )
        """)
        connection.execute("""
            CREATE TABLE public.refunds (
                refund_id TEXT NOT NULL, order_id TEXT NOT NULL, refunded_at TEXT NOT NULL,
                amount_cents BIGINT NOT NULL, status TEXT NOT NULL, recorded_at TEXT NOT NULL,
                tenant_id TEXT NOT NULL,
                PRIMARY KEY (tenant_id, refund_id)
            )
        """)
        connection.execute("CREATE TABLE public.products (product_id TEXT NOT NULL, category TEXT, tenant_id TEXT NOT NULL, PRIMARY KEY (tenant_id, product_id))")
        connection.execute("CREATE TABLE public.campaigns (campaign_id TEXT NOT NULL, campaign_name TEXT NOT NULL, tenant_id TEXT NOT NULL, PRIMARY KEY (tenant_id, campaign_id))")
        connection.execute("CREATE TABLE public.campaign_attributions (order_id TEXT NOT NULL, campaign_id TEXT NOT NULL, weight DOUBLE PRECISION NOT NULL, tenant_id TEXT NOT NULL)")
        connection.execute("CREATE TABLE public.campaign_spend_events (event_id TEXT NOT NULL, business_event_id TEXT NOT NULL, revision INTEGER NOT NULL, campaign_id TEXT NOT NULL, spent_at TEXT NOT NULL, recorded_at TEXT NOT NULL, spend_cents BIGINT NOT NULL, event_status TEXT NOT NULL, tenant_id TEXT NOT NULL)")
        connection.execute("CREATE TABLE public.refund_reversals (reversal_id TEXT NOT NULL, refund_id TEXT NOT NULL, reversed_at TEXT NOT NULL, recorded_at TEXT NOT NULL, amount_cents BIGINT NOT NULL, tenant_id TEXT NOT NULL)")
        for table in ("inventory_daily_snapshots", "inventory_cogs_events", "orders", "refunds", "products",
                      "campaigns", "campaign_attributions", "campaign_spend_events", "refund_reversals"):
            connection.execute(sql.SQL("ALTER TABLE public.{} ENABLE ROW LEVEL SECURITY").format(
                sql.Identifier(table)))
            connection.execute(sql.SQL("ALTER TABLE public.{} FORCE ROW LEVEL SECURITY").format(
                sql.Identifier(table)))
            connection.execute(sql.SQL(
                "CREATE POLICY ip1_parity_tenant_policy ON public.{} TO insightpilot_reader "
                "USING (tenant_id = current_setting('app.tenant_id', true))"
            ).format(sql.Identifier(table)))
        connection.execute("""
            GRANT SELECT (tenant_id, snapshot_id, category, snapshot_at, local_date, inventory_value_cents)
            ON public.inventory_daily_snapshots TO insightpilot_reader
        """)
        connection.execute("""
            GRANT SELECT (tenant_id, event_id, category, sold_at, cogs_cents)
            ON public.inventory_cogs_events TO insightpilot_reader
        """)
        connection.execute("GRANT SELECT (tenant_id, order_id, status) ON public.orders TO insightpilot_reader")
        connection.execute("GRANT SELECT (tenant_id, product_id, region, channel, ordered_at, status, paid_amount_cents) ON public.orders TO insightpilot_reader")
        connection.execute("GRANT SELECT (tenant_id, refund_id, order_id, refunded_at, amount_cents, status, recorded_at) ON public.refunds TO insightpilot_reader")
        connection.execute("GRANT SELECT (tenant_id, product_id, category) ON public.products TO insightpilot_reader")
        connection.execute("GRANT SELECT (key, value) ON public.data_meta TO insightpilot_reader")
        connection.execute("GRANT SELECT (campaign_id, campaign_name, tenant_id) ON public.campaigns TO insightpilot_reader")
        connection.execute("GRANT SELECT (order_id, campaign_id, weight, tenant_id) ON public.campaign_attributions TO insightpilot_reader")
        connection.execute("GRANT SELECT (event_id, business_event_id, revision, campaign_id, spent_at, recorded_at, spend_cents, event_status, tenant_id) ON public.campaign_spend_events TO insightpilot_reader")
        connection.execute("GRANT SELECT (reversal_id, refund_id, reversed_at, recorded_at, amount_cents, tenant_id) ON public.refund_reversals TO insightpilot_reader")
        for tenant in TENANTS:
            with connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO public.inventory_daily_snapshots "
                    "(snapshot_id, category, snapshot_at, local_date, inventory_value_cents, tenant_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    [(*row, tenant) for row in SNAPSHOTS[tenant]])
                cursor.executemany(
                    "INSERT INTO public.inventory_cogs_events "
                    "(event_id, category, sold_at, cogs_cents, tenant_id) VALUES (%s, %s, %s, %s, %s)",
                    [(*row, tenant) for row in COGS[tenant]])
                cursor.executemany(
                    "INSERT INTO public.orders (order_id, product_id, region, channel, ordered_at, status, paid_amount_cents, tenant_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    [(*row, tenant) for row in ORDERS[tenant]])
                cursor.execute("INSERT INTO public.products (product_id, category, tenant_id) VALUES (%s, %s, %s)",
                               ("p1", "synthetic", tenant))
                cursor.executemany(
                    "INSERT INTO public.refunds (refund_id, order_id, refunded_at, amount_cents, status, recorded_at, tenant_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    [(*row, tenant) for row in REFUNDS[tenant]])
                cursor.executemany("INSERT INTO public.campaigns (campaign_id, campaign_name, tenant_id) VALUES (%s, %s, %s)",
                                   [(*row, tenant) for row in CAMPAIGNS[tenant]])
                cursor.executemany("INSERT INTO public.campaign_attributions (order_id, campaign_id, weight, tenant_id) VALUES (%s, %s, %s, %s)",
                                   [(*row, tenant) for row in ATTRIBUTIONS[tenant]])
                cursor.executemany("INSERT INTO public.campaign_spend_events (event_id, business_event_id, revision, campaign_id, spent_at, recorded_at, spend_cents, event_status, tenant_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                                   [(*row, tenant) for row in SPEND[tenant]])
                cursor.executemany("INSERT INTO public.refund_reversals (reversal_id, refund_id, reversed_at, recorded_at, amount_cents, tenant_id) VALUES (%s, %s, %s, %s, %s, %s)",
                                   [(*row, tenant) for row in REVERSALS[tenant]])
        roles = {row[0]: {"superuser": row[1], "bypass_rls": row[2], "can_login": row[3]}
                 for row in connection.execute(
                     "SELECT rolname, rolsuper, rolbypassrls, rolcanlogin FROM pg_roles "
                     "WHERE rolname IN ('insightpilot_reader', %s)", (app_role,))}
    return roles


def collect_rls_probes(app_dsn: str) -> dict:
    import psycopg

    probes = {}
    for tenant, other in (("tenant-a", "tenant-b"), ("tenant-b", "tenant-a")):
        with psycopg.connect(app_dsn, connect_timeout=5) as connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute("SET LOCAL ROLE insightpilot_reader")
                connection.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                own_snapshots = connection.execute(
                    "SELECT count(*) FROM public.inventory_daily_snapshots WHERE tenant_id=%s",
                    (tenant,)).fetchone()[0]
                own_cogs = connection.execute(
                    "SELECT count(*) FROM public.inventory_cogs_events WHERE tenant_id=%s",
                    (tenant,)).fetchone()[0]
                own_orders = connection.execute(
                    "SELECT count(*) FROM public.orders WHERE tenant_id=%s", (tenant,)).fetchone()[0]
                own_refunds = connection.execute(
                    "SELECT count(*) FROM public.refunds WHERE tenant_id=%s", (tenant,)).fetchone()[0]
                foreign_snapshots = connection.execute(
                    "SELECT count(*) FROM public.inventory_daily_snapshots WHERE tenant_id=%s",
                    (other,)).fetchone()[0]
                foreign_cogs = connection.execute(
                    "SELECT count(*) FROM public.inventory_cogs_events WHERE tenant_id=%s",
                    (other,)).fetchone()[0]
                foreign_orders = connection.execute(
                    "SELECT count(*) FROM public.orders WHERE tenant_id=%s", (other,)).fetchone()[0]
                foreign_refunds = connection.execute(
                    "SELECT count(*) FROM public.refunds WHERE tenant_id=%s", (other,)).fetchone()[0]
                own_campaigns = connection.execute(
                    "SELECT count(*) FROM public.campaigns WHERE tenant_id=%s", (tenant,)).fetchone()[0]
                foreign_campaigns = connection.execute(
                    "SELECT count(*) FROM public.campaigns WHERE tenant_id=%s", (other,)).fetchone()[0]
                own_spend = connection.execute(
                    "SELECT count(*) FROM public.campaign_spend_events WHERE tenant_id=%s", (tenant,)).fetchone()[0]
                foreign_spend = connection.execute(
                    "SELECT count(*) FROM public.campaign_spend_events WHERE tenant_id=%s", (other,)).fetchone()[0]
        probes[tenant] = {"own_snapshots": own_snapshots, "own_cogs": own_cogs,
                          "own_orders": own_orders, "own_refunds": own_refunds,
                          "foreign_snapshots": foreign_snapshots, "foreign_cogs": foreign_cogs,
                          "foreign_orders": foreign_orders, "foreign_refunds": foreign_refunds,
                          "own_campaigns": own_campaigns, "own_spend": own_spend,
                          "foreign_campaigns": foreign_campaigns, "foreign_spend": foreign_spend}

    with psycopg.connect(app_dsn, connect_timeout=5) as connection:
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL ROLE insightpilot_reader")
            visible_snapshots = connection.execute(
                "SELECT count(*) FROM public.inventory_daily_snapshots").fetchone()[0]
            visible_cogs = connection.execute(
                "SELECT count(*) FROM public.inventory_cogs_events").fetchone()[0]
            visible_orders = connection.execute("SELECT count(*) FROM public.orders").fetchone()[0]
            visible_refunds = connection.execute("SELECT count(*) FROM public.refunds").fetchone()[0]
            visible_campaigns = connection.execute("SELECT count(*) FROM public.campaigns").fetchone()[0]
            visible_spend = connection.execute("SELECT count(*) FROM public.campaign_spend_events").fetchone()[0]
    probes["missing"] = {"visible_snapshots": visible_snapshots, "visible_cogs": visible_cogs,
                         "visible_orders": visible_orders, "visible_refunds": visible_refunds,
                         "visible_campaigns": visible_campaigns, "visible_spend": visible_spend}
    return probes


def verify(sqlite_a: Path, sqlite_b: Path, app_dsn: str, admin_dsn: str,
           app_role: str, app_password: str, source_git_sha: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", source_git_sha):
        raise ValueError("A recorded source commit SHA is required")
    for path, tenant in ((sqlite_a, "tenant-a"), (sqlite_b, "tenant-b")):
        create_sqlite_fixture(path, tenant)
    roles = prepare_postgres(admin_dsn, app_role, app_password)
    plan = QueryPlan("inventory_turnover", "2026-11-01", "2026-11-03", None, "inventory_category")
    query = compile_query(plan)
    sqlite_results = {}
    postgres_results = {}
    for tenant, database in (("tenant-a", sqlite_a), ("tenant-b", sqlite_b)):
        sqlite_rows, _ = SQLiteQueryEngine(database).execute_readonly(query)
        pg_engine = PostgresQueryEngine(app_dsn, statement_timeout_ms=5_000)
        try:
            pg_rows, _ = pg_engine.execute_readonly(query, tenant_id=tenant)
        finally:
            pg_engine.close()
        sqlite_results[tenant] = sqlite_rows
        postgres_results[tenant] = pg_rows
    join_plan = QueryPlan("refund_amount_by_status", "2026-11-01", "2026-11-03", None, "refund_status")
    join_query = compile_query(join_plan)
    join_sqlite_results = {}
    join_postgres_results = {}
    from sqlglot import transpile
    postgres_join_sql = transpile(join_query.sql, read="sqlite", write="postgres", pretty=False)[0]
    for tenant, database in (("tenant-a", sqlite_a), ("tenant-b", sqlite_b)):
        with closing(sqlite3.connect(database)) as connection:
            cursor = connection.execute(join_query.sql, join_query.params)
            join_sqlite_results[tenant] = [dict(zip([item[0] for item in cursor.description], row))
                                           for row in cursor.fetchall()]
        import psycopg
        with psycopg.connect(app_dsn, connect_timeout=5) as connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute("SET LOCAL ROLE insightpilot_reader")
                connection.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
                cursor = connection.execute(postgres_join_sql, join_query.params)
                join_postgres_results[tenant] = [
                    {key: int(value) if isinstance(value, Decimal) and value == value.to_integral_value()
                     else value for key, value in zip([item.name for item in cursor.description], row)}
                    for row in cursor.fetchall()
                ]
    join_expected = {
        "tenant-a": [{"group_value": "approved", "amount_cents": 3000},
                     {"group_value": "rejected", "amount_cents": 1000}],
        "tenant-b": [{"group_value": "approved", "amount_cents": 9000}],
    }
    join_parity = {
        tenant: (join_sqlite_results[tenant] == join_expected[tenant]
                 and join_postgres_results[tenant] == join_expected[tenant])
        for tenant in TENANTS
    }
    probes = collect_rls_probes(app_dsn)
    parity = {tenant: strict_rows_equal(sqlite_results[tenant], postgres_results[tenant])
              for tenant in TENANTS}
    marketing_plan = QueryPlan("marketing_net_roi", "2026-11-01", "2026-11-03", None, "campaign")
    marketing_query = compile_query(marketing_plan)
    marketing_sqlite_results = {}
    marketing_postgres_results = {}
    marketing_oracle_results = {}
    marketing_oracle_match = {}
    for tenant, database in (("tenant-a", sqlite_a), ("tenant-b", sqlite_b)):
        marketing_sqlite_results[tenant], _ = SQLiteQueryEngine(database).execute_readonly(marketing_query)
        pg_engine = PostgresQueryEngine(app_dsn, statement_timeout_ms=5_000)
        try:
            marketing_postgres_results[tenant], _ = pg_engine.execute_readonly(
                marketing_query, tenant_id=tenant)
        finally:
            pg_engine.close()
        marketing_oracle_results[tenant] = calculate_marketing_net_roi(marketing_plan, database)
        sql_rows = marketing_sqlite_results[tenant]
        oracle_rows = marketing_oracle_results[tenant]
        marketing_oracle_match[tenant] = (
            [row["group_value"] for row in sql_rows] == [row["group_value"] for row in oracle_rows]
            and all(all(
                left is None and right is None
                or isinstance(left, (int, float)) and isinstance(right, (int, float))
                and math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-9)
                for key in ("net_revenue_cents", "spend_cents", "value")
                for left, right in [(sql_row[key], oracle_row[key])]
            ) for sql_row, oracle_row in zip(sql_rows, oracle_rows))
        )
    marketing_parity = {tenant: strict_rows_equal(marketing_sqlite_results[tenant],
                                                  marketing_postgres_results[tenant])
                        for tenant in TENANTS}
    roles_pass = (
        roles.get("insightpilot_reader") == {"superuser": False, "bypass_rls": False, "can_login": False}
        and roles.get(app_role) == {"superuser": False, "bypass_rls": False, "can_login": True}
    )
    passed = (all(parity.values()) and all(join_parity.values()) and all(marketing_parity.values())
              and all(marketing_oracle_match.values()) and tenant_rls_passes(probes) and roles_pass)
    root = Path(__file__).resolve().parents[1]
    git_status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=False,
    )
    implementation_hashes = {
        name: hashlib.sha256((root / relative_path).read_bytes()).hexdigest()
        for name, relative_path in {
            "sql_compiler": "insightpilot/sql.py",
            "semantic_model_validator": "insightpilot/semantic_model.py",
            "sql_policy": "insightpilot/sql_policy.py",
        }.items()
    }
    return {
        "schema_version": 1,
        "kind": "ip1_synthetic_sqlite_postgres_metric_parity",
        "status": "passed" if passed else "failed",
        "synthetic_only": True,
        "model_calls": 0,
        "source_git_sha": source_git_sha,
        "source_worktree_dirty": git_status.returncode != 0 or bool(git_status.stdout.strip()),
        "semantic_model_sha256": hashlib.sha256(
            (root / "config" / "semantic_model.yaml").read_bytes()).hexdigest(),
        "implementation_sha256": implementation_hashes,
        "verifier_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "metric": {"id": plan.metric_id, "version": "1.0.0", "timezone": "Asia/Shanghai",
                   "period_start": plan.start_date, "period_end_exclusive": plan.end_date},
        "parity": {tenant: {"strict_equal": parity[tenant], "sqlite_rows": sqlite_results[tenant],
                            "postgres_rows": postgres_results[tenant]} for tenant in TENANTS},
        "marketing_net_roi_parity": {
            "metric_id": marketing_plan.metric_id,
            "independent_oracle": "calculate_marketing_net_roi",
            "tenants": {tenant: {
                "sqlite_postgres_strict_equal": marketing_parity[tenant],
                "sqlite_matches_independent_oracle": marketing_oracle_match[tenant],
                "sqlite_rows": marketing_sqlite_results[tenant],
                "postgres_rows": marketing_postgres_results[tenant],
                "oracle_rows": marketing_oracle_results[tenant],
            } for tenant in TENANTS},
        },
        "declarative_join_parity": {
            "metric_id": join_plan.metric_id,
            "sql_contains_approved_join": 'JOIN "refunds"' in join_query.sql,
            "tenants": {tenant: {"strict_equal_to_independent_oracle": join_parity[tenant],
                                 "sqlite_rows": join_sqlite_results[tenant],
                                 "postgres_rows": join_postgres_results[tenant],
                                 "oracle_rows": join_expected[tenant]} for tenant in TENANTS},
        },
        "tenant_rls": {"status": "passed" if tenant_rls_passes(probes) else "failed",
                       "probes": probes},
        "roles": {"status": "passed" if roles_pass else "failed", "attributes": roles},
        "sample_boundary": "two tiny synthetic tenant fixtures; no performance or production claim",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite-a", type=Path, required=True)
    parser.add_argument("--sqlite-b", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = verify(
            args.sqlite_a, args.sqlite_b,
            os.environ["IP1_PARITY_APP_DSN"], os.environ["IP1_PARITY_ADMIN_DSN"],
            os.environ["IP1_PARITY_APP_ROLE"], os.environ["IP1_PARITY_APP_PASSWORD"],
            os.environ["IP1_PARITY_SOURCE_GIT_SHA"],
        )
    except Exception as exc:
        safe_message = re.sub(r"(?i)postgres(?:ql)?://\S+", "<dsn-redacted>", str(exc))
        safe_message = re.sub(r"(?i)password=\S+", "password=<redacted>", safe_message)
        result = {"schema_version": 1, "kind": "ip1_synthetic_sqlite_postgres_metric_parity",
                  "status": "failed", "synthetic_only": True, "model_calls": 0,
                  "error_type": type(exc).__name__, "sqlstate": getattr(exc, "sqlstate", None),
                  "error_message": safe_message[:400]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "kind": result["kind"],
                      "model_calls": result["model_calls"]}, ensure_ascii=False))
    if result["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
