from __future__ import annotations

import copy
import unittest

from insightpilot.run_evidence import validate_ip3_public_run_manifest


def synthetic_manifest():
    return {
        "kind": "ip3_public_run_manifest",
        "synthetic_only": True,
        "runs": [
            {
                "run_kind": "reliability_matrix",
                "identifiers": {"run_id": None, "trace_id": None, "span_id": None},
                "identifier_status": "blocked_not_recorded_in_summary",
            },
            {
                "run_kind": "otel_collector_trace_acceptance",
                "identifiers": {
                    "run_id": "synthetic-run-collector",
                    "trace_id": "a" * 32,
                    "span_id": "b" * 16,
                },
            },
        ],
    }


class IP3PublicManifestValidatorTests(unittest.TestCase):
    def test_missing_matrix_ids_pass_only_when_null_and_blocked(self):
        self.assertEqual(validate_ip3_public_run_manifest(synthetic_manifest()), [])

        unmarked = synthetic_manifest()
        unmarked["runs"][0]["identifier_status"] = "recorded"
        self.assertTrue(any("require blocked status" in error
                            for error in validate_ip3_public_run_manifest(unmarked)))

    def test_collector_run_id_cannot_be_reused_as_matrix_run_id(self):
        manifest = synthetic_manifest()
        forged = copy.deepcopy(manifest)
        forged["runs"][0]["identifiers"]["run_id"] = forged["runs"][1]["identifiers"]["run_id"]

        errors = validate_ip3_public_run_manifest(forged)

        self.assertTrue(any("must remain null" in error for error in errors))
        self.assertTrue(any("cannot stand in" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
