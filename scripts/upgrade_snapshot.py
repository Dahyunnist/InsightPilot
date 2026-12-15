"""Run against a fresh isolated local PostgreSQL 16 tmpfs container only."""
import json
import os
import secrets
import time
from unittest.mock import patch

import psycopg
from insightpilot.dialogue import ORDER, Principal, METRICS
from insightpilot.planner import QueryPlan
from insightpilot.query_engine import PostgresQueryEngine
from insightpilot.snapshot import verify_order_rate
from scripts.verify_ip1_sqlite_postgres_parity import prepare_postgres, collect_rls_probes, tenant_rls_passes


def main():
    port = int(os.environ["SNAPSHOT_PORT"])
    suffix = f"@127.0.0.1:{port}/insightpilot_ip1_parity?connect_timeout=2"
    admin = "postgresql://postgres:" + os.environ["POSTGRES_PASSWORD"] + suffix
    role, password = "ip1_parity_app_" + secrets.token_hex(6), secrets.token_hex()
    app = f"postgresql://{role}:{password}" + suffix
    for attempt in range(30):
        try:
            with psycopg.connect(admin) as db:
                version = db.info.server_version
            break
        except psycopg.OperationalError:
            if attempt == 29:
                raise RuntimeError("database unavailable") from None
            time.sleep(0.5)
    prepare_postgres(admin, role, password)
    if not tenant_rls_passes(collect_rls_probes(app)):
        raise RuntimeError("tenant isolation failed")
    with psycopg.connect(admin, autocommit=True) as writer:
        writer.execute("UPDATE data_meta SET value='insightpilot-s0-v1' WHERE key='data_version'")
        engine = PostgresQueryEngine(app)
        plan = QueryPlan(ORDER, "2026-11-01", "2026-11-04", None, None,
                         metric_version=METRICS[ORDER].definition_version)

        def read(tenant):
            return verify_order_rate(engine, plan, Principal("demo", tenant, ("refund:read",)))

        original = psycopg.Connection.execute
        changes = []

        def execute(conn, sql, *args, **kwargs):
            if isinstance(sql, str) and sql.startswith("SELECT o.order_id, o.status, r.status"):
                changes.append(original(writer, "UPDATE refunds SET status='rejected' "
                                        "WHERE tenant_id='tenant-a' AND status='approved'").rowcount)
            return original(conn, sql, *args, **kwargs)

        try:
            with patch.object(psycopg.Connection, "execute", execute):
                before = read("tenant-a")
            after, other = read("tenant-a"), read("tenant-b")
            if changes != [2] or [before, after, other] != [
                {"verification": "passed", "value": v} for v in (0.5, 0, 1)
            ]:
                raise RuntimeError("snapshot or tenant mismatch")
            writer.execute("INSERT INTO orders SELECT 'cap-'||i,'p1','east','web',"
                           "'2026-11-02T00:00:00Z','paid',100,'tenant-a' FROM generate_series(1,5001) i")
            if read("tenant-a") != {"verification": "unverified", "reason": "source_limit"}:
                raise RuntimeError("source limit failed")
        finally:
            engine.close()
    print(json.dumps(dict(server=version, rls=True, concurrent_commit=True, source_limit=True,
                          verified_reads=3, model_calls=0, synthetic_only=True)))


if __name__ == "__main__":
    main()
