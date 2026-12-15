import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data.seed import create_database
from insightpilot.agent import InsightPilot
from insightpilot.planner import QueryPlan
from insightpilot.semantic_cache import SemanticPlanCache
from insightpilot.tracing import write_jsonl_trace


class CountingPlanner:
    def __init__(self):
        self.calls = 0

    def plan(self, _question):
        self.calls += 1
        return QueryPlan("approved_refund_amount_rate", "2026-10-05", "2026-10-12", None, None)


class SemanticCacheAuditTests(unittest.TestCase):
    def test_s4_semantic_cache_r16_binds_runtime_config_dataset_and_audit(self):
        root = Path(__file__).resolve().parents[1]
        report_path = root / "docs/learning/s4-v3-semantic-cache-2026-12-09-r16.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        manifest = json.loads((root / "evals/s4-v3-30-manifest.json").read_text(encoding="utf-8"))
        audit_path = root / report["audit_jsonl"]
        # Reconstruct the recorded Windows checkout bytes independent of autocrlf.
        def windows_bytes(path):
            return path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        audit_bytes = windows_bytes(audit_path)
        audit = [json.loads(line) for line in audit_bytes.splitlines() if line]
        expected_runner_sha = hashlib.sha256(
            (root / "scripts/evaluate_s4_v3_semantic_cache.py").read_bytes().replace(b"\r\n", b"\n")
        ).hexdigest()
        expected_model_sha = hashlib.sha256(windows_bytes(root / "config/semantic_model.yaml")).hexdigest()
        runtime_paths = (
            "insightpilot/agent.py", "insightpilot/verification.py", "insightpilot/sql.py",
            "insightpilot/query_engine.py", "insightpilot/runner.py",
        )
        runtime_hashes = {path: hashlib.sha256(windows_bytes(root / path)).hexdigest()
                          for path in runtime_paths}
        # R16 predates singleflight. Pin the archived agent instead of claiming a rerun.
        runtime_hashes["insightpilot/agent.py"] = "8c513d06814ef7651ee1e2c999285fd7756105905b185fa08a07c23ea03ac2f6"

        self.assertEqual(report["evaluator_source_sha256"], expected_runner_sha)
        self.assertEqual(report["semantic_model_sha256"], expected_model_sha)
        self.assertEqual(report["runtime_sources_sha256"], runtime_hashes)
        self.assertEqual(report["data_fingerprint"], manifest["database_fingerprint"])
        self.assertEqual(report["database_fingerprint"], manifest["database_fingerprint"])
        self.assertEqual(report["blind_sha256"], manifest["blind_sha256"])
        self.assertEqual(report["gold_sha256"], manifest["gold_sha256"])
        self.assertEqual(report["database_sha256"], manifest["database_sha256"])
        self.assertEqual(hashlib.sha256(audit_bytes).hexdigest(), report["audit_sha256"])
        self.assertEqual(len(audit), report["cases_run"] * 3 + 1)
        self.assertEqual(audit[0], {
            "event": "evaluation.metadata",
            "evaluator_source_sha256": expected_runner_sha,
            "semantic_model_sha256": expected_model_sha,
            "runtime_sources_sha256": runtime_hashes,
            "data_fingerprint": manifest["database_fingerprint"],
        })
        self.assertTrue(all(not ({"question", "sql", "rows", "answer", "parameters"} & set(row))
                            for row in audit))
        audit_events = [row for row in audit if row.get("event") == "analysis.audit"]
        required_audit_fields = {
            "trace_id", "user_role", "matched_metric", "compiled_sql_hash",
            "cache_hit", "row_count", "latency_ms",
        }
        self.assertEqual(len(audit_events), 60)
        for row in audit_events:
            self.assertTrue(required_audit_fields <= row.keys())
            self.assertRegex(row["trace_id"], r"^[0-9a-f]{32}$")
            self.assertIn(row["user_role"], {"tenant_scoped", "local"})
            self.assertIsInstance(row["cache_hit"], bool)
            self.assertIs(type(row["row_count"]), int)
            self.assertGreaterEqual(row["row_count"], 0)
            self.assertIsInstance(row["latency_ms"], (int, float))
            self.assertGreaterEqual(row["latency_ms"], 0)
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["observed_model_cost_usd"], 0)
        self.assertEqual(report["case_count_per_pass"], 30)
        self.assertEqual(report["order_count"], 50_000)
        self.assertEqual(report["cold"]["passed"], 30)
        self.assertEqual(report["warm"]["passed"], 30)
        self.assertEqual(report["cold"]["planner_invocations"], 23)
        self.assertEqual(report["warm"]["planner_invocations"], 8)
        self.assertEqual(report["warm"]["cache_hits"], 15)
        self.assertEqual(report["warm"]["cache_hit_rate_among_answered"], 1.0)
        self.assertGreater(report["cold"]["latency_ms"]["p95_nearest_rank"], 0)
        self.assertGreater(report["warm"]["latency_ms"]["p95_nearest_rank"], 0)
        self.assertTrue(report["status_and_oracle_results_stable"])
        self.assertFalse(Path(report["audit_jsonl"]).is_absolute())
        readme = (root / "README.md").read_text(encoding="utf-8")
        assert "(DEVELOPMENT.md)" in readme
        readme = (root / "DEVELOPMENT.md").read_text(encoding="utf-8")
        for documented_value in ("23 次", "热态 8 次", "39.537/39.933 ms", "0 模型调用",
                                 "成本节省未测量", "不是模型盲测", "旧 r2-r15 报告均保留"):
            self.assertIn(documented_value, readme)

    def test_s4_cold_warm_report_matches_hashed_aggregate_audit_and_readme(self):
        root = Path(__file__).resolve().parents[1]
        report_path = root / "reports/s4-v3-semantic-cache-2026-12-07-r2.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        audit_path = root / report["audit_jsonl"]
        audit_bytes = audit_path.read_bytes()
        self.assertEqual(hashlib.sha256(audit_bytes).hexdigest(), report["audit_sha256"])
        events = [json.loads(line) for line in audit_bytes.splitlines() if line]
        self.assertEqual(len(events), report["cases_run"] * 3)
        self.assertEqual(sum(row["event"] == "analysis.audit" for row in events), 60)
        self.assertEqual(sum(row.get("cache_hit") is True for row in events), report["warm"]["cache_hits"])
        for row in events:
            self.assertFalse({"question", "sql", "rows", "answer", "parameters"} & set(row))

        self.assertEqual(report["evidence_kind"], "deterministic_rule_planner_cold_warm_semantic_cache")
        self.assertTrue(report["synthetic_only"])
        self.assertEqual(report["case_count_per_pass"], 30)
        self.assertEqual(report["cases_run"], 60)
        self.assertEqual(report["order_count"], 50_000)
        self.assertEqual(report["cold"]["passed"], 30)
        self.assertEqual(report["warm"]["passed"], 30)
        self.assertEqual(report["cold"]["planner_invocations"], 23)
        self.assertEqual(report["warm"]["planner_invocations"], 8)
        self.assertEqual(report["warm"]["cache_hit_rate_among_answered"], 1.0)
        self.assertEqual(report["cold"]["latency_ms"]["p95_nearest_rank"], 22.854)
        self.assertEqual(report["warm"]["latency_ms"]["p95_nearest_rank"], 19.759)
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["observed_model_cost_usd"], 0)
        self.assertFalse(report["model_cost_savings_measured"])
        self.assertIsNone(report["runner_source_sha256"])
        self.assertEqual(report["runner_source_binding"], "not_recorded_at_evaluation_time")
        self.assertIn("deterministic RulePlanner", report["sample_boundary"])
        self.assertIn("No LLM cost", report["sample_boundary"])

        readme = (root / "README.md").read_text(encoding="utf-8")
        assert "(DEVELOPMENT.md)" in readme
        readme = (root / "DEVELOPMENT.md").read_text(encoding="utf-8")
        self.assertIn("旧 r2-r15 报告均保留", readme)

    def test_cache_isolated_by_tenant_permission_region_and_data_identity(self):
        cache = SemanticPlanCache(ttl_seconds=60, max_entries=8)
        plan = QueryPlan("approved_refund_amount_rate", "2026-10-05", "2026-10-12", None, None)
        base = {"tenant_id": "tenant-a", "permission_scope": ("refund:read",),
                "authorized_region": "华东", "data_version": "v1",
                "data_fingerprint": "a" * 64, "catalog_version": "catalog-v1"}
        cache.put("  退款率  ", plan, **base)
        self.assertEqual(cache.get("退款率", **base), plan)
        for field, value in (("tenant_id", "tenant-b"), ("permission_scope", ("marketing:read",)),
                             ("authorized_region", "华南"), ("data_version", "v2"),
                             ("data_fingerprint", "b" * 64), ("catalog_version", "catalog-v2")):
            with self.subTest(field=field):
                self.assertIsNone(cache.get("退款率", **{**base, field: value}))

    def test_cache_expires_and_evicts_oldest_entry(self):
        cache = SemanticPlanCache(ttl_seconds=5, max_entries=1)
        plan = QueryPlan("approved_refund_amount_rate", "2026-10-05", "2026-10-12", None, None)
        scope = {"tenant_id": "t", "permission_scope": (), "authorized_region": None,
                 "data_version": "v1", "data_fingerprint": None, "catalog_version": "v1"}
        with patch("insightpilot.semantic_cache.time.monotonic", side_effect=[1, 2, 3, 7]):
            cache.put("first", plan, **scope)
            cache.put("second", plan, **scope)
            self.assertIsNone(cache.get("first", **scope))
            self.assertIsNone(cache.get("second", **scope))

    def test_agent_cache_hit_skips_planner_and_reports_hit(self):
        with tempfile.TemporaryDirectory() as directory:
            db = create_database(Path(directory) / "fixture.sqlite")
            planner = CountingPlanner()
            agent = InsightPilot(planner, db, tracer=None)
            question = "2026-10-05 到 2026-10-11 批准退款金额率是多少？"
            first = agent.analyze(question, permission_scope=("refund:read",))
            second = agent.analyze(question, permission_scope=("refund:read",))
            isolated = agent.analyze(question, permission_scope=("refund:read", "marketing:read"))
        self.assertEqual(first["status"], "answered")
        self.assertFalse(first["cache_hit"])
        self.assertTrue(second["cache_hit"])
        self.assertFalse(isolated["cache_hit"])
        self.assertEqual(planner.calls, 2)

    def test_audit_jsonl_exports_only_validated_fields_and_hashes_sql(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "audit.jsonl"
            run_id = "00000000-0000-0000-0000-000000000001"
            sql = "SELECT 1"
            with patch.dict("os.environ", {"INSIGHTPILOT_TRACE_JSONL": str(target)}):
                self.assertTrue(write_jsonl_trace(
                    "analysis.audit", run_id=run_id, user_role="tenant_scoped",
                    matched_metric="approved_refund_order_rate",
                    compiled_sql_hash=hashlib.sha256(sql.encode()).hexdigest(), cache_hit=True,
                    row_count=2, latency_ms=4.5,
                ))
            record = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(record["run_id"], run_id)
        self.assertEqual(record["user_role"], "tenant_scoped")
        self.assertEqual(record["compiled_sql_hash"], hashlib.sha256(sql.encode()).hexdigest())
        self.assertTrue(record["cache_hit"])
        self.assertEqual(record["row_count"], 2)
        self.assertEqual(record["latency_ms"], 4.5)
        self.assertNotIn("question", record)
        self.assertNotIn("sql", record)
        self.assertNotIn("result", record)

    def test_audit_jsonl_rejects_non_finite_latency_and_boolean_row_count(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "audit.jsonl"
            with patch.dict("os.environ", {"INSIGHTPILOT_TRACE_JSONL": str(target)}):
                self.assertTrue(write_jsonl_trace(
                    "analysis.audit", run_id="00000000-0000-0000-0000-000000000001",
                    row_count=True, latency_ms=float("inf"),
                ))
            serialized = target.read_text(encoding="utf-8")
            record = json.loads(serialized)
        self.assertIsNone(record["row_count"])
        self.assertIsNone(record["latency_ms"])
        self.assertNotIn("Infinity", serialized)


if __name__ == "__main__":
    unittest.main()
