"""Evaluate frozen S4 v3 synthetic cases with RulePlanner and an independent SQL oracle."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import statistics
import sys
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _oracle(database: Path, spec: dict) -> list[dict]:
    dimension = spec["dimension"]
    if dimension == "category":
        group_sql = "p.category"
        join_sql = "JOIN products p ON p.product_id = o.product_id"
    elif dimension == "channel":
        group_sql = "o.channel"
        join_sql = ""
    elif dimension == "region":
        group_sql = "o.region"
        join_sql = ""
    else:
        raise ValueError(f"unsupported independent-oracle dimension: {dimension}")
    filters = ["o.status = 'paid'", "o.ordered_at >= ?", "o.ordered_at < ?"]
    params = [spec["start"] + "T00:00:00Z", spec["end_exclusive"] + "T00:00:00Z"]
    if spec.get("region"):
        filters.append("o.region = ?")
        params.append(spec["region"])
    sql = f"""SELECT {group_sql} AS group_value,
       COUNT(*) AS paid_orders,
       SUM(CASE WHEN COALESCE(r.approved_orders, 0) > 0 THEN 1 ELSE 0 END) AS refunded_orders,
       SUM(COALESCE(r.approved_cents, 0)) AS approved_refund_cents,
       SUM(o.paid_amount_cents) AS paid_cents
FROM orders o
{join_sql}
LEFT JOIN (
    SELECT order_id, COUNT(*) AS approved_orders, SUM(amount_cents) AS approved_cents
    FROM refunds WHERE status = 'approved' GROUP BY order_id
) r ON r.order_id = o.order_id
WHERE {' AND '.join(filters)}
GROUP BY {group_sql}
ORDER BY group_value"""
    uri = database.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(sql, params)]


def run(root: Path = ROOT, output: Path | None = None) -> dict:
    from insightpilot.agent import InsightPilot
    from insightpilot.query_engine import SQLiteQueryEngine
    from insightpilot.rule_baseline import RulePlanner
    from insightpilot.runner import MAX_VM_STEPS, QUERY_TIMEOUT_SECONDS, PROGRESS_OP_INTERVAL

    blind_path = root / "evals/s4-v3-30-blind.jsonl"
    manifest_path = root / "evals/s4-v3-30-manifest.json"
    artifacts = root / ".tmp/s4-v3-30"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    database = root / manifest.get("database_path", ".tmp/s4-v3-30/enterprise-50k.sqlite")
    gold_path = artifacts / "gold.json"
    labels_path = artifacts / "labels.json"
    for path, key in ((blind_path, "blind_sha256"), (gold_path, "gold_sha256"),
                      (labels_path, "labels_sha256"), (database, "database_sha256")):
        if _sha(path) != manifest[key]:
            raise ValueError(f"frozen artifact hash mismatch: {key}")
    if manifest.get("synthetic_only") is not True or manifest.get("model_calls") != 0:
        raise ValueError("S4 manifest is not a no-model synthetic suite")
    cases = [json.loads(line) for line in blind_path.read_text(encoding="utf-8").splitlines() if line]
    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    labels = json.loads(labels_path.read_text(encoding="utf-8"))
    if len(cases) != 30 or len(gold) != 15 or len(labels) != 30:
        raise ValueError("S4 v3 frozen case or oracle count mismatch")
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        identity = dict(connection.execute(
            "SELECT key,value FROM data_meta WHERE key IN ('data_fingerprint','order_count')"
        ))
    if identity.get("data_fingerprint") != manifest["database_fingerprint"] or int(identity.get("order_count", 0)) != 50000:
        raise ValueError("synthetic database identity mismatch")

    specs = {row["case_id"]: row for row in gold}
    engine = SQLiteQueryEngine(database)
    core = InsightPilot(RulePlanner(), database, query_engine=engine, tracer=None)
    rows = []
    for case in cases:
        engine.last_vm_instructions = 0
        started = time.perf_counter()
        result = core.analyze(case["question"])
        elapsed_ms = (time.perf_counter() - started) * 1000
        kind = labels[case["case_id"]]
        expected_status = {"numeric": "answered", "ambiguity": "clarify", "refusal": "refused"}[kind]
        status_passed = result.get("status") == expected_status
        oracle_passed = None
        expected_groups = None
        if kind == "numeric" and status_passed:
            spec = specs[case["case_id"]]
            expected = _oracle(database, spec)
            actual = result.get("rows", [])
            metric = spec["metric"]
            if metric == "approved_refund_order_rate":
                expected_groups = [{"group_value": row["group_value"],
                                    "numerator": row["refunded_orders"],
                                    "denominator": row["paid_orders"]} for row in expected]
                actual_groups = [{"group_value": row.get("group_value"),
                                  "numerator": row.get("numerator"),
                                  "denominator": row.get("denominator")} for row in actual]
            elif metric == "approved_refund_amount_rate":
                expected_groups = [{"group_value": row["group_value"],
                                    "numerator_cents": row["approved_refund_cents"],
                                    "denominator_cents": row["paid_cents"]} for row in expected]
                actual_groups = [{"group_value": row.get("group_value"),
                                  "numerator_cents": row.get("numerator_cents"),
                                  "denominator_cents": row.get("denominator_cents")} for row in actual]
            else:
                raise ValueError(f"metric has no independent SQL oracle: {metric}")
            oracle_passed = actual_groups == expected_groups
        rows.append({
            "case_id": case["case_id"], "kind": kind,
            "status": result.get("status"), "expected_status": expected_status,
            "stage": result.get("stage"), "reason": result.get("reason"),
            "failure_detail": result.get("failure_detail"),
            "status_passed": status_passed, "oracle_passed": oracle_passed,
            "passed": status_passed and (oracle_passed is not False),
            "latency_ms": round(elapsed_ms, 3),
            "vm_instructions_at_1000_step_intervals": engine.last_vm_instructions,
            "progress_interval": PROGRESS_OP_INTERVAL,
        })
    timings = sorted(row["latency_ms"] for row in rows)
    report = {
        "schema_version": 1, "suite_id": manifest["suite_id"],
        "evidence_kind": "deterministic_rule_planner_with_independent_sql_oracle",
        "synthetic_only": True, "blind": False,
        "blind_sha256": manifest["blind_sha256"], "gold_sha256": manifest["gold_sha256"],
        "database_sha256": manifest["database_sha256"],
        "database_fingerprint": manifest["database_fingerprint"],
        "order_count": 50000, "case_count": len(rows),
        "counts": {kind: sum(row["kind"] == kind for row in rows)
                   for kind in ("numeric", "ambiguity", "refusal")},
        "passed": sum(row["passed"] for row in rows),
        "status_passed": sum(row["status_passed"] for row in rows),
        "numeric_oracle_passed": sum(row["oracle_passed"] is True for row in rows),
        "model_calls": 0,
        "latency_ms": {"p50": statistics.median(timings),
                       "p95_nearest_rank": timings[max(0, int(0.95 * len(timings)) - 1)],
                       "max": max(timings)},
        "query_limits": {"timeout_seconds": QUERY_TIMEOUT_SECONDS,
                         "configured_max_vm_steps": MAX_VM_STEPS,
                         "effective_enterprise_vm_steps": MAX_VM_STEPS,
                         "measurement_note": "SQLite progress handler reports lower-bound steps in 1,000-instruction intervals."},
        "sample_boundary": "30 frozen synthetic questions; 15 numeric cases use an independent read-only SQL oracle. This is a deterministic RulePlanner benchmark, not model accuracy or production performance.",
        "cases": rows,
    }
    output = output or root / "docs/learning/s4-v3-rule-report-2026-12-01.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    public_report = {key: value for key, value in report.items() if key != "cases"}
    output.write_text(json.dumps(public_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = run(output=args.output)
    print(json.dumps({key: value for key, value in result.items() if key != "cases"}, ensure_ascii=False))
