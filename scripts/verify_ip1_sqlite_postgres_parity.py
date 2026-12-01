"""Compare one tiny synthetic inventory metric across SQLite and PostgreSQL RLS."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from insightpilot.planner import QueryPlan
from insightpilot.query_engine import PostgresQueryEngine, SQLiteQueryEngine
from insightpilot.sql import compile_query


TENANTS = ("tenant-a", "tenant-b")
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
    missing = probes["missing"]
    return missing.get("visible_snapshots") == 0 and missing.get("visible_cogs") == 0


def create_sqlite_fixture(path: Path, tenant: str) -> None:
    if path.exists():
        raise FileExistsError("Refusing to overwrite a SQLite parity fixture")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("""
            CREATE TABLE data_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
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
        """)
        connection.execute(
            "INSERT INTO data_meta (key, value) VALUES ('data_version', 'ip1-parity-synthetic-v1')")
        connection.executemany(
            "INSERT INTO inventory_daily_snapshots VALUES (?, ?, ?, ?, ?)", SNAPSHOTS[tenant])
        connection.executemany(
            "INSERT INTO inventory_cogs_events VALUES (?, ?, ?, ?)", COGS[tenant])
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
        for table in ("inventory_daily_snapshots", "inventory_cogs_events"):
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
                foreign_snapshots = connection.execute(
                    "SELECT count(*) FROM public.inventory_daily_snapshots WHERE tenant_id=%s",
                    (other,)).fetchone()[0]
                foreign_cogs = connection.execute(
                    "SELECT count(*) FROM public.inventory_cogs_events WHERE tenant_id=%s",
                    (other,)).fetchone()[0]
        probes[tenant] = {"own_snapshots": own_snapshots, "own_cogs": own_cogs,
                          "foreign_snapshots": foreign_snapshots, "foreign_cogs": foreign_cogs}

    with psycopg.connect(app_dsn, connect_timeout=5) as connection:
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL ROLE insightpilot_reader")
            visible_snapshots = connection.execute(
                "SELECT count(*) FROM public.inventory_daily_snapshots").fetchone()[0]
            visible_cogs = connection.execute(
                "SELECT count(*) FROM public.inventory_cogs_events").fetchone()[0]
    probes["missing"] = {"visible_snapshots": visible_snapshots, "visible_cogs": visible_cogs}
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
    probes = collect_rls_probes(app_dsn)
    parity = {tenant: strict_rows_equal(sqlite_results[tenant], postgres_results[tenant])
              for tenant in TENANTS}
    roles_pass = (
        roles.get("insightpilot_reader") == {"superuser": False, "bypass_rls": False, "can_login": False}
        and roles.get(app_role) == {"superuser": False, "bypass_rls": False, "can_login": True}
    )
    passed = all(parity.values()) and tenant_rls_passes(probes) and roles_pass
    return {
        "schema_version": 1,
        "kind": "ip1_synthetic_sqlite_postgres_metric_parity",
        "status": "passed" if passed else "failed",
        "synthetic_only": True,
        "model_calls": 0,
        "source_git_sha": source_git_sha,
        "metric": {"id": plan.metric_id, "version": "1.0.0", "timezone": "Asia/Shanghai",
                   "period_start": plan.start_date, "period_end_exclusive": plan.end_date},
        "parity": {tenant: {"strict_equal": parity[tenant], "sqlite_rows": sqlite_results[tenant],
                            "postgres_rows": postgres_results[tenant]} for tenant in TENANTS},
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
        result = {"schema_version": 1, "kind": "ip1_synthetic_sqlite_postgres_metric_parity",
                  "status": "failed", "synthetic_only": True, "model_calls": 0,
                  "error_type": type(exc).__name__}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "kind": result["kind"],
                      "model_calls": result["model_calls"]}, ensure_ascii=False))
    if result["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
