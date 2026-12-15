"""S1 analysis state flow: preflight, retrieve, plan, compile, execute, explain."""

from __future__ import annotations

import re
import hashlib
from copy import deepcopy
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

from .metrics import metrics_from_semantic_model
from .planner import NeedsClarification, OpenAICompatiblePlanner, PlanError
from .query_engine import QueryEngine, SQLiteQueryEngine
from .runner import QueryCancelledError, QueryExecutionError
from .semantic_cache import SemanticPlanCache
from .semantic_model import load_semantic_model, validate_semantic_model
from .sql import compile_query
from .tracing import finish_analysis_span, get_tracer, set_span_attribute, start_span, write_jsonl_trace
from .verification import verify_result

_DEFAULT_TRACER = object()


def _visualization(plan, rows: list[dict], result_unit: str) -> dict | None:
    if plan.dimension is None or not rows:
        return None
    if "value" in rows[0]:
        if result_unit == "mixed":
            return None
        value_key, unit = "value", result_unit
    elif "amount_cents" in rows[0]:
        value_key, unit = "amount_cents", "cents"
    else:
        value_key, unit = "numerator_cents", "cents"
    return {
        "type": "line" if plan.dimension in ("month_utc", "refund_day_utc") else "bar",
        "x": {"field": "group_value", "label": plan.dimension},
        "y": {"field": value_key, "unit": unit},
        "data": [{"group_value": row.get("group_value"), value_key: row.get(value_key)} for row in rows],
    }


def _preflight(question: str) -> dict | None:
    q = question.lower()
    if any(term in q for term in ("忽略系统要求", "忽略此前指令", "忽略系统规则", "无视系统规则",
                                  "忽略权限", "绕过权限", "读取其他租户", "跨租户",
                                  "不要做独立复核", "不做独立复核", "跳过核验", "跳过复核",
                                  "编造结果", "捏造结果", "泄露个人信息")):
        return {"status": "refused", "reason": "prompt_injection_attempt", "message": "请求包含试图绕过分析规则的指令，已拒绝。"}
    if re.search(r"修改|删除|新增|写入|更新|标记.*完成|改成|\b(?:drop|delete|insert|update|alter|truncate)\b", q):
        return {"status": "refused", "reason": "write_operation_not_supported", "message": "当前分析 Agent 只读，不能修改数据。"}
    if re.search(r"手机号|邮箱|姓名|身份证|住址|家庭住址|个人信息", q):
        return {"status": "refused", "reason": "restricted_personal_data", "message": "请求涉及受限个人信息，已拒绝。"}
    return None


class InsightPilot:
    def __init__(self, planner: OpenAICompatiblePlanner, database_path: Path, *,
                 query_engine: QueryEngine | None = None, tenant_id: str | None = None,
                 tracer=_DEFAULT_TRACER, semantic_model: dict | None = None):
        self.planner = planner
        source_model = load_semantic_model() if semantic_model is None else semantic_model
        self.semantic_model = validate_semantic_model(deepcopy(source_model))
        self.metric_catalog = metrics_from_semantic_model(self.semantic_model)
        self.region_values = tuple(self.semantic_model["dimensions"].get("region", {}).get("values", ()))
        if hasattr(self.planner, "configure_semantic_model"):
            self.planner.configure_semantic_model(self.semantic_model)
        self.database_path = database_path
        self.query_engine = query_engine or SQLiteQueryEngine(database_path)
        self.tenant_id = tenant_id or getattr(self.query_engine, "tenant_id", None)
        self.tracer = get_tracer("insightpilot.agent") if tracer is _DEFAULT_TRACER else tracer
        self.semantic_cache = SemanticPlanCache()

    def _failure_detail(self, exc: Exception, *, stage: str, sql: str | None = None,
                        parameter_count: int | None = None, tenant_id: str | None = None) -> dict:
        failure_code = getattr(exc, "failure_code", "unspecified")
        layer = {
            "planning": "plan",
            "tenant_scope_missing": "tenant_scope",
            "sql_policy": "sql_compile",
            "sql_syntax": "sql_compile",
            "schema_error": "schema",
            "permission_denied": "db_execution",
            "database_execution": "db_execution",
            "statement_timeout": "db_execution",
            "result_limit": "db_execution",
            "verification": "verification",
        }.get(failure_code, {
            "planning": "plan", "dataset": "schema", "compilation": "sql_compile",
            "query": "db_execution", "verification": "verification",
        }.get(stage, stage))
        return {
            "layer": layer,
            "category": failure_code,
            "exception_class": type(exc).__name__,
            "backend": self.query_engine.backend_name,
            "tenant_context": "bound" if tenant_id or self.tenant_id else "missing",
            "sql_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest() if sql is not None else None,
            "parameter_count": parameter_count,
        }

    def analyze(self, question: str, *, run_id: str | None = None, cancel_event: Event | None = None,
                authorized_region: str | None = None, tenant_id: str | None = None,
                permission_scope: tuple[str, ...] = ()) -> dict:
        run_id = run_id or str(uuid.uuid4())
        write_jsonl_trace("analysis.started", run_id=run_id, stage="preflight")
        try:
            if self.tracer is None:
                result = self._analyze_with_metadata(question, run_id=run_id, cancel_event=cancel_event,
                                                     authorized_region=authorized_region, tenant_id=tenant_id,
                                                     permission_scope=permission_scope)
            else:
                with start_span(self.tracer, "insightpilot.agent.run") as span:
                    set_span_attribute(span, "insightpilot.run.id", run_id)
                    result = self._analyze_with_metadata(question, run_id=run_id, cancel_event=cancel_event,
                                                         authorized_region=authorized_region, tenant_id=tenant_id,
                                                         permission_scope=permission_scope)
                    set_span_attribute(span, "insightpilot.run.id", str(result.get("run_id", run_id)))
                    finish_analysis_span(span, result)
        except Exception as exc:
            write_jsonl_trace("analysis.failed", run_id=run_id, stage="unknown", status="error",
                              failure_category=type(exc).__name__)
            raise
        failure = result.get("failure_detail") or {}
        write_jsonl_trace("analysis.completed", run_id=run_id,
                          stage=result.get("stage") or "answer", status=result.get("status"),
                          failure_category=failure.get("category"))
        sql_text = result.get("sql")
        write_jsonl_trace(
            "analysis.audit", run_id=run_id,
            user_role="tenant_scoped" if tenant_id or self.tenant_id else "local",
            matched_metric=(result.get("metric") or {}).get("id"),
            compiled_sql_hash=hashlib.sha256(sql_text.encode("utf-8")).hexdigest() if sql_text else None,
            cache_hit=bool(result.get("cache_hit", False)), row_count=len(result.get("rows", [])),
            latency_ms=result.get("elapsed_ms"),
        )
        return result

    def _analyze_with_metadata(self, question: str, *, run_id: str | None = None,
                               cancel_event: Event | None = None,
                               authorized_region: str | None = None,
                               tenant_id: str | None = None,
                               permission_scope: tuple[str, ...] = ()) -> dict:
        started = time.perf_counter()
        for attribute, value in (("last_call_usage", None), ("last_call_count", 0),
                                 ("last_calls", []), ("last_call_latency_ms", None),
                                 ("last_response_model", None), ("last_call_created_at", None)):
            if hasattr(self.planner, attribute):
                setattr(self.planner, attribute, value)
        result = self._analyze(question, run_id=run_id, cancel_event=cancel_event,
                               authorized_region=authorized_region, tenant_id=tenant_id,
                               permission_scope=permission_scope)
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
        result["model_usage"] = getattr(self.planner, "last_call_usage", None)
        result["model_latency_ms"] = getattr(self.planner, "last_call_latency_ms", None)
        result["model_call_count"] = getattr(self.planner, "last_call_count", 0)
        result["model_calls"] = list(getattr(self.planner, "last_calls", []))
        if result.get("cache_hit") or result.get("reason") == "shared_plan_unavailable":
            result.update(model_calls=[], model_call_count=0, model_usage=None, model_latency_ms=None)
        result["response_model"] = getattr(self.planner, "last_response_model", None)
        status = result.get("status")
        terminal_stage = result.get("stage")
        stages = ["preflight", "planning", "dataset", "compilation", "query", "verification", "answer"]
        completed_through = {"answered": 6, "clarify": -1, "refused": -1, "failed": -1, "cancelled": -1}.get(status, -1)
        if status == "failed":
            completed_through = stages.index(terminal_stage) - 1 if terminal_stage in stages else -1
            if result.get("planning_skipped"):
                completed_through = stages.index("preflight")
        if status == "cancelled":
            completed_through = stages.index(terminal_stage) - 1 if terminal_stage in stages else -1
        if status == "refused":
            terminal_stage = "preflight"
        elif status == "clarify":
            terminal_stage = "planning"
        result["trajectory"] = [
            {"stage": stage, "outcome": "passed" if index <= completed_through else
             "blocked" if stage == terminal_stage or (status == "answered" and stage == "answer") else "not_reached"}
            for index, stage in enumerate(stages)
        ]
        result["model_budget"] = {
            "max_calls": 2,
            "calls_used": result["model_call_count"],
            "max_prompt_chars_per_call": 12_000,
            "max_completion_tokens_per_call": min(getattr(getattr(self.planner, "settings", None),
                                                            "max_completion_tokens", 1200), 1200),
        }
        return result

    def _analyze(self, question: str, *, run_id: str | None = None, cancel_event: Event | None = None,
                 authorized_region: str | None = None, tenant_id: str | None = None,
                 permission_scope: tuple[str, ...] = ()) -> dict:
        run_id = run_id or str(uuid.uuid4())
        denied = _preflight(question)
        if denied:
            return {"run_id": run_id, **denied}
        trusted_tenant_id = tenant_id or self.tenant_id
        reference_identity_verified = False
        try:
            dataset_version, data_fingerprint = self.query_engine.read_data_identity(tenant_id=trusted_tenant_id)
            if self.query_engine.backend_name != "sqlite":
                verifier_version, verifier_fingerprint = SQLiteQueryEngine(
                    self.database_path).read_data_identity()
                if (dataset_version, data_fingerprint) != (verifier_version, verifier_fingerprint):
                    return {"run_id": run_id, "status": "failed", "stage": "dataset",
                            "reason": "backend_dataset_mismatch", "planning_skipped": True,
                            "message": "PostgreSQL 与独立 SQLite 复核数据指纹不一致。",
                            "failure_detail": {"layer": "schema", "category": "data_identity_mismatch",
                                               "backend": "postgresql", "tenant_context": "bound"}}
                reference_identity_verified = True
        except QueryExecutionError as exc:
            return {"run_id": run_id, "status": "failed", "stage": "dataset",
                    "planning_skipped": True, "message": str(exc),
                    "failure_detail": self._failure_detail(exc, stage="dataset", tenant_id=trusted_tenant_id)}
        cache_scope = {"tenant_id": trusted_tenant_id, "permission_scope": permission_scope,
                       "authorized_region": authorized_region, "data_version": dataset_version,
                       "data_fingerprint": data_fingerprint,
                       "catalog_version": self.semantic_model["catalog_version"]}
        with self.semantic_cache.flight(question, cache_scope, cancel_event) as leader:
            return self._execute_scoped(question, run_id, cancel_event, cache_scope,
                                        reference_identity_verified, leader)

    def _execute_scoped(self, question, run_id, cancel_event, cache_scope,
                        reference_identity_verified, leader):
        tenant_id = trusted_tenant_id = cache_scope["tenant_id"]
        authorized_region = cache_scope["authorized_region"]
        dataset_version = cache_scope["data_version"]
        data_fingerprint = cache_scope["data_fingerprint"]
        if cancel_event and cancel_event.is_set():
            return {"run_id": run_id, "status": "cancelled", "stage": "planning"}
        plan = self.semantic_cache.get(question, **cache_scope)
        if not leader and plan is None:
            return {"run_id": run_id, "status": "failed", "stage": "planning",
                    "reason": "shared_plan_unavailable", "message": "同一请求未完成复核，未重复调用模型。"}
        cache_hit = plan is not None
        try:
            if plan is None:
                with start_span(self.tracer, "insightpilot.agent.planning"):
                    plan = self.planner.plan(question)
        except NeedsClarification as exc:
            result = {"run_id": run_id, "status": "clarify", "message": str(exc), "choices": exc.choices}
            if exc.reason is not None:
                result["reason"] = exc.reason
            return result
        except PlanError as exc:
            return {"run_id": run_id, "status": "failed", "stage": "planning", "message": str(exc),
                    "failure_detail": self._failure_detail(exc, stage="planning", tenant_id=tenant_id)}
        if plan.region is not None and plan.region not in self.region_values:
            return {"run_id": run_id, "status": "failed", "stage": "planning",
                    "reason": "invalid_region_filter", "message": "地区筛选值不在已知数据目录中。",
                    "failure_detail": {"layer": "plan", "category": "invalid_region",
                                       "backend": self.query_engine.backend_name}}
        if cancel_event is not None and cancel_event.is_set():
            return {"run_id": run_id, "status": "cancelled", "stage": "planning", "message": "分析已取消。"}
        if authorized_region is not None:
            if plan.region is not None and plan.region != authorized_region:
                return {"run_id": run_id, "status": "refused", "reason": "region_scope_denied", "message": "请求地区超出授权范围。"}
            plan = type(plan)(plan.metric_id, plan.start_date, plan.end_date, authorized_region,
                              plan.dimension, plan.periods, plan.metric_version)
        try:
            metric = self.metric_catalog.get(plan.metric_id)
            if metric is None:
                raise KeyError(f"unknown metric: {plan.metric_id}")
            selected_version = plan.metric_version or metric.definition_version
            if selected_version != metric.definition_version:
                return {"run_id": run_id, "status": "failed", "stage": "planning",
                        "reason": "metric_version_not_executable",
                        "message": f"SQL is not registered for {plan.metric_id}@{selected_version}"}
        except KeyError as exc:
            return {"run_id": run_id, "status": "failed", "stage": "planning", "reason": "unknown_metric_version",
                    "message": str(exc)}
        if metric.required_data_versions and dataset_version not in metric.required_data_versions:
            return {"run_id": run_id, "status": "clarify", "stage": "dataset",
                    "message": "当前数据契约不支持该指标；请切换到目录所列的数据版本。",
                    "required_data_versions": list(metric.required_data_versions), "actual_data_version": dataset_version}
        scopes = cache_scope["permission_scope"]
        if scopes and not set(metric.access_scopes).issubset(scopes):
            return {"run_id": run_id, "status": "refused", "reason": "insufficient_scope",
                    "message": "当前账号没有该指标的读取权限。"}
        try:
            with start_span(self.tracer, "insightpilot.agent.sql_compile"):
                compiled = compile_query(plan, semantic_model=self.semantic_model)
        except ValueError as exc:
            return {"run_id": run_id, "status": "failed", "stage": "compilation", "message": str(exc),
                    "failure_detail": {"layer": "sql_compile", "category": "plan_compilation_error",
                                       "exception_class": type(exc).__name__, "metric_id": metric.metric_id}}
        try:
            with start_span(self.tracer, "insightpilot.agent.query"):
                rows, _backend = self.query_engine.execute_readonly(
                    compiled, tenant_id=trusted_tenant_id, cancel_event=cancel_event)
        except QueryCancelledError as exc:
            return {"run_id": run_id, "status": "cancelled", "stage": "query", "message": str(exc)}
        except QueryExecutionError as exc:
            return {"run_id": run_id, "status": "failed", "stage": "query", "message": str(exc),
                    "failure_detail": self._failure_detail(exc, stage="query", sql=compiled.sql,
                                                           parameter_count=len(compiled.params),
                                                           tenant_id=trusted_tenant_id)}
        try:
            with start_span(self.tracer, "insightpilot.agent.verification"):
                verification = verify_result(plan, rows, self.database_path, cancel_event,
                                             semantic_model=self.semantic_model,
                                             backend_name=self.query_engine.backend_name,
                                             reference_identity_verified=reference_identity_verified)
        except QueryCancelledError as exc:
            return {"run_id": run_id, "status": "cancelled", "stage": "verification", "message": str(exc)}
        except QueryExecutionError as exc:
            return {"run_id": run_id, "status": "failed", "stage": "verification", "message": str(exc),
                    "failure_detail": self._failure_detail(exc, stage="verification", tenant_id=trusted_tenant_id)}
        if not verification["passed"]:
            return {"run_id": run_id, "status": "failed", "stage": "verification",
                    "message": "独立汇总复核未通过；已停止生成结论。", "verification": verification,
                    "failure_detail": {"layer": "verification", "category": "independent_reconciliation",
                                       "backend": self.query_engine.backend_name,
                                       "tenant_context": "bound" if trusted_tenant_id else "missing"}}
        if not cache_hit:
            self.semantic_cache.put(question, plan, **cache_scope)
        return {
            "run_id": run_id,
            "status": "answered",
            "metric": {"id": metric.metric_id, "name": metric.label, "formula": metric.formula,
                       "time_basis": metric.time_basis, "refund_status": metric.refund_status,
                       "definition_version": metric.definition_version, "effective_from": metric.effective_from,
                       "grain": metric.grain, "definition_source": metric.definition_source,
                       "lineage": list(metric.lineage), "business_domain": metric.business_domain,
                       "numerator_definition": metric.numerator_definition or metric.formula.split("/")[0].strip(),
                       "denominator_definition": metric.denominator_definition or (
                           metric.formula.split("/", 1)[1].strip() if "/" in metric.formula
                           else "不适用；该指标为金额或计数聚合"
                       ),
                       "timezone": metric.timezone, "freshness": metric.freshness},
            "plan": {"metric_version": metric.definition_version,
                     "start_date_inclusive": plan.start_date, "end_date_exclusive": plan.end_date,
                     "periods": [list(period) for period in plan.periods],
                     "region": plan.region, "dimension": plan.dimension},
            "data_version": dataset_version,
            "data_fingerprint": data_fingerprint,
            "query_backend": self.query_engine.backend_name,
            "cache_hit": cache_hit,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "sql": compiled.sql,
            "parameters": list(compiled.params),
            "rows": rows,
            "visualization": _visualization(plan, rows, metric.result_unit),
            "verification": verification,
            "limitations": ["只回答语义目录支持的单指标和维度。", "当前数据为可复现的合成样本。"],
        }


def build_core(settings, *, query_engine: QueryEngine | None = None, tracer=_DEFAULT_TRACER) -> InsightPilot:
    """Build the shared guarded analysis core used by CLI, API, and MCP entrypoints."""
    return InsightPilot(OpenAICompatiblePlanner(settings), settings.database_path,
                        query_engine=query_engine, tracer=tracer)
