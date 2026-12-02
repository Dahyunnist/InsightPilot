"""Reproduce five S4 v3 synthetic RulePlanner runs in an isolated temp root."""
from __future__ import annotations

import hashlib
import argparse
import json
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.evaluate_s4_v3_product import run
from scripts.freeze_s4_v3 import NUMERIC, freeze
from data.enterprise_seed import SEED, quality_report


def reproduce() -> dict:
    with tempfile.TemporaryDirectory(prefix="s4-v3-repro-") as directory:
        root = Path(directory)
        manifest = freeze(root)
        data_quality = quality_report(root / manifest["database_path"])
        outcomes = []
        run_reports = []
        query_limits = None
        for index in range(5):
            output = root / f"aggregate-{index + 1}.json"
            report = run(root, output)
            if query_limits is None:
                query_limits = report["query_limits"]
            elif report["query_limits"] != query_limits:
                raise ValueError("S4 query budget changed between runs")
            outcomes.append({
                row["case_id"]: (row["status"], row["status_passed"],
                                 row["oracle_passed"], row["passed"])
                for row in report["cases"]
            })
            cases = report["cases"]
            if max(row["vm_instructions_at_1000_step_intervals"] for row in cases) > \
                    query_limits["effective_enterprise_vm_steps"]:
                raise ValueError("S4 case exceeded the configured VM instruction budget")
            status_counts = {status: sum(row["status"] == status for row in cases)
                             for status in ("answered", "clarify", "refused", "failed")}
            run_reports.append({
                "run": index + 1,
                "passed": report["passed"],
                "status_counts": status_counts,
                "numeric_oracle_passed": report["numeric_oracle_passed"],
                "p95_ms": report["latency_ms"]["p95_nearest_rank"],
                "max_latency_ms": report["latency_ms"]["max"],
                "latency_scope": "full local analysis call; SQL timeout is enforced separately",
                "query_count": sum(row["vm_instructions_at_1000_step_intervals"] > 0 for row in cases),
                "max_vm_steps_lower_bound": max(
                    row["vm_instructions_at_1000_step_intervals"] for row in cases
                ),
                "timeout_interceptions": sum(
                    (row.get("failure_detail") or {}).get("exception_class") == "QueryTimeoutError"
                    for row in cases
                ),
                "vm_budget_interceptions": sum(
                    (row.get("failure_detail") or {}).get("exception_class") == "QueryBudgetError"
                    for row in cases
                ),
                "failed_cases": sum(not row["passed"] for row in cases),
            })
            serialized = output.read_text(encoding="utf-8")
            if '"cases"' in serialized or any(
                f'"{field}"' in serialized
                for field in ("question", "gold", "sql", "rows", "failure_detail")
            ):
                raise ValueError("aggregate report contains per-case or private fields")
        stable_outcomes = all(outcome == outcomes[0] for outcome in outcomes[1:])
        runner_hash = hashlib.sha256(
            (ROOT / "scripts/evaluate_s4_v3_product.py").read_bytes()
        ).hexdigest()
        reproducer_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        freezer_hash = hashlib.sha256((ROOT / "scripts/freeze_s4_v3.py").read_bytes()).hexdigest()
        seed_hash = hashlib.sha256((ROOT / "data/enterprise_seed.py").read_bytes()).hexdigest()
        return {
            "suite_id": manifest["suite_id"],
            "evidence_kind": "deterministic_ruleplanner_repeatability",
            "synthetic_only": True,
            "model_calls": 0,
            "case_count": 30,
            "counts": manifest["counts"],
            "numeric_metric_counts": {
                metric: sum(spec[1] == metric for spec in NUMERIC)
                for metric in sorted({spec[1] for spec in NUMERIC})
            },
            "order_count": 50_000,
            "seed": SEED,
            "limits": query_limits,
            "data_quality": {
                "row_counts": data_quality["row_counts"],
                "quality": data_quality["quality"],
            },
            "runs": run_reports,
            "all_runs_same_case_outcomes": stable_outcomes,
            "runner_source_sha256": runner_hash,
            "reproducer_source_sha256": reproducer_hash,
            "freezer_source_sha256": freezer_hash,
            "seed_source_sha256": seed_hash,
            "blind_sha256": manifest["blind_sha256"],
            "gold_sha256": manifest["gold_sha256"],
            "database_sha256": manifest["database_sha256"],
            "database_fingerprint": manifest["database_fingerprint"],
            "p95_ms_median": statistics.median(row["p95_ms"] for row in run_reports),
            "limitations": [
                "同一冻结合成数据与题集；五轮不是独立样本。",
                "RulePlanner 合成结果，不代表模型准确率或生产 SLA。",
                "VM 计数按 1,000 步采样。",
            ],
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        help="write aggregate report to this path; report contains no case payload")
    args = parser.parse_args()
    result = reproduce()
    serialized = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized, encoding="utf-8")
    print(serialized, end="")
