"""Compare cold and warm semantic-plan cache on frozen S4 v3; no model calls."""
from __future__ import annotations

import hashlib
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.evaluate_s4_v3_product import _oracle


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _latency(rows: list[dict]) -> dict:
    values = sorted(row["latency_ms"] for row in rows)
    return {"p50": statistics.median(values),
            "p95_nearest_rank": values[max(0, int(0.95 * len(values)) - 1)],
            "max": max(values)}


def run(root: Path = ROOT, output: Path | None = None) -> dict:
    from insightpilot.agent import InsightPilot
    from insightpilot.query_engine import SQLiteQueryEngine
    from insightpilot.rule_baseline import RulePlanner

    blind_path = root / "evals/s4-v3-30-blind.jsonl"
    manifest_path = root / "evals/s4-v3-30-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    artifacts = root / ".tmp/s4-v3-30"
    gold_path, labels_path = artifacts / "gold.json", artifacts / "labels.json"
    database = root / manifest.get("database_path", ".tmp/s4-v3-30/enterprise-50k-250k.sqlite")
    for path, key in ((blind_path, "blind_sha256"), (gold_path, "gold_sha256"),
                      (labels_path, "labels_sha256"), (database, "database_sha256")):
        if not path.is_file() or _sha(path) != manifest.get(key):
            raise ValueError(f"frozen artifact hash mismatch: {key}")
    if manifest.get("synthetic_only") is not True or manifest.get("model_calls") != 0:
        raise ValueError("S4 manifest is not a no-model synthetic suite")
    evaluator_source_sha256 = _sha(Path(__file__).resolve())
    semantic_model_path = root / "config/semantic_model.yaml"
    semantic_model_sha256 = _sha(semantic_model_path)
    runtime_sources_sha256 = {
        relative: _sha(root / relative) for relative in (
            "insightpilot/agent.py", "insightpilot/verification.py", "insightpilot/sql.py",
            "insightpilot/query_engine.py", "insightpilot/runner.py",
        )
    }
    engine = SQLiteQueryEngine(database)
    data_version, data_fingerprint = engine.read_data_identity()
    if data_fingerprint != manifest.get("database_fingerprint"):
        raise ValueError("S4 database fingerprint does not match frozen manifest")
    cases = [json.loads(line) for line in blind_path.read_text(encoding="utf-8").splitlines() if line]
    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    labels = json.loads(labels_path.read_text(encoding="utf-8"))
    if len(cases) != 30 or len(gold) != 15 or len(labels) != 30:
        raise ValueError("S4 v3 frozen case or oracle count mismatch")

    class CountingRulePlanner:
        def __init__(self):
            self.inner = RulePlanner()
            self.plan_calls = 0
            self.last_call_count = 0
            self.last_call_usage = None
            self.last_call_latency_ms = None
            self.last_calls = []
            self.last_response_model = None
            self.last_call_created_at = None

        def plan(self, question: str):
            self.plan_calls += 1
            return self.inner.plan(question)

    planner = CountingRulePlanner()
    core = InsightPilot(planner, database, query_engine=engine, tracer=None)
    specs = {row["case_id"]: row for row in gold}
    report_path = output or root / "reports/s4-v3-semantic-cache-2026-12-07.json"
    audit_path = report_path.with_suffix(".audit.jsonl")
    try:
        audit_reference = audit_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError("audit output must stay inside the evaluation root") from exc
    if report_path.exists() or audit_path.exists():
        raise FileExistsError("refusing to overwrite an existing semantic-cache report")
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_record = {
        "event": "evaluation.metadata",
        "evaluator_source_sha256": evaluator_source_sha256,
        "semantic_model_sha256": semantic_model_sha256,
        "runtime_sources_sha256": runtime_sources_sha256,
        "data_fingerprint": data_fingerprint,
    }
    with audit_path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(metadata_record, sort_keys=True, separators=(",", ":")) + "\n")
    old_audit_path = os.environ.get("INSIGHTPILOT_TRACE_JSONL")
    os.environ["INSIGHTPILOT_TRACE_JSONL"] = str(audit_path)

    def evaluate_pass(pass_name: str) -> list[dict]:
        rows = []
        for case in cases:
            started = time.perf_counter()
            result = core.analyze(case["question"])
            elapsed = (time.perf_counter() - started) * 1000
            case_id = case["case_id"]
            kind = labels[case_id]
            expected_status = {"numeric": "answered", "ambiguity": "clarify", "refusal": "refused"}[kind]
            status_passed = result.get("status") == expected_status
            oracle_passed = None
            if kind == "numeric" and status_passed:
                spec = specs[case_id]
                expected = _oracle(database, spec)
                actual = result.get("rows", [])
                metric = spec["metric"]
                if metric == "approved_refund_order_rate":
                    expected_rows = [{"group_value": row["group_value"],
                                      "numerator": row["refunded_orders"],
                                      "denominator": row["paid_orders"]} for row in expected]
                    actual_rows = [{"group_value": row.get("group_value"),
                                    "numerator": row.get("numerator"),
                                    "denominator": row.get("denominator")} for row in actual]
                elif metric == "approved_refund_amount_rate":
                    expected_rows = [{"group_value": row["group_value"],
                                      "numerator_cents": row["approved_refund_cents"],
                                      "denominator_cents": row["paid_cents"]} for row in expected]
                    actual_rows = [{"group_value": row.get("group_value"),
                                    "numerator_cents": row.get("numerator_cents"),
                                    "denominator_cents": row.get("denominator_cents")} for row in actual]
                else:
                    raise ValueError(f"metric has no independent oracle: {metric}")
                oracle_passed = actual_rows == expected_rows
            rows.append({"case_id": case_id, "kind": kind, "status": result.get("status"),
                         "expected_status": expected_status, "status_passed": status_passed,
                         "oracle_passed": oracle_passed,
                         "passed": status_passed and oracle_passed is not False,
                         "cache_hit": result.get("cache_hit", False),
                         "latency_ms": round(elapsed, 3)})
        return rows

    try:
        calls_before_cold = planner.plan_calls
        cold = evaluate_pass("cold")
        cold_planner_calls = planner.plan_calls - calls_before_cold
        calls_before_warm = planner.plan_calls
        warm = evaluate_pass("warm")
        warm_planner_calls = planner.plan_calls - calls_before_warm
    finally:
        if old_audit_path is None:
            os.environ.pop("INSIGHTPILOT_TRACE_JSONL", None)
        else:
            os.environ["INSIGHTPILOT_TRACE_JSONL"] = old_audit_path

    cold_by_id = {row["case_id"]: row for row in cold}
    warm_by_id = {row["case_id"]: row for row in warm}
    eligible = [row for row in cold if row["status"] == "answered"]
    stable = all((cold_by_id[key]["status"], cold_by_id[key]["passed"]) ==
                 (warm_by_id[key]["status"], warm_by_id[key]["passed"]) for key in cold_by_id)
    warm_hits = sum(warm_by_id[row["case_id"]]["cache_hit"] for row in eligible)
    report = {
        "schema_version": 1,
        "status": "passed" if stable and all(row["passed"] for row in cold + warm) else "failed",
        "suite_id": manifest["suite_id"],
        "evidence_kind": "deterministic_rule_planner_cold_warm_semantic_cache",
        "evaluator_source_sha256": evaluator_source_sha256,
        "semantic_model_sha256": semantic_model_sha256,
        "runtime_sources_sha256": runtime_sources_sha256,
        "data_version": data_version,
        "data_fingerprint": data_fingerprint,
        "synthetic_only": True,
        "model_calls": 0,
        "observed_model_cost_usd": 0,
        "model_cost_savings_measured": False,
        "blind_sha256": manifest["blind_sha256"],
        "gold_sha256": manifest["gold_sha256"],
        "database_sha256": manifest["database_sha256"],
        "database_fingerprint": manifest["database_fingerprint"],
        "order_count": 50000,
        "case_count_per_pass": len(cases),
        "cases_run": len(cold) + len(warm),
        "cold": {"passed": sum(row["passed"] for row in cold), "planner_invocations": cold_planner_calls,
                 "cache_hits": sum(row["cache_hit"] for row in cold),
                 "latency_ms": _latency(cold)},
        "warm": {"passed": sum(row["passed"] for row in warm), "planner_invocations": warm_planner_calls,
                 "cache_hits": sum(row["cache_hit"] for row in warm),
                 "cache_hit_rate_among_answered": warm_hits / len(eligible) if eligible else None,
                 "latency_ms": _latency(warm)},
        "status_and_oracle_results_stable": stable,
        "audit_jsonl": audit_reference,
        "audit_sha256": _sha(audit_path) if audit_path.is_file() else None,
        "sample_boundary": "30 frozen synthetic S4 v3 cases; deterministic RulePlanner, SQLite and independent SQL oracle. No LLM cost or model-latency effect was measured.",
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.root, args.output), ensure_ascii=False, indent=2))
