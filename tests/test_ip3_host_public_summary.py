from __future__ import annotations

import json
import unittest
from pathlib import Path


SUMMARY = Path(__file__).resolve().parents[1] / "reports/ip3-reliability-host-public-summary-2026-11-30.json"


class IP3HostPublicSummaryTests(unittest.TestCase):
    def test_summary_keeps_source_gap_and_synthetic_boundary_explicit(self):
        summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
        self.assertEqual(summary["status"], "passed")
        self.assertTrue(summary["synthetic_only"])
        self.assertEqual(summary["model_calls"], 0)
        self.assertEqual(summary["external_model_calls"], 0)
        self.assertEqual(summary["source_identity"], {
            "git_sha": None,
            "status": "blocked_not_recorded_in_host_summary",
        })
        self.assertEqual(summary["cancellation"]["running_replay_status"], 202)
        self.assertEqual(summary["cancellation"]["final_status"], "cancelled")
        self.assertEqual(summary["cleanup"]["status"], "passed")
        self.assertTrue(all(project["empty"] for project in summary["cleanup"]["projects"]))

        provenance = summary["manifest_provenance"]
        self.assertEqual(summary["manifest_identifiers"], {
            "run_id": None,
            "trace_id": None,
            "span_id": None,
            "status": "blocked_not_recorded_in_summary",
        })
        fields = {
            "dataset_id", "dataset_sha256", "split", "model_id", "prompt_sha256",
            "tool_schema_sha256", "runtime_digest_sha256", "scorer_sha256", "cost_estimate_usd",
        }
        self.assertTrue(all(provenance[field] is None for field in fields))
        self.assertEqual(set(provenance["field_status"]), fields)
        self.assertTrue(all(state == "blocked" for state in provenance["field_status"].values()))
        self.assertEqual(provenance["cost_status"], "unmeasured")

        forbidden = {"question", "sql", "query_results", "gold", "ledger", "api_key"}
        self.assertFalse(forbidden.intersection(self._keys(summary)))
        self.assertTrue(summary["content_boundary"]["run_ids_omitted"])
        self.assertTrue(summary["content_boundary"]["gold_and_ledger_omitted"])
        self.assertTrue(all(len(value) == 64 for value in summary["source_evidence"]["sha256"].values()))

    @classmethod
    def _keys(cls, value):
        if isinstance(value, dict):
            return set(value).union(*(cls._keys(child) for child in value.values()))
        if isinstance(value, list):
            return set().union(*(cls._keys(child) for child in value))
        return set()


if __name__ == "__main__":
    unittest.main()
