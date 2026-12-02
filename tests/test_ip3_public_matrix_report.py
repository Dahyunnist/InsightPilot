import json
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports" / "ip3-reliability-matrix-2026-12-02-r3.json"


def test_ip3_public_matrix_report_is_synthetic_source_bound_and_sanitized():
    report = json.loads(REPORT.read_text(encoding="utf-8"))

    assert report["status"] == "passed"
    assert report["source_identity"]["git_sha"] == "f942e86b9c9e0b3fa4c4677b7e522e708c987784"
    assert report["data_scope"]["synthetic_only"] is True
    assert report["data_scope"]["external_model_calls"] == 0
    assert report["data_scope"]["external_api_calls"] == 0
    assert [row["concurrency"] for row in report["http_concurrency"]] == [1, 5, 20]
    assert [(row["success_count"], row["http_429_count"], row["http_503_count"])
            for row in report["http_concurrency"]] == [(1, 0, 0), (5, 0, 0), (8, 12, 0)]
    assert report["cancellation"]["final_status"] == "cancelled"
    assert report["postgres_service_recovery"]["outage_planner_invoked"] is False
    assert report["process_restart"]["persisted_status_after_restart"] == "interrupted"
    assert report["cleanup"]["status"] == "passed"
    assert report["cleanup"]["remaining_containers"] == 0
    assert report["cleanup"]["remaining_networks"] == 0
    assert report["cleanup"]["volumes_deleted"] is False

    forbidden_keys = {"run_id", "trace_id", "span_id", "sql", "query", "answer", "api_key"}
    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                assert key.lower() not in forbidden_keys
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, str):
            assert not re.search(r"\b[A-Fa-f0-9]{32}\b", value)

    walk(report)
