from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class FinalAcceptanceScriptTests(unittest.TestCase):
    def test_generated_audit_outputs_are_unique_temporary_files(self):
        script = (ROOT / "scripts/verify_final_acceptance.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("$TempIP12 = Join-Path $env:TEMP \"insightpilot-ip12-acceptance-$TempTag.json\"", script)
        self.assertIn("$TempIP4Audit = Join-Path $env:TEMP \"insightpilot-ip4-audit-$TempTag.json\"", script)
        self.assertIn("'--output', $TempIP12", script)
        self.assertIn("'--output', $TempIP4Audit", script)
        self.assertIn("$TempDiagnostic, $TempDomain, $TempIP12, $TempIP4Audit", script)
        self.assertNotIn("'--output', 'reports/ip1-ip2-postgres-acceptance-v1.json'", script)
        self.assertNotIn("'--output', 'reports/ip4-offline-prep-v1-audit.json'", script)

    def test_acceptance_pass_is_reported_only_after_cleanup_succeeds(self):
        script = (ROOT / "scripts/verify_final_acceptance.ps1").read_text(encoding="utf-8-sig")
        cleanup_failure = "if ($LASTEXITCODE -ne 0) {\n            $CleanupFailed = $true"
        self.assertIn(cleanup_failure, script)
        self.assertIn("if ($CleanupFailed) { throw 'Final acceptance cleanup failed", script)
        self.assertLess(script.index("if ($CleanupFailed) { throw"),
                        script.index("Write-Output 'Final acceptance passed."))
        self.assertNotIn("Write-Output 'Final acceptance passed.", script.split("finally {", 1)[0])


if __name__ == "__main__":
    unittest.main()
