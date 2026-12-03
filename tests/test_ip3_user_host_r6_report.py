import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports/ip3-reliability-matrix-2026-12-02-r6-user-host.json"


def test_user_host_r6_summary_is_synthetic_and_sanitized():
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    assert report["evidence_source"] == "user_host_output"
    assert report["status"] == "passed_as_reported_by_user_host"
    assert report["source_identity"]["git_sha"] == "489d5f676c13f9f53f7182db0e1e68ae8fc1e711"
    assert report["data_scope"]["synthetic_only"] is True
    assert report["data_scope"]["external_model_calls"] == 0
    assert [(row["success_count"], row["http_429_count"], row["http_503_count"])
            for row in report["http_concurrency"]] == [(1, 0, 0), (5, 0, 0), (8, 12, 0)]
    assert report["cleanup"] == {"status": "passed_as_reported_by_user_host", "dedicated_projects": 3,
                                  "remaining_containers": 0, "remaining_networks": 0, "volumes_deleted": False}
    raw = REPORT.read_text(encoding="utf-8")
    for forbidden in ('"run_id"', '"sql"', '"answer"', '"question"', '"trace_id"', '"span_id"'):
        assert forbidden not in raw
