"""Reproduce five S4 v3 synthetic RulePlanner runs in an isolated temp root."""
from __future__ import annotations

import hashlib
import json
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.evaluate_s4_v3_product import run
from scripts.freeze_s4_v3 import freeze


def reproduce() -> dict:
    with tempfile.TemporaryDirectory(prefix="s4-v3-repro-") as directory:
        root = Path(directory)
        manifest = freeze(root)
        outcomes = []
        run_reports = []
        for index in range(5):
            output = root / f"aggregate-{index + 1}.json"
            report = run(root, output)
            outcomes.append({
                row["case_id"]: (row["status"], row["status_passed"],
                                 row["oracle_passed"], row["passed"])
                for row in report["cases"]
            })
            run_reports.append({
                "run": index + 1,
                "passed": report["passed"],
                "numeric_oracle_passed": report["numeric_oracle_passed"],
                "p95_ms": report["latency_ms"]["p95_nearest_rank"],
            })
            serialized = output.read_text(encoding="utf-8")
            if '"cases"' in serialized or any(
                f'"{field}"' in serialized
                for field in ("question", "gold", "sql", "rows", "failure_detail")
            ):
                raise ValueError("aggregate report contains per-case or private fields")
        if not all(outcome == outcomes[0] for outcome in outcomes[1:]):
            raise ValueError("five RulePlanner runs produced different case outcomes")
        runner_hash = hashlib.sha256(
            (ROOT / "scripts/evaluate_s4_v3_product.py").read_bytes()
        ).hexdigest()
        return {
            "suite_id": manifest["suite_id"],
            "evidence_kind": "deterministic_ruleplanner_repeatability",
            "synthetic_only": True,
            "model_calls": 0,
            "case_count": 30,
            "counts": manifest["counts"],
            "runs": run_reports,
            "all_runs_same_case_outcomes": True,
            "runner_source_sha256": runner_hash,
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
    print(json.dumps(reproduce(), ensure_ascii=False, indent=2))
