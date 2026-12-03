"""Measure the S4 numeric query with stdlib SQLite only; not product acceptance."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
QUERY = (
    "WITH refunds_by_order AS ("
    "SELECT order_id, SUM(amount_cents) AS amount_cents "
    "FROM refunds WHERE status='approved' GROUP BY order_id) "
    "SELECT o.channel, SUM(COALESCE(r.amount_cents, 0)), SUM(o.paid_amount_cents) "
    "FROM orders AS o LEFT JOIN refunds_by_order AS r ON r.order_id=o.order_id "
    "WHERE o.status='paid' AND o.region=? AND o.ordered_at>=? AND o.ordered_at<? "
    "GROUP BY o.channel ORDER BY o.channel"
)
PARAMS = ("华东", "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z")
VM_BUDGET = 250_000


def query_plan(connection: sqlite3.Connection) -> list[str]:
    return [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + QUERY, PARAMS)]


def count_vm_instructions(connection: sqlite3.Connection, budget: int = VM_BUDGET,
                          measurement_cap: int = 5_000_000) -> dict:
    count = 0

    def tick() -> int:
        nonlocal count
        count += 1
        return int(count > measurement_cap)

    connection.set_progress_handler(tick, 1)
    measurement_capped = False
    try:
        connection.execute(QUERY, PARAMS).fetchall()
    except sqlite3.OperationalError as exc:
        if "interrupted" not in str(exc).lower():
            raise
        measurement_capped = count > measurement_cap
    finally:
        connection.set_progress_handler(None, 0)
    return {"limit": budget, "observed": count, "budget_exceeded": count > budget,
            "measurement_capped": measurement_capped,
            "method": "stdlib sqlite3 progress handler called once per SQLite VM instruction",
            "scope": "SQLite engine query only; does not test InsightPilot runner enforcement"}


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * fraction) - 1))
    return round(ordered[index], 3)


def benchmark(database: Path, *, warmups: int = 5, repeats: int = 30) -> dict:
    if warmups < 0 or repeats < 1:
        raise ValueError("warmups must be non-negative and repeats must be positive")
    uri = database.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        metadata = dict(connection.execute("SELECT key,value FROM data_meta"))
        order_count = connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        plan = query_plan(connection)
        for _ in range(warmups):
            connection.execute(QUERY, PARAMS).fetchall()
        timings = []
        result_count = None
        for _ in range(repeats):
            started = time.perf_counter()
            rows = connection.execute(QUERY, PARAMS).fetchall()
            timings.append((time.perf_counter() - started) * 1000)
            if result_count is None:
                result_count = len(rows)
            elif result_count != len(rows):
                raise RuntimeError("fixed SQLite query returned inconsistent result counts")
        vm = count_vm_instructions(connection)
    finally:
        connection.close()
    return {
        "status": "sqlite_baseline_only_product_tests_blocked",
        "database_version": metadata.get("data_version"),
        "database_fingerprint": metadata.get("data_fingerprint"),
        "order_count": order_count,
        "query_sha256": hashlib.sha256(QUERY.encode("utf-8")).hexdigest(),
        "query_plan": plan,
        "query_result_group_count": result_count,
        "warmups": warmups,
        "repetitions": repeats,
        "sqlite_query_latency_ms": {
            "p50": percentile(timings, .50),
            "p95": percentile(timings, .95),
            "max": round(max(timings), 3),
        },
        "sqlite_vm_instructions": vm,
        "product_evaluation": {
            "status": "blocked_sqlglot_unavailable",
            "product_p95_ms": None,
            "product_vm_budget_validation": None,
            "safety_case_results": None,
        },
        "model_calls": 0,
        "interpretation": "Local stdlib SQLite baseline for one fixed aggregate query. It is not product API latency, product VM-budget enforcement, 30-case safety execution, or a model evaluation.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path,
                        default=ROOT / ".tmp/s4-v2-candidate/enterprise-50k.sqlite")
    parser.add_argument("--output", type=Path,
                        default=ROOT / "reports/s4-v2-sqlite-baseline-2026-12-01.json")
    parser.add_argument("--warmups", type=int, default=5)
    parser.add_argument("--repeats", type=int, default=30)
    args = parser.parse_args()
    if not args.database.is_file():
        raise SystemExit("Synthetic SQLite database is missing; refusing to create or replace it.")
    result = benchmark(args.database, warmups=args.warmups, repeats=args.repeats)
    if result["order_count"] != 50_000:
        raise SystemExit(f"Expected 50000 synthetic orders; found {result['order_count']}.")
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")


if __name__ == "__main__":
    main()
