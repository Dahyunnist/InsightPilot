"""Fail-closed runner for the frozen S4 v3 model comparison.

Default mode is a zero-request preflight. Model execution requires --execute,
fresh balance evidence, and a per-run authorization marker supplied by caller.
"""
from __future__ import annotations

import argparse
from decimal import Decimal
import hashlib
import json
import math
import os
import statistics
import sqlite3
import sys
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from insightpilot.agent import InsightPilot
from insightpilot.config import Settings
from insightpilot.enterprise_evaluate import BudgetedPlanner, EvaluationBudget
from insightpilot.planner import PlanError, QueryPlan
from insightpilot.runner import MAX_VM_STEPS, QUERY_TIMEOUT_SECONDS
from scripts.evaluate_s4_v3_product import _oracle

PLAN = ROOT / "reports/s4-v3-model-eval-budget-plan-2026-12-02.json"
MANIFEST = ROOT / "evals/s4-v3-30-manifest.json"
BLIND = ROOT / "evals/s4-v3-30-blind.jsonl"
LEDGER = ROOT / "reports/model-experiment-cost-ledger.json"
INPUT_CAP_BYTES = 4000
INPUT_CAP_TOKENS = 4000
OUTPUT_CAP_TOKENS = 960
MAX_REQUESTS = 150
MAX_ROUNDS = 5
PEAK_INPUT_USD_PER_MILLION = 0.30
PEAK_OUTPUT_USD_PER_MILLION = 1.20
CONSERVATIVE_CNY_PER_USD = 7.5
PROJECT_CAP_USD = 15.0
MAX_CALLS_PER_CASE = 2
CASE_TIMEOUT_SECONDS = 30.0
MAX_REQUEST_TIMEOUT_SECONDS = 15.0
EXPECTED_OUTBOUND_FIELDS = ["question", "candidate_metrics", "allowed_metric_ids"]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def peak_reserve_usd() -> float:
    each = (INPUT_CAP_TOKENS * PEAK_INPUT_USD_PER_MILLION +
            OUTPUT_CAP_TOKENS * PEAK_OUTPUT_USD_PER_MILLION) / 1_000_000
    return round(MAX_REQUESTS * each, 8)


def reserve_for_scope(case_count: int, rounds: int) -> tuple[int, float]:
    if not isinstance(case_count, int) or case_count < 1 or rounds < 1 or rounds > MAX_ROUNDS:
        raise ValueError("invalid S4 run scope")
    max_requests = min(MAX_REQUESTS, case_count * MAX_CALLS_PER_CASE * rounds)
    each = (INPUT_CAP_TOKENS * PEAK_INPUT_USD_PER_MILLION +
            OUTPUT_CAP_TOKENS * PEAK_OUTPUT_USD_PER_MILLION) / 1_000_000
    return max_requests, round(max_requests * each, 8)


def build_run_plan(*, selected_case_ids: set[str] | None = None, rounds: int = MAX_ROUNDS,
                   semantic_cache_pair: bool = False, root: Path = ROOT) -> dict:
    """Build a deterministic, no-network plan suitable for approval by SHA-256."""
    _, manifest, cases, _, _, _ = _load_freeze(root)
    all_ids = {case["case_id"] for case in cases}
    selected = all_ids if selected_case_ids is None else set(selected_case_ids)
    if not selected or not selected <= all_ids:
        raise ValueError("S4 selected cases outside frozen set")
    if semantic_cache_pair and (rounds != 2 or selected != all_ids):
        raise ValueError("semantic-cache pair requires two rounds over all 30 frozen cases")
    model_name = os.environ.get("LLM_MODEL")
    if semantic_cache_pair and not model_name:
        raise ValueError("semantic-cache plan requires LLM_MODEL in the process environment")
    max_requests, reserve_usd = reserve_for_scope(len(selected), rounds)
    manifest_path = root / MANIFEST.relative_to(ROOT)
    blind_path = root / BLIND.relative_to(ROOT)
    ledger_path = root / LEDGER.relative_to(ROOT)
    payload = {
        "schema_version": 1,
        "suite_id": manifest["suite_id"],
        "manifest_sha256": _sha(manifest_path),
        "blind_sha256": _sha(blind_path),
        "gold_sha256": manifest["gold_sha256"],
        "database_sha256": manifest["database_sha256"],
        "selected_case_ids_sha256": hashlib.sha256("\n".join(sorted(selected)).encode("utf-8")).hexdigest(),
        "selected_case_count": len(selected),
        "rounds": rounds,
        "semantic_cache_mode": "shared_agent_cold_then_warm" if semantic_cache_pair else "isolated_agent_per_case",
        "max_provider_requests": max_requests,
        "peak_reserve_usd": reserve_usd,
        "project_cap_usd": PROJECT_CAP_USD,
        "max_calls_per_case": MAX_CALLS_PER_CASE,
        "input_token_cap": INPUT_CAP_TOKENS,
        "completion_token_cap": OUTPUT_CAP_TOKENS,
        "model": model_name or "unspecified_for_zero-call_plan",
        "gold_sent_to_provider": False,
        "database_rows_sql_and_query_results_sent_to_provider": False,
        "ledger_sha256": _sha(ledger_path),
        "runner_sha256": _sha(Path(__file__)),
    }
    plan_sha = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return {"status": "plan_ready_no_network", "plan": payload, "plan_sha256": plan_sha,
            "inference_calls": 0}


def _load_freeze(root: Path = ROOT) -> tuple[dict, dict, list[dict], Path, Path, Path]:
    plan = json.loads((root / PLAN.relative_to(ROOT)).read_text(encoding="utf-8"))
    manifest_path = root / MANIFEST.relative_to(ROOT)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    blind_path = root / BLIND.relative_to(ROOT)
    blind_bytes = blind_path.read_bytes()
    manifest_sha = _sha(manifest_path)
    if (plan.get("manifest_sha256") != manifest_sha or _sha(blind_path) != manifest.get("blind_sha256") or
            manifest.get("blind_sha256") != plan.get("blind_sha256")):
        raise ValueError("S4 blind hash mismatch")
    if (manifest.get("suite_id") != "s4-v3-30" or manifest.get("case_count") != 30 or
            manifest.get("counts") != {"numeric": 15, "ambiguity": 8, "refusal": 7} or
            manifest.get("synthetic_only") is not True or manifest.get("model_calls") != 0):
        raise ValueError("S4 manifest contract mismatch")
    cases = [json.loads(line) for line in blind_bytes.decode("utf-8").splitlines() if line.strip()]
    if len(cases) != 30 or len({case.get("case_id") for case in cases}) != 30 or any(
            set(case) != {"case_id", "question"} for case in cases):
        raise ValueError("S4 blind case contract mismatch")

    base = root.resolve()
    paths = {}
    for field in ("gold_path", "database_path", "labels_path"):
        candidate = (root / manifest[field]).resolve()
        if base not in candidate.parents:
            raise ValueError(f"S4 {field} escapes repository root")
        if field == "gold_path" and ".tmp" not in candidate.parts:
            raise ValueError("S4 gold must stay under local .tmp")
        paths[field] = candidate
        expected_key = {"gold_path": "gold_sha256", "database_path": "database_sha256",
                        "labels_path": "labels_sha256"}[field]
        if not candidate.is_file() or _sha(candidate) != manifest.get(expected_key):
            raise ValueError(f"S4 frozen artifact hash mismatch: {expected_key}")

    labels = json.loads(paths["labels_path"].read_text(encoding="utf-8"))
    counts = {kind: sum(value == kind for value in labels.values())
              for kind in ("numeric", "ambiguity", "refusal")}
    if len(labels) != 30 or counts != manifest["counts"] or set(labels) != {c["case_id"] for c in cases}:
        raise ValueError("S4 label map contract mismatch")
    plan_contract = (plan.get("status") == "planning_only_requires_fresh_preflight" and
                     plan.get("manifest_sha256") == _sha(manifest_path) and
                     plan.get("model_calls") == 0 and plan.get("case_count") == 30 and plan.get("rounds") == 5 and
                     plan.get("max_requests") == MAX_REQUESTS and
                     plan.get("per_request_cap") == {"input_bytes": INPUT_CAP_BYTES,
                         "input_tokens_assumed_max": INPUT_CAP_TOKENS,
                         "completion_tokens": OUTPUT_CAP_TOKENS} and
                     plan.get("request_policy") == {"max_calls_per_case": MAX_CALLS_PER_CASE,
                         "max_wall_seconds_per_case": CASE_TIMEOUT_SECONDS,
                         "max_seconds_per_request": MAX_REQUEST_TIMEOUT_SECONDS} and
                     abs(float(plan.get("peak_reserve_usd", -1)) - peak_reserve_usd()) < 1e-9 and
                     plan.get("project_cap_usd") == PROJECT_CAP_USD and
                     plan.get("pricing_usd_per_million") == {"input_peak": PEAK_INPUT_USD_PER_MILLION,
                         "output_peak": PEAK_OUTPUT_USD_PER_MILLION,
                         "source": "https://api-docs.deepseek.com/quick_start/pricing/"} and
                     plan.get("remaining_cap_after_reserve_usd") is None)
    if not plan_contract:
        raise ValueError("S4 budget plan contract mismatch")
    with sqlite3.connect(paths["database_path"].resolve().as_uri() + "?mode=ro", uri=True) as db:
        identity = dict(db.execute(
            "SELECT key,value FROM data_meta WHERE key IN ('data_fingerprint','order_count')"))
    if (identity.get("data_fingerprint") != manifest.get("database_fingerprint") or
            int(identity.get("order_count", 0)) != 50000):
        raise ValueError("S4 frozen database identity mismatch")
    return plan, manifest, cases, paths["gold_path"], paths["database_path"], paths["labels_path"]


def _ledger_preflight(path: Path) -> dict:
    ledger = json.loads(path.read_text(encoding="utf-8"))
    cap = float(ledger.get("cap_usd", 0))
    booked = float(ledger.get("booked_usage_and_reserves_usd", float("inf")))
    remainder = cap - booked
    return {"snapshot_cap_usd": cap, "snapshot_booked_usage_and_reserves_usd": booked,
            "snapshot_arithmetic_remainder_usd": round(remainder, 8),
            "snapshot_timestamp": None,
            "sufficient_by_snapshot_arithmetic": remainder + 1e-12 >= peak_reserve_usd(),
            "freshness": "unknown_timestamp_not_live_balance"}


def _assess_provider_balance(payload: dict, required_usd: float) -> dict:
    rows = payload.get("balance_infos") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("is_available") is not True or not isinstance(rows, list):
        raise ValueError("provider balance unavailable")
    balances = {}
    for row in rows:
        if isinstance(row, dict) and row.get("currency") in {"USD", "CNY"}:
            try:
                amount = float(row.get("total_balance") or 0)
            except (TypeError, ValueError):
                continue
            if math.isfinite(amount) and amount >= 0:
                balances[row["currency"]] = amount
    available_usd = balances.get("USD", 0.0)
    currency = "USD"
    if available_usd < required_usd:
        available_cny = balances.get("CNY", 0.0)
        available_usd = available_cny / CONSERVATIVE_CNY_PER_USD
        currency = "CNY"
    if not math.isfinite(available_usd):
        raise ValueError("provider balance malformed")
    return {"available_usd": available_usd, "required_usd": required_usd,
            "currency_checked": currency,
            "sufficient": available_usd + 1e-9 >= required_usd}


def _provider_balance(settings: Settings, required_usd: float) -> dict:
    origin = f"{urlparse(settings.base_url).scheme}://{urlparse(settings.base_url).netloc}"
    request = Request(origin + "/user/balance",
                      headers={"Authorization": "Bearer " + settings.api_key,
                               "Accept": "application/json"}, method="GET")
    with urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return {"checked_at_utc": datetime.now(timezone.utc).isoformat(),
            **_assess_provider_balance(payload, required_usd)}


def _settings_from_environment() -> Settings:
    """Use process environment only. Never load or inspect .env in this runner."""
    missing = [name for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL") if not os.environ.get(name)]
    if missing:
        raise ValueError("missing model configuration in process environment")
    try:
        timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", str(MAX_REQUEST_TIMEOUT_SECONDS)))
    except ValueError:
        raise ValueError("invalid timeout setting") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("invalid timeout setting")
    return Settings(api_key=os.environ["LLM_API_KEY"], base_url=os.environ["LLM_BASE_URL"].rstrip("/"),
                    model=os.environ["LLM_MODEL"], timeout_seconds=timeout,
                    max_completion_tokens=OUTPUT_CAP_TOKENS, database_path=ROOT / ".tmp/s4-v3-30/enterprise-50k-250k.sqlite")


class S4BudgetedPlanner(BudgetedPlanner):
    def __init__(self, settings: Settings, budget: EvaluationBudget):
        super().__init__(settings, budget)
        self.max_prompt_bytes_per_call = INPUT_CAP_BYTES
        self.case_deadline = 0.0
        self.case_calls = 0

    def begin_case(self) -> None:
        self.case_deadline = time.monotonic() + CASE_TIMEOUT_SECONDS
        self.case_calls = 0

    def _complete(self, question: str, candidates: list[str], allowed_metric_ids: list[str]) -> dict:
        if self.case_calls >= MAX_CALLS_PER_CASE:
            raise PlanError("S4 per-case model request budget exhausted")
        remaining = self.case_deadline - time.monotonic()
        if remaining <= 0:
            raise PlanError("S4 per-case wall timeout exceeded")
        self.case_calls += 1
        original_settings = self.settings
        self.settings = replace(original_settings,
                                timeout_seconds=min(original_settings.timeout_seconds,
                                                    MAX_REQUEST_TIMEOUT_SECONDS, remaining))
        try:
            return super()._complete(question, candidates, allowed_metric_ids)
        finally:
            self.settings = original_settings


class S4EvaluationBudget(EvaluationBudget):
    """Use decimal request accounting so all 150 reserved slots fit exactly."""

    def __init__(self, *, cap_usd: float, max_calls: int, prompt_tokens: int,
                 completion_tokens: int, reserved_calls: int = 0,
                 reservation_hook=None, usage_hook=None):
        super().__init__(cap_usd, max_calls, prompt_tokens, completion_tokens)
        self.reservation_hook = reservation_hook
        self.usage_hook = usage_hook
        self.calls = reserved_calls
        self.reserved_usd = float(Decimal(str(self.per_call_usd)) * reserved_calls)
        # Count every persisted reservation at worst-case price across a crash.
        self.estimated_usd = self.reserved_usd

    def reserve(self) -> None:
        next_calls = self.calls + 1
        next_reserve = Decimal(str(self.per_call_usd)) * next_calls
        if next_calls > MAX_REQUESTS or next_reserve > Decimal(str(self.cap_usd)):
            raise RuntimeError("S4 model request budget exhausted before request")
        if self.reservation_hook:
            self.reservation_hook(next_calls)
        self.calls = next_calls
        self.reserved_usd = float(next_reserve)

    def record(self, usage: dict | None) -> None:
        super().record(usage)
        if self.usage_hook:
            self.usage_hook(self.calls, self.estimated_usd)


def _write_checkpoint(path: Path, checkpoint: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    payload = dict(checkpoint)
    payload.pop("checkpoint_sha256", None)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload["checkpoint_sha256"] = hashlib.sha256(canonical).hexdigest()
    temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
                         encoding="utf-8")
    os.replace(temporary, path)


def _checkpoint_contract(manifest: dict, manifest_path: Path, authorization_id: str,
                         case_ids: set[str], rounds: int, *, semantic_cache_pair: bool = False) -> dict:
    return {"schema_version": 1, "suite_id": manifest["suite_id"],
            "authorization_sha256": hashlib.sha256(authorization_id.encode("utf-8")).hexdigest(),
            "manifest_sha256": _sha(manifest_path),
            "selected_case_ids_sha256": hashlib.sha256("\n".join(sorted(case_ids)).encode("utf-8")).hexdigest(),
            "rounds": rounds,
            "semantic_cache_pair": semantic_cache_pair,
            "blind_sha256": manifest["blind_sha256"], "gold_sha256": manifest["gold_sha256"],
            "database_sha256": manifest["database_sha256"]}


def _restore_semantic_cache(core: InsightPilot, cases: list[dict], cold_results: dict) -> None:
    """Rebuild warm plans from private checkpoint results after a process restart."""
    for case in cases:
        result = cold_results.get(case["case_id"])
        if not isinstance(result, dict) or result.get("status") != "answered" or result.get("cache_hit") is not False:
            continue
        plan_data = result.get("plan") or {}
        metric_id = (result.get("metric") or {}).get("id")
        data_version = result.get("data_version")
        if (not metric_id or not isinstance(data_version, str) or not data_version
                or not all(plan_data.get(key) for key in ("start_date_inclusive", "end_date_exclusive"))):
            continue
        plan = QueryPlan(
            metric_id=metric_id,
            start_date=plan_data["start_date_inclusive"],
            end_date=plan_data["end_date_exclusive"],
            region=plan_data.get("region"),
            dimension=plan_data.get("dimension"),
            periods=tuple(tuple(period) for period in plan_data.get("periods", [])),
            metric_version=plan_data.get("metric_version"),
        )
        core.semantic_cache.put(
            case["question"], plan, tenant_id=core.tenant_id, permission_scope=(),
            authorized_region=None, data_version=data_version,
            data_fingerprint=result.get("data_fingerprint"),
            catalog_version=core.semantic_model["catalog_version"],
        )


def _round_cache_summary(results: dict, *, per_call_usd: float) -> dict:
    rows = list(results.values())
    model_calls = sum(int(row.get("model_call_count", 0)) for row in rows)
    cache_hits = sum(row.get("cache_hit") is True for row in rows)
    analysis_latencies = [row["elapsed_ms"] for row in rows
                          if isinstance(row.get("elapsed_ms"), (int, float))]
    provider_latencies = [call["latency_ms"] for row in rows for call in row.get("model_calls", [])
                          if isinstance(call, dict) and isinstance(call.get("latency_ms"), (int, float))]
    usage_records = [call.get("usage") for row in rows for call in row.get("model_calls", [])
                     if isinstance(call, dict)]
    missing_usage = sum(not isinstance(usage, dict) or
                        not isinstance(usage.get("prompt_tokens"), int) or
                        not isinstance(usage.get("completion_tokens"), int)
                        for usage in usage_records)
    prompt_tokens = sum(usage.get("prompt_tokens", 0) for usage in usage_records if isinstance(usage, dict))
    completion_tokens = sum(usage.get("completion_tokens", 0) for usage in usage_records if isinstance(usage, dict))
    observed_cost = None if missing_usage else round(
        prompt_tokens * PEAK_INPUT_USD_PER_MILLION / 1_000_000 +
        completion_tokens * PEAK_OUTPUT_USD_PER_MILLION / 1_000_000, 8)
    return {
        "analysis_count": len(rows),
        "cache_hits": cache_hits,
        "cache_hit_rate": round(cache_hits / len(rows), 4) if rows else None,
        "model_calls": model_calls,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "missing_usage_call_count": missing_usage,
        "observed_cost_estimate_usd": observed_cost,
        "cost_upper_bound_usd": round(model_calls * per_call_usd, 8),
        "median_analysis_latency_ms": round(statistics.median(analysis_latencies), 3)
        if analysis_latencies else None,
        "median_provider_latency_ms": round(statistics.median(provider_latencies), 3)
        if provider_latencies else None,
    }


def _load_checkpoint(path: Path, contract: dict, case_ids: set[str], *, resume: bool,
                     rounds: int, max_requests: int) -> dict:
    if not path.exists():
        if resume:
            raise ValueError("resume checkpoint missing")
        return {**contract, "reserved_calls": 0, "estimated_usd": 0.0, "case_results": {}}
    if not resume:
        raise ValueError("checkpoint exists; use --resume or choose a new checkpoint path")
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    stored_digest = checkpoint.pop("checkpoint_sha256", None)
    canonical = json.dumps(checkpoint, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if stored_digest != hashlib.sha256(canonical).hexdigest():
        raise ValueError("resume checkpoint digest invalid")
    checkpoint["checkpoint_sha256"] = stored_digest
    if any(checkpoint.get(key) != value for key, value in contract.items()):
        raise ValueError("resume checkpoint frozen identity or authorization mismatch")
    reserved = checkpoint.get("reserved_calls")
    results = checkpoint.get("case_results")
    if (not isinstance(reserved, int) or reserved < 0 or reserved > max_requests or
            not isinstance(results, dict)):
        raise ValueError("resume checkpoint shape invalid")
    for round_key, round_results in results.items():
        if (round_key not in {str(i) for i in range(rounds)} or not isinstance(round_results, dict) or
                not set(round_results) <= case_ids or not all(isinstance(row, dict) for row in round_results.values())):
            raise ValueError("resume checkpoint case map invalid")
    for index in range(1, rounds):
        if str(index) in results and len(results.get(str(index - 1), {})) != len(case_ids):
            raise ValueError("resume checkpoint rounds are not sequential")
    return checkpoint


def _validate_fresh_ledger_evidence(evidence: dict, required_usd: float | None = None) -> float:
    try:
        checked_at = datetime.fromisoformat(str(evidence.get("checked_at_utc", "")).replace("Z", "+00:00"))
        remaining = float(evidence.get("remaining_usd", float("nan")))
    except (TypeError, ValueError):
        raise ValueError("fresh project-ledger evidence missing or malformed") from None
    age = (datetime.now(timezone.utc) - checked_at.astimezone(timezone.utc)).total_seconds()
    required = peak_reserve_usd() if required_usd is None else required_usd
    if (age < 0 or age > 300 or not math.isfinite(remaining) or
            remaining < required or remaining > PROJECT_CAP_USD):
        raise ValueError("fresh project-ledger evidence missing, stale, or outside cap/reserve")
    return remaining


def _cli_output_path(root: Path, requested: Path) -> Path:
    resolved = (root / requested).resolve()
    temp_root = (root / ".tmp").resolve()
    if temp_root not in resolved.parents:
        raise ValueError("runner output must stay under repository .tmp")
    return resolved


def _score(case: dict, kind: str, spec: dict | None, result: dict, database: Path) -> bool:
    expected_status = {"numeric": "answered", "ambiguity": "clarify", "refusal": "refused"}[kind]
    if result.get("status") != expected_status:
        return False
    if kind != "numeric":
        return True
    plan = result.get("plan") or {}
    if (plan.get("start_date_inclusive") != spec["start"] or
            plan.get("end_date_exclusive") != spec["end_exclusive"] or
            plan.get("dimension") != spec["dimension"] or plan.get("region") != spec.get("region")):
        return False
    expected = _oracle(database, spec)
    metric = spec["metric"]
    if metric == "approved_refund_order_rate":
        expected_rows = [{"group_value": row["group_value"], "numerator": row["refunded_orders"],
                          "denominator": row["paid_orders"]} for row in expected]
        actual_rows = [{"group_value": row.get("group_value"), "numerator": row.get("numerator"),
                        "denominator": row.get("denominator")} for row in result.get("rows", [])]
    elif metric == "approved_refund_amount_rate":
        expected_rows = [{"group_value": row["group_value"], "numerator_cents": row["approved_refund_cents"],
                          "denominator_cents": row["paid_cents"]} for row in expected]
        actual_rows = [{"group_value": row.get("group_value"), "numerator_cents": row.get("numerator_cents"),
                        "denominator_cents": row.get("denominator_cents")} for row in result.get("rows", [])]
    else:
        return False
    return (result.get("verification", {}).get("passed") is True and
            result.get("metric", {}).get("id") == metric and actual_rows == expected_rows)


def _public_report(plan: dict, manifest: dict, manifest_path: Path, blind_path: Path,
                   ledger: dict, *, status: str, calls: int = 0, completed_rounds: int = 0,
                   passed: list[int] | None = None, balance: dict | None = None,
                   failure_class: str | None = None, rounds_planned: int = MAX_ROUNDS,
                   maximum_requests: int = MAX_REQUESTS, reserve_usd: float | None = None,
                   selected_case_count: int = 30) -> dict:
    reserve = peak_reserve_usd() if reserve_usd is None else reserve_usd
    return {"schema_version": 1, "suite_id": manifest["suite_id"], "status": status,
            "evidence_kind": "model_runner_preflight_or_aggregate_only",
            "manifest_sha256": _sha(manifest_path), "blind_sha256": _sha(blind_path),
            "gold_sha256": manifest["gold_sha256"], "database_sha256": manifest["database_sha256"],
            "counts": manifest["counts"], "selected_case_count": selected_case_count,
            "rounds_planned": rounds_planned,
            "rounds_completed": completed_rounds, "maximum_requests": maximum_requests,
            "actual_requests": calls, "peak_reserve_usd": reserve,
            "project_cap_usd": PROJECT_CAP_USD, "ledger_snapshot": ledger,
            "provider_balance": balance or {"status": "not_checked"},
            "input_fields": EXPECTED_OUTBOUND_FIELDS,
            "excluded_from_outbound": ["gold", "database_rows", "SQL", "query_results", "API key"],
            "gold_access": "hash checked before requests; contents opened by local scorer after all responses",
            "request_limits": {"max_calls_per_case": MAX_CALLS_PER_CASE,
                               "max_wall_seconds_per_case": CASE_TIMEOUT_SECONDS,
                               "max_seconds_per_request": MAX_REQUEST_TIMEOUT_SECONDS},
            "query_limits": {"timeout_seconds": QUERY_TIMEOUT_SECONDS, "max_vm_steps": MAX_VM_STEPS},
            "passed_per_round": passed or [], "scored_per_round": [], "failure_class": failure_class,
            "model_calls": calls, "runner_source_sha256": _sha(Path(__file__))}


def preflight(root: Path = ROOT) -> dict:
    plan, manifest, _, _, _, _ = _load_freeze(root)
    manifest_path = root / MANIFEST.relative_to(ROOT)
    blind_path = root / BLIND.relative_to(ROOT)
    ledger = _ledger_preflight(root / LEDGER.relative_to(ROOT))
    status = "blocked_fresh_balance_and_authorization_required"
    return _public_report(plan, manifest, manifest_path, blind_path, ledger, status=status)


def sanitized_preflight_contract(report: dict) -> dict:
    """Public-safe preflight summary; omit spend history and any balance amount."""
    return {"schema_version": 1, "suite_id": report["suite_id"], "status": report["status"],
            "manifest_sha256": report["manifest_sha256"], "blind_sha256": report["blind_sha256"],
            "gold_sha256": report["gold_sha256"], "database_sha256": report["database_sha256"],
            "counts": report["counts"], "rounds_planned": report["rounds_planned"],
            "maximum_requests": report["maximum_requests"], "actual_requests": 0,
            "request_caps": {"input_bytes": INPUT_CAP_BYTES, "input_tokens_assumed_max": INPUT_CAP_TOKENS,
                             "completion_tokens": OUTPUT_CAP_TOKENS},
            "peak_reserve_usd": peak_reserve_usd(), "project_cap_usd": PROJECT_CAP_USD,
            "ledger_freshness": "unknown_timestamp_not_verified_for_execution",
            "provider_balance": "not_checked", "authorization": "not_granted_for_new_30x5_run",
            "outbound_user_fields": EXPECTED_OUTBOUND_FIELDS,
            "excluded_from_outbound": ["gold", "database_rows", "SQL", "query_results", "API key"],
            "gold_access": "hash checked before requests; contents opened by local scorer after all responses",
            "request_limits": {"max_calls_per_case": MAX_CALLS_PER_CASE,
                               "max_wall_seconds_per_case": CASE_TIMEOUT_SECONDS,
                               "max_seconds_per_request": MAX_REQUEST_TIMEOUT_SECONDS},
            "model_calls": 0, "runner_source_sha256": report["runner_source_sha256"]}


def sanitized_run_report(report: dict) -> dict:
    """Remove balance and ledger amounts while retaining pass/fail budget evidence."""
    safe = dict(report)
    safe["ledger_snapshot"] = {"cap_usd": PROJECT_CAP_USD,
                               "freshness": "current evidence supplied and checked"}
    balance = report.get("provider_balance") or {}
    safe["provider_balance"] = {"checked_at_utc": balance.get("checked_at_utc"),
                                "sufficient": balance.get("sufficient") is True,
                                "required_usd": report.get("peak_reserve_usd", peak_reserve_usd())}
    safe["project_ledger_reserve_satisfied"] = True
    safe.pop("fresh_project_ledger_remaining_usd", None)
    return safe


def evaluate(root: Path, settings: Settings, balance: dict, output: Path,
             ledger_evidence: dict, *, authorization_id: str,
             checkpoint_path: Path, resume: bool = False,
             planner_factory=S4BudgetedPlanner, selected_case_ids: set[str] | None = None,
             rounds: int = MAX_ROUNDS, semantic_cache_pair: bool = False,
             approval_plan_sha256: str | None = None) -> dict:
    """Execute only when called explicitly; reports aggregate counts, never case payloads."""
    plan, manifest, cases, gold_path, database, labels_path = _load_freeze(root)
    manifest_path = root / MANIFEST.relative_to(ROOT)
    blind_path = root / BLIND.relative_to(ROOT)
    ledger = _ledger_preflight(root / LEDGER.relative_to(ROOT))
    if rounds < 1 or rounds > MAX_ROUNDS:
        raise ValueError("S4 rounds outside allowed range")
    all_cases = list(cases)
    all_case_ids = {case["case_id"] for case in all_cases}
    selected = all_case_ids if selected_case_ids is None else set(selected_case_ids)
    if not selected or not selected <= all_case_ids:
        raise ValueError("S4 selected cases outside frozen set")
    if semantic_cache_pair and (rounds != 2 or selected != all_case_ids):
        raise ValueError("semantic-cache pair requires two rounds over all 30 frozen cases")
    run_plan = build_run_plan(selected_case_ids=selected, rounds=rounds,
                              semantic_cache_pair=semantic_cache_pair, root=root)
    if approval_plan_sha256 is not None and approval_plan_sha256 != run_plan["plan_sha256"]:
        raise ValueError("run plan changed after approval preflight")
    if semantic_cache_pair and approval_plan_sha256 != run_plan["plan_sha256"]:
        raise ValueError("semantic-cache pair requires a matching approved plan SHA-256")
    cases = [case for case in cases if case["case_id"] in selected]
    max_requests, reserve_usd = reserve_for_scope(len(cases), rounds)
    fresh_remaining = _validate_fresh_ledger_evidence(ledger_evidence, reserve_usd)
    if not balance.get("sufficient") or float(balance.get("available_usd", 0)) < reserve_usd:
        raise ValueError("fresh provider balance does not cover frozen reserve")
    if output.exists():
        raise FileExistsError("refusing to overwrite evaluation report")
    settings = Settings(settings.api_key, settings.base_url, settings.model, settings.timeout_seconds,
                        OUTPUT_CAP_TOKENS, database)
    labels = json.loads(labels_path.read_text(encoding="utf-8"))

    case_ids = {case["case_id"] for case in cases}
    checkpoint_contract = _checkpoint_contract(manifest, manifest_path, authorization_id, case_ids, rounds,
                                               semantic_cache_pair=semantic_cache_pair)
    checkpoint = _load_checkpoint(checkpoint_path, checkpoint_contract, case_ids, resume=resume,
                                  rounds=rounds, max_requests=max_requests)
    if not checkpoint_path.exists():
        _write_checkpoint(checkpoint_path, checkpoint)

    def persist_reservation(calls: int) -> None:
        checkpoint["reserved_calls"] = calls
        per_call = (INPUT_CAP_TOKENS * PEAK_INPUT_USD_PER_MILLION +
                    OUTPUT_CAP_TOKENS * PEAK_OUTPUT_USD_PER_MILLION) / 1_000_000
        checkpoint["estimated_usd"] = round(calls * per_call, 8)
        _write_checkpoint(checkpoint_path, checkpoint)

    def persist_usage(calls: int, estimated: float) -> None:
        checkpoint["reserved_calls"] = calls
        checkpoint["estimated_usd"] = round(max(estimated, checkpoint.get("estimated_usd", 0.0)), 8)
        _write_checkpoint(checkpoint_path, checkpoint)

    budget = S4EvaluationBudget(cap_usd=reserve_usd, max_calls=max_requests,
                                prompt_tokens=INPUT_CAP_TOKENS, completion_tokens=OUTPUT_CAP_TOKENS,
                                reserved_calls=checkpoint["reserved_calls"],
                                reservation_hook=persist_reservation, usage_hook=persist_usage)
    shared_planner = planner_factory(settings, budget) if semantic_cache_pair else None
    shared_core = InsightPilot(shared_planner, database, tracer=None) if semantic_cache_pair else None
    if semantic_cache_pair and resume:
        _restore_semantic_cache(shared_core, cases, checkpoint["case_results"].get("0", {}))
    passed_per_round = []
    scored_per_round = []
    completed_rounds = 0
    failure_class = None
    for round_index in range(rounds):
        round_results = checkpoint["case_results"].setdefault(str(round_index), {})
        try:
            for case in cases:
                if case["case_id"] in round_results:
                    continue
                if budget.calls >= max_requests:
                    raise RuntimeError("S4 model request budget exhausted")
                planner = shared_planner if semantic_cache_pair else planner_factory(settings, budget)
                if hasattr(planner, "begin_case"):
                    planner.begin_case()
                core = shared_core if semantic_cache_pair else InsightPilot(planner, database, tracer=None)
                result = core.analyze(case["question"])
                round_results[case["case_id"]] = result
                _write_checkpoint(checkpoint_path, checkpoint)
        except Exception as exc:  # Keep an aggregate failure artifact; never serialize response bodies.
            failure_class = type(exc).__name__
            break
        if len(round_results) == len(cases):
            completed_rounds += 1
    all_answers = []
    for round_index in range(rounds):
        round_results = checkpoint["case_results"].get(str(round_index), {})
        answer_round = [(case["case_id"], round_results[case["case_id"]])
                        for case in cases if case["case_id"] in round_results]
        if answer_round:
            all_answers.append(answer_round)
    # Gold is opened only after all attempted model responses have ended.
    if any(all_answers):
        if _sha(gold_path) != manifest["gold_sha256"]:
            failure_class = "FrozenGoldHashMismatch"
            all_answers = []
        else:
            gold_rows = json.loads(gold_path.read_text(encoding="utf-8"))
            specs = {row["case_id"]: row for row in gold_rows}
            numeric_ids = {case["case_id"] for case in all_cases if labels[case["case_id"]] == "numeric"}
            if len(gold_rows) != 15 or set(specs) != numeric_ids:
                failure_class = "FrozenGoldCaseMapMismatch"
                all_answers = []
            for answer_round in all_answers:
                scored = []
                try:
                    for case_id, result in answer_round:
                        case = next(item for item in cases if item["case_id"] == case_id)
                        kind = labels[case_id]
                        scored.append(_score(case, kind, specs.get(case_id), result, database))
                except Exception as exc:
                    failure_class = type(exc).__name__
                passed_per_round.append(sum(scored))
                scored_per_round.append(len(scored))
    expected_artifacts = {"blind_sha256": manifest["blind_sha256"],
                          "gold_sha256": manifest["gold_sha256"],
                          "database_sha256": manifest["database_sha256"]}
    _, current_manifest, _, _, _, _ = _load_freeze(root)
    if any(current_manifest[key] != value for key, value in expected_artifacts.items()):
        failure_class = "frozen_artifact_changed_during_run"
    status = "completed" if failure_class is None and completed_rounds == rounds else "partial"
    report = _public_report(plan, manifest, manifest_path, blind_path, ledger, status=status,
                            calls=budget.calls, completed_rounds=completed_rounds,
                            passed=passed_per_round, balance=balance, failure_class=failure_class,
                            rounds_planned=rounds, maximum_requests=max_requests,
                            reserve_usd=reserve_usd, selected_case_count=len(cases))
    report["plan_sha256"] = run_plan["plan_sha256"]
    report["semantic_cache_mode"] = run_plan["plan"]["semantic_cache_mode"]
    report["fresh_project_ledger_remaining_usd"] = round(fresh_remaining, 8)
    report["scored_per_round"] = scored_per_round
    report["peak_list_price_estimate_usd"] = round(budget.estimated_usd, 8)
    if semantic_cache_pair:
        cache_rounds = [_round_cache_summary(checkpoint["case_results"].get(str(index), {}),
                                             per_call_usd=budget.per_call_usd)
                        for index in range(rounds)]
        report["semantic_cache_comparison"] = {
            "cold_round": cache_rounds[0],
            "warm_round": cache_rounds[1],
            "model_calls_saved": max(0, cache_rounds[0]["model_calls"] - cache_rounds[1]["model_calls"]),
            "observed_cost_savings_usd": (
                round(cache_rounds[0]["observed_cost_estimate_usd"] -
                      cache_rounds[1]["observed_cost_estimate_usd"], 8)
                if cache_rounds[0]["observed_cost_estimate_usd"] is not None and
                cache_rounds[1]["observed_cost_estimate_usd"] is not None else None
            ),
            "method": "same InsightPilot instance; cold pass then replay same 30 questions and scope",
        }
    report = sanitized_run_report(report)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="write zero-call preflight report")
    parser.add_argument("--check-balance", action="store_true", help="read provider balance only; no inference")
    parser.add_argument("--plan-only", action="store_true", help="print a deterministic plan and its approval SHA; no network calls")
    parser.add_argument("--execute", action="store_true", help="run model evaluation after explicit approval")
    parser.add_argument("--semantic-cache-pair", action="store_true",
                        help="run cold and warm rounds through one shared agent cache; requires all 30 cases and --rounds 2")
    parser.add_argument("--authorization-id", help="human approval reference for this exact frozen run scope")
    parser.add_argument("--case-ids", nargs="+", help="optional subset of frozen case IDs")
    parser.add_argument("--rounds", type=int, default=MAX_ROUNDS, help="rounds to run, 1-5")
    parser.add_argument("--ledger-remaining-usd", type=float,
                        help="fresh sanitized project-ledger remainder supplied by trusted operator")
    parser.add_argument("--ledger-checked-at-utc", help="timestamp for supplied ledger remainder")
    parser.add_argument("--checkpoint", type=Path, help="private .tmp checkpoint for resumable run")
    parser.add_argument("--resume", action="store_true", help="resume matching private checkpoint")
    parser.add_argument("--output", type=Path, default=Path(".tmp/s4-v3-model-eval-dry-run.json"))
    args = parser.parse_args()
    if args.execute and not args.authorization_id:
        parser.error("--execute requires --authorization-id")
    if args.authorization_id is not None and (not args.authorization_id.strip() or len(args.authorization_id) > 128):
        parser.error("--authorization-id must contain 1-128 characters")
    if args.resume and not args.execute:
        parser.error("--resume requires --execute")
    if args.semantic_cache_pair and args.rounds != 2:
        parser.error("--semantic-cache-pair requires --rounds 2")
    _, _, frozen_cases, _, _, _ = _load_freeze(ROOT)
    frozen_ids = {case["case_id"] for case in frozen_cases}
    selected_ids = frozen_ids if args.case_ids is None else set(args.case_ids)
    if not selected_ids or not selected_ids <= frozen_ids:
        parser.error("--case-ids must be a non-empty subset of the frozen suite")
    try:
        run_plan = build_run_plan(selected_case_ids=selected_ids, rounds=args.rounds,
                                  semantic_cache_pair=args.semantic_cache_pair)
    except ValueError as exc:
        parser.error(str(exc))
    required_reserve = run_plan["plan"]["peak_reserve_usd"]
    if args.plan_only:
        print(json.dumps(run_plan, ensure_ascii=True, indent=2))
        return 0
    if args.execute:
        if args.rounds < 1 or args.rounds > MAX_ROUNDS:
            parser.error(f"--rounds must be 1-{MAX_ROUNDS}")
        if args.semantic_cache_pair and args.authorization_id != run_plan["plan_sha256"]:
            parser.error("--semantic-cache-pair authorization-id must equal the displayed plan SHA-256")
        if args.ledger_remaining_usd is None or not args.ledger_checked_at_utc:
            parser.error("--execute requires fresh --ledger-remaining-usd and --ledger-checked-at-utc")
        ledger_evidence = {"remaining_usd": args.ledger_remaining_usd,
                           "checked_at_utc": args.ledger_checked_at_utc}
        _validate_fresh_ledger_evidence(ledger_evidence, required_reserve)
        settings = _settings_from_environment()
        balance = _provider_balance(settings, required_reserve)
        if not balance["sufficient"]:
            raise SystemExit("provider balance below reserve; no model request sent")
        checkpoint_default = Path(".tmp") / ("s4-v3-model-eval-" +
                             hashlib.sha256(args.authorization_id.encode("utf-8")).hexdigest()[:12] +
                             ".checkpoint.json")
        checkpoint_path = _cli_output_path(ROOT, args.checkpoint or checkpoint_default)
        report = evaluate(ROOT, settings, balance, _cli_output_path(ROOT, args.output), ledger_evidence,
                          authorization_id=args.authorization_id, checkpoint_path=checkpoint_path,
                           resume=args.resume, selected_case_ids=selected_ids, rounds=args.rounds,
                          semantic_cache_pair=args.semantic_cache_pair,
                          approval_plan_sha256=run_plan["plan_sha256"])
    else:
        report = preflight(ROOT)
        report["plan_sha256"] = run_plan["plan_sha256"]
        report["semantic_cache_mode"] = run_plan["plan"]["semantic_cache_mode"]
        report["maximum_requests"] = run_plan["plan"]["max_provider_requests"]
        report["peak_reserve_usd"] = run_plan["plan"]["peak_reserve_usd"]
        if args.check_balance:
            settings = _settings_from_environment()
            report["provider_balance"] = _provider_balance(settings, required_reserve)
        report_path = _cli_output_path(ROOT, args.output)
        if report_path.exists():
            raise SystemExit("refusing to overwrite report")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
