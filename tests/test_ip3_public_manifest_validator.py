from __future__ import annotations

import copy
import unittest

from insightpilot.run_evidence import validate_ip3_public_run_manifest


def synthetic_manifest():
    provenance_fields = {
        "dataset_id", "dataset_sha256", "split", "model_id", "prompt_sha256",
        "tool_schema_sha256", "runtime_digest_sha256", "scorer_sha256", "cost_estimate_usd",
    }

    def provenance():
        return {
            **{field: None for field in provenance_fields},
            "field_status": {field: "blocked" for field in provenance_fields},
            "cost_status": "unmeasured",
        }

    return {
        "kind": "ip3_public_run_manifest",
        "synthetic_only": True,
        "runs": [
            {
                "run_kind": "reliability_matrix",
                "identifiers": {"run_id": None, "trace_id": None, "span_id": None},
                "identifier_status": "blocked_not_recorded_in_summary",
                "provenance": provenance(),
            },
            {
                "run_kind": "otel_collector_trace_acceptance",
                "identifiers": {
                    "run_id": "synthetic-run-collector",
                    "trace_id": "a" * 32,
                    "span_id": "b" * 16,
                },
                "identifier_status": "recorded",
                "provenance": provenance(),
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

    def test_missing_provenance_and_unmeasured_cost_must_fail_closed(self):
        manifest = synthetic_manifest()
        manifest["runs"][0]["provenance"].pop("dataset_sha256")
        self.assertTrue(any("fixed §8.1 fields" in error
                            for error in validate_ip3_public_run_manifest(manifest)))

        manifest = synthetic_manifest()
        manifest["runs"][0]["provenance"]["cost_status"] = "estimated"
        self.assertTrue(any("blocked/unmeasured" in error
                            for error in validate_ip3_public_run_manifest(manifest)))

        manifest = synthetic_manifest()
        manifest["runs"][0]["provenance"]["model_id"] = "some-model"
        self.assertTrue(any("recorded status" in error
                            for error in validate_ip3_public_run_manifest(manifest)))

    def test_missing_summary_provenance_cannot_be_claimed_recorded(self):
        manifest = synthetic_manifest()
        provenance = manifest["runs"][0]["provenance"]
        provenance["field_status"]["dataset_id"] = "recorded"
        self.assertTrue(any("null reliability_matrix dataset_id requires" in error
                            for error in validate_ip3_public_run_manifest(manifest)))


if __name__ == "__main__":
    unittest.main()
