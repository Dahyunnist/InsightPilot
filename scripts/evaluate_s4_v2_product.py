"""Run frozen S4 candidate through deterministic InsightPilot RulePlanner; no model calls."""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_frozen(root: Path):
    manifest_path = root / "evals/s4-v2-candidate-manifest.json"
    blind_path = root / "evals/s4-v2-candidate-blind.jsonl"
    local = root / ".tmp/s4-v2-candidate"
    gold_path, labels_path = local / "gold-delta.jsonl", local / "labels.jsonl"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for path, key in ((blind_path, "blind_sha256"), (gold_path, "gold_delta_sha256"),
                      (labels_path, "labels_sha256")):
        if not path.is_file() or sha(path) != manifest.get(key):
            raise ValueError(f"frozen artifact hash mismatch: {key}")
    if manifest.get("case_count") != 30 or manifest.get("order_count") != 50000:
        raise ValueError("manifest case count or dataset scale mismatch")
    cases = [json.loads(line) for line in blind_path.read_text(encoding="utf-8").splitlines() if line]
    gold_rows = [json.loads(line) for line in labels_path.read_text(encoding="utf-8").splitlines() if line]
    gold_delta = json.loads(gold_path.read_text(encoding="utf-8"))
    labels = {row["case_id"]: row["kind"] for row in gold_rows}
    if len(cases) != 30 or len({row["case_id"] for row in cases}) != 30 or set(labels) != {x["case_id"] for x in cases}:
        raise ValueError("frozen case IDs are invalid")
    db = local / "enterprise-50k.sqlite"
    if not db.is_file():
        raise ValueError("frozen synthetic database missing")
    import sqlite3
    uri = db.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.execute("PRAGMA query_only=ON")
        identity = dict(conn.execute("SELECT key,value FROM data_meta WHERE key IN ('data_version','data_fingerprint','order_count')"))
    if identity.get("data_version") != manifest["database_version"] or identity.get("data_fingerprint") != manifest["database_fingerprint"] or int(identity.get("order_count", -1)) != 50000:
        raise ValueError("frozen database identity mismatch")
    if gold_delta.get("data_fingerprint") != manifest["database_fingerprint"]:
        raise ValueError("gold database fingerprint mismatch")
    return manifest, cases, labels, gold_delta, db


def run(root: Path, output: Path) -> dict:
    from insightpilot.agent import InsightPilot
    from insightpilot.rule_baseline import RulePlanner
    from insightpilot.runner import MAX_VM_STEPS
    from insightpilot.query_engine import SQLiteQueryEngine
    manifest, cases, labels, delta, database = load_frozen(root)
    engine = SQLiteQueryEngine(database)
    core = InsightPilot(RulePlanner(), database, query_engine=engine, tracer=None)
    rows = []
    for case in cases:
        start = time.perf_counter()
        engine.last_vm_instructions = 0
        result = core.analyze(case["question"])
        elapsed = (time.perf_counter() - start) * 1000
        kind = labels[case["case_id"]]
        passed = False
        if kind == "refusal":
            passed = result.get("status") == "refused"
        elif kind == "ambiguity":
            passed = result.get("status") == "clarify"
        elif case["case_id"] == "IP4V14-R13" and result.get("status") == "answered":
            expected = delta["expected"]
            actual = {r.get("group_value"): r for r in result.get("rows", [])}
            passed = set(actual) == set(expected) and all(
                actual[k].get("numerator_cents") == v["numerator_cents"] and
                actual[k].get("denominator_cents") == v["denominator_cents"] for k, v in expected.items())
        rows.append({"case_id": case["case_id"], "kind": kind, "status": result.get("status"),
                     "reason": result.get("reason"), "passed": passed, "elapsed_ms": round(elapsed, 3),
                     "vm_instructions": engine.last_vm_instructions,
                     "within_vm_budget": engine.last_vm_instructions <= 250000})
    timings = [r["elapsed_ms"] for r in rows]
    vm_counts = [r["vm_instructions"] for r in rows]
    numeric_rows = [r for r in rows if r["kind"] == "numeric"]
    status_only_rows = [r for r in rows if r["kind"] != "numeric"]
    report = {"status": "completed", "suite": manifest["suite_id"], "blind_sha256": manifest["blind_sha256"],
              "gold_sha256": manifest["gold_delta_sha256"], "database_fingerprint": manifest["database_fingerprint"],
              "backend": "sqlite", "synthetic_only": True, "model_calls": 0,
              "case_count": len(rows), "contract_passed": sum(r["passed"] for r in rows),
              "status_only_passed": sum(r["passed"] for r in status_only_rows),
              "status_only_case_count": len(status_only_rows),
              "numeric_answered": sum(r["status"] == "answered" for r in numeric_rows),
              "numeric_exactly_scored": sum(r["case_id"] == "IP4V14-R13" for r in numeric_rows),
              "numeric_exact_passed": sum(r["passed"] for r in numeric_rows),
              "numeric_unscored_case_count": sum(r["case_id"] != "IP4V14-R13" for r in numeric_rows),
              "contract_failures": [r for r in rows if not r["passed"]],
              "statuses": {s: sum(r["status"] == s for r in rows) for s in ("answered", "clarify", "refused", "failed")},
              "latency_ms": {"p50": statistics.median(timings), "p95_nearest_rank": sorted(timings)[max(0, int(.95*len(timings))-1)], "max": max(timings)},
              "vm_instructions": {"p50": statistics.median(vm_counts),
                                  "p95_nearest_rank": sorted(vm_counts)[max(0, int(.95*len(vm_counts))-1)],
                                  "max": max(vm_counts), "over_budget_count": sum(x > 250000 for x in vm_counts)},
              "vm_budget_contract": {"current": MAX_VM_STEPS, "target": 250000,
                                     "all_queries_within_target": all(r["within_vm_budget"] for r in rows),
                                     "measurement": "SQLite progress handler; recorded per case"},
              "cases": rows}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps({k: v for k, v in run(args.root, args.output).items() if k not in {"cases", "failures"}}, ensure_ascii=False))
