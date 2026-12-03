"""Create least-privilege roles for the synthetic IP1 RLS canary database."""

from __future__ import annotations

import json
import os


def prepare() -> dict:
    try:
        import psycopg
        from psycopg import sql
    except ImportError:
        raise RuntimeError("Canary role setup requires psycopg") from None

    admin_dsn = os.environ.get("INSIGHTPILOT_IP4_ADMIN_DSN")
    app_role = os.environ.get("INSIGHTPILOT_IP4_APP_ROLE")
    app_password = os.environ.get("INSIGHTPILOT_IP4_APP_PASSWORD")
    if not admin_dsn or app_role != "insightpilot_ip1_acceptance" or not app_password:
        raise RuntimeError("Set the generated canary-only database credentials")

    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        if connection.execute("SELECT current_database()").fetchone()[0] != "insightpilot_ip4":
            raise RuntimeError("Refusing canary setup outside the dedicated test database")
        for role in (app_role, "insightpilot_reader"):
            if connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                raise RuntimeError("Canary role already exists; refusing to change existing role")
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
    return {"status": "passed", "synthetic_only": True, "model_calls": 0,
            "roles_created": [app_role, "insightpilot_reader"]}


def main() -> None:
    try:
        result = prepare()
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__, "model_calls": 0}))
        raise SystemExit(1) from None
    print(json.dumps(result))


if __name__ == "__main__":
    main()
