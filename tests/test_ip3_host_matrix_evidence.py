from __future__ import annotations

import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SUMMARY = ROOT / "reports/ip3-reliability-host-public-summary-2026-11-30.json"
WINDOWS_ABSOLUTE_PATH = re.compile(r"(?i)(?<![A-Za-z0-9])[A-Z]:[\\/][^\s\"'<>|?*]+")
ATTESTATION = ROOT / "reports/ip3-reliability-host-public-attestation-2026-11-30.json"
LATEST_HOST_REPORT = ROOT / "reports/ip3-reliability-matrix-2026-12-02-r2.json"
USER_HOST_REPORT = ROOT / "reports/ip3-reliability-matrix-2026-12-02-r6-user-host.json"
UUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")


class IP3HostMatrixEvidenceTests(unittest.TestCase):
    def test_host_summary_records_synthetic_zero_model_run_and_recovery(self):
        report = json.loads(SUMMARY.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "passed")
        self.assertIs(report["synthetic_only"], True)
        self.assertEqual(report["model_calls"], 0)
        self.assertIs(report["idempotency"]["same_run_id"], True)
        self.assertEqual(report["cancellation"]["final_status"], "cancelled")
        self.assertEqual(report["cancellation"]["running_replay_status"], 202)
        self.assertEqual(report["cancellation"]["cancel_status"], 202)
        self.assertEqual(report["postgres"]["outage_http_status"], 502)
        self.assertEqual(report["postgres"]["recovery_http_status"], 200)
        self.assertEqual(report["process_restart"]["recovered_status"], "interrupted")

    def test_cleanup_proves_all_dedicated_projects_empty_and_paths_redacted(self):
        report = json.loads(SUMMARY.read_text(encoding="utf-8"))
        cleanup = report["cleanup"]
        self.assertEqual(cleanup["status"], "passed")
        projects = cleanup["projects"]
        self.assertEqual({project["project"] for project in projects}, {
            "insightpilot-ip3-compose", "insightpilot-ip3-db-outage", "insightpilot-ip3-restart",
        })
        for project in projects:
            self.assertEqual(project["container_count"], 0)
            self.assertEqual(project["network_count"], 0)
            self.assertIs(project["empty"], True)
        content = SUMMARY.read_text(encoding="utf-8")
        self.assertIsNone(WINDOWS_ABSOLUTE_PATH.search(content))
        self.assertIs(report["content_boundary"]["absolute_paths_omitted"], True)

    def test_source_bound_public_attestation_is_redacted_and_passed(self):
        content = ATTESTATION.read_text(encoding="utf-8-sig")
        report = json.loads(content)
        self.assertEqual(report["status"], "passed")
        self.assertRegex(report["source_git_sha"], r"^[0-9a-f]{40}$")
        self.assertEqual(report["cancellation"]["running_replay_status"], 202)
        self.assertEqual(report["cancellation"]["final_status"], "cancelled")
        self.assertEqual(report["cleanup"]["containers_remaining"], 0)
        self.assertEqual(report["cleanup"]["networks_remaining"], 0)
        self.assertEqual(len(report["raw_artifact_sha256"]["summary"]), 64)
        self.assertIsNone(WINDOWS_ABSOLUTE_PATH.search(content))
        self.assertIsNone(UUID.search(content))

    def test_december_host_report_is_bound_and_keeps_capacity_rejections_visible(self):
        content = LATEST_HOST_REPORT.read_text(encoding="utf-8")
        report = json.loads(content)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["source"]["commit"], "955133a2258e6155e9886ff37d47443f1395419c")
        self.assertIs(report["synthetic_only"], True)
        self.assertEqual(report["model_calls"], 0)
        self.assertEqual(report["http_concurrency"][2]["success_count"], 8)
        self.assertEqual(report["http_concurrency"][2]["http_429_count"], 12)
        self.assertEqual(report["http_concurrency"][2]["http_429_reasons"], {"concurrency_limit": 12})
        self.assertEqual(report["cancellation"]["final_status"], "cancelled")
        self.assertEqual(report["cleanup"]["status"], "passed")
        self.assertTrue(all(project["empty"] for project in report["cleanup"]["projects"]))
        self.assertIsNone(WINDOWS_ABSOLUTE_PATH.search(content))
        self.assertIsNone(UUID.search(content))

    def test_user_host_summary_proves_http_checks_without_overstating_scope(self):
        content = USER_HOST_REPORT.read_text(encoding="utf-8")
        report = json.loads(content)
        self.assertEqual(report["status"], "passed_as_reported_by_user_host")
        self.assertEqual(report["evidence_source"], "user_host_output")
        self.assertEqual(report["source_identity"]["git_sha"],
                         "489d5f676c13f9f53f7182db0e1e68ae8fc1e711")
        self.assertIs(report["data_scope"]["synthetic_only"], True)
        self.assertEqual(report["data_scope"]["external_model_calls"], 0)
        self.assertEqual(report["data_scope"]["external_api_calls"], 0)
        self.assertEqual([row["success_count"] for row in report["http_concurrency"]], [1, 5, 8])
        self.assertEqual([row["http_429_count"] for row in report["http_concurrency"]], [0, 0, 12])
        self.assertTrue(all(value == "passed" for value in report["checks"].values()))
        cleanup = report["cleanup"]
        self.assertEqual(cleanup["status"], "passed_as_reported_by_user_host")
        self.assertEqual(cleanup["dedicated_projects"], 3)
        self.assertEqual(cleanup["remaining_containers"], 0)
        self.assertEqual(cleanup["remaining_networks"], 0)
        self.assertIs(cleanup["volumes_deleted"], False)
        self.assertTrue(any("artifact未在本工作树独立复核" in item for item in report["limitations"]))
        self.assertIsNone(WINDOWS_ABSOLUTE_PATH.search(content))
        self.assertIsNone(UUID.search(content))
        stage = (ROOT / "docs/learning/stage-IP3.md").read_text(encoding="utf-8")
        final_acceptance = (ROOT / "docs/final-acceptance.md").read_text(encoding="utf-8")
        for document in (stage, final_acceptance):
            self.assertIn("ip3-reliability-matrix-2026-12-02-r6-user-host.json", document)
        self.assertIn("489d5f676c13f9f53f7182db0e1e68ae8fc1e711", stage)
        self.assertIn("不能声称更晚 HEAD 已重跑", stage)
        self.assertIn("不验证 S7 50k 数据路径", stage)
        self.assertIn("489d5f676c13f9f53f7182db0e1e68ae8fc1e711", final_acceptance)
        self.assertIn("原始 artifact 未在工作树独立复核", final_acceptance)
        self.assertIn("不外推更晚 HEAD 或生产负载", final_acceptance)


if __name__ == "__main__":
    unittest.main()
