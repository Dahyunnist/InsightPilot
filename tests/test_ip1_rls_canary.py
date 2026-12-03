import unittest

from scripts.verify_ip1_rls_canary import canary_passes, visible_markers_match_tenant


class IP1RlsCanaryTests(unittest.TestCase):
    def test_tenant_can_only_see_its_own_marker(self):
        self.assertTrue(visible_markers_match_tenant("tenant-a", ["canary-a"]))
        self.assertTrue(visible_markers_match_tenant("tenant-b", ["canary-b"]))
        self.assertFalse(visible_markers_match_tenant("tenant-a", ["canary-a", "canary-b"]))
        self.assertFalse(visible_markers_match_tenant("tenant-a", ["canary-b"]))

    def test_missing_or_unknown_context_sees_no_canary_rows(self):
        self.assertTrue(visible_markers_match_tenant(None, []))
        self.assertTrue(visible_markers_match_tenant("tenant-unknown", []))
        self.assertFalse(visible_markers_match_tenant(None, ["canary-a"]))

    def test_acceptance_fails_when_tenant_a_observes_tenant_b_marker(self):
        observations = {
            tenant: {"visibility_matches_context": True, "session_role_matches": True,
                     "effective_role_is_reader": True}
            for tenant in ("tenant_a", "tenant_b", "tenant_a_reused", "missing", "unknown")
        }
        observations["tenant_a"]["visibility_matches_context"] = visible_markers_match_tenant(
            "tenant-a", ["marker-a", "marker-b"], "marker-a")
        roles = {role: {"superuser": False, "bypassrls": False}
                 for role in ("test_app", "insightpilot_reader")}
        self.assertFalse(canary_passes(observations, roles, [123, 123, 123], True, True))

    def test_acceptance_fails_if_reader_allows_write_or_ddl(self):
        observations = {
            tenant: {"visibility_matches_context": True, "session_role_matches": True,
                     "effective_role_is_reader": True}
            for tenant in ("tenant_a", "tenant_b", "tenant_a_reused", "missing", "unknown")
        }
        roles = {role: {"superuser": False, "bypassrls": False}
                 for role in ("test_app", "insightpilot_reader")}
        self.assertFalse(canary_passes(observations, roles, [123, 123, 123], False, True))
        self.assertFalse(canary_passes(observations, roles, [123, 123, 123], True, False))


if __name__ == "__main__":
    unittest.main()
