import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class IP3ComposeRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        self.script_path = self.root / "scripts/run_ip3_compose.ps1"
        self.script = self.script_path.read_text(encoding="utf-8-sig")

    def test_script_is_utf8_and_parses_with_windows_powershell(self):
        script_bytes = self.script_path.read_bytes()
        self.assertTrue(script_bytes.startswith(b"\xef\xbb\xbf"), "PowerShell 5.1 needs a UTF-8 BOM")
        powershell = shutil.which("powershell") or shutil.which("pwsh")
        self.assertIsNotNone(powershell, "PowerShell host is required")
        env = os.environ.copy()
        env["IP3_SCRIPT_PATH"] = str(self.script_path)
        command = (
            "$tokens=$null; $errors=$null; "
            "[System.Management.Automation.Language.Parser]::ParseFile("
            "$env:IP3_SCRIPT_PATH,[ref]$tokens,[ref]$errors)|Out-Null; "
            "if($errors.Count){$errors|ForEach-Object{Write-Error $_.Message};exit 1}; "
            "Write-Output IP3_PS_PARSE_OK"
        )
        result = subprocess.run([powershell, "-NoProfile", "-Command", command], cwd=self.root,
                                env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("IP3_PS_PARSE_OK", result.stdout)

    def test_preflight_build_start_and_cleanup_are_safe_to_rerun(self):
        script = self.script
        dockerfile = (self.root / "Dockerfile.ip3").read_text(encoding="utf-8")
        compose = (self.root / "docker-compose.ip3.yml").read_text(encoding="utf-8")
        self.assertIn("FROM python:3.12-slim", dockerfile)
        self.assertIn("$ComposeProject = 'insightpilot-ip3-compose'", script)
        self.assertIn("docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile ps -a -q", script)
        self.assertIn("docker image inspect $BaseImage", script)
        self.assertIn("docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile build --pull=false api-probe", script)
        self.assertIn("docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile build --pull api-probe", script)
        self.assertIn("docker compose @ComposeEnvArgs --project-name $ComposeProject -f $ComposeFile up -d --wait --wait-timeout 60 --pull never", script)
        self.assertIn("$UseExistingImage = $env:IP3_USE_EXISTING_IMAGE -eq '1'", script)
        self.assertIn("$ImageHash = Invoke-LoggedProcess", script)
        self.assertIn("@('run', '--rm', '--pull=never', '--entrypoint', 'python', $Image, '-c', $hashCode)", script)
        self.assertIn("ip3-image-source-check.stderr.log", script)
        self.assertIn("本地 IP-3 镜像与工作树源码哈希不一致", script)
        self.assertIn("'down', '--remove-orphans', '--timeout', '10'", script)
        self.assertIn("$CleanupProcess.WaitForExit(30000)", script)
        self.assertIn("Invoke-HttpProbe -Python $Python -ProbeScript 'scripts\\probe_ip3_http.py' -ReportPath $SmokeReport", script)
        self.assertIn("$ProbeArguments = '\"' + $ProbeScript + '\" --output \"' + $ReportPath + '\"'", script)
        self.assertIn("Start-Process -FilePath $Python -ArgumentList $ProbeArguments", script)
        self.assertIn("-PassThru -Wait -WindowStyle Hidden", script)
        self.assertIn("-RedirectStandardOutput $RawStdoutPath -RedirectStandardError $RawStderrPath", script)
        self.assertIn("IP-3 HTTP 验收失败（exit code: $ProbeExitCode）", script)
        self.assertIn("Remove-Item -LiteralPath $RawStdoutPath, $RawStderrPath", script)
        self.assertIn("[string]$ArtifactDirectory", script)
        self.assertIn("scripts/probe_ip3_mcp_cancel.py", script)
        self.assertIn("ip3-mcp-cancellation.log", script)
        self.assertIn("$McpRun = Invoke-LoggedProcess", script)
        self.assertIn("-PassThru -Wait -WindowStyle Hidden", script)
        self.assertIn("$McpRun.ExitCode -ne 0", script)
        self.assertIn("ip3-mcp-cancellation.stderr.log", script)
        mcp_probe = (self.root / "scripts/probe_ip3_mcp_cancel.py").read_text(encoding="utf-8")
        self.assertIn("httpx2.Timeout(8.0)", mcp_probe)
        self.assertIn("await asyncio.wait_for(server_task, timeout=5)", mcp_probe)
        self.assertIn("$CleanupProcess.WaitForExit(30000)", script)
        self.assertIn("'down', '--remove-orphans', '--timeout', '10'", script)
        self.assertIn("Remove-Item -LiteralPath $CleanupRawOut, $CleanupRawErr", script)
        self.assertIn("core_cancel_event_observed", script)
        self.assertLess(script.index("probe_ip3_http.py"), script.index("probe_ip3_mcp_cancel.py"))
        self.assertLess(script.index("if ($Existing)"), script.index("build --pull api-probe"))
        self.assertLess(script.index("docker image inspect $BaseImage"), script.index("$ComposeStarted = $true"))
        self.assertLess(script.index("$UseExistingImage ="), script.index("$ComposeStarted = $true"))
        self.assertLess(script.index("$ComposeStarted = $true"), script.index(" up -d --wait --wait-timeout 60 --pull never"))
        self.assertIn("finally", script)
        self.assertNotIn("down -v", script.lower())
        self.assertNotIn("docker compose down -v", script.lower())
        dockerfile = (self.root / "Dockerfile.ip3").read_text(encoding="utf-8")
        self.assertIn("COPY scripts/probe_ip3_mcp_cancel.py", dockerfile)
        self.assertNotIn("IP3_CANCEL_DELAY_MS", compose)
        self.assertIn("image: insightpilot-api-probe:latest", compose)

    def test_http_probe_passes_space_path_as_one_output_argument_in_powershell_51(self):
        powershell = shutil.which("powershell")
        self.assertIsNotNone(powershell, "Windows PowerShell 5.1 is required for native argument regression")
        with tempfile.TemporaryDirectory(prefix="ip3 probe path with spaces ") as temp_name:
            spaced_dir = Path(temp_name)
            probe = spaced_dir / "fake probe.py"
            report = spaced_dir / "http report.json"
            probe.write_text(
                "import argparse, json\n"
                "from pathlib import Path\n"
                "parser = argparse.ArgumentParser()\n"
                "parser.add_argument('--output', required=True)\n"
                "args = parser.parse_args()\n"
                "Path(args.output).write_text(json.dumps({'output': args.output}), encoding='utf-8')\n",
                encoding="utf-8",
            )
            command = (
                "if($PSVersionTable.PSVersion.Major -ne 5){exit 3}; "
                "$tokens=$null; $errors=$null; "
                "$ast=[System.Management.Automation.Language.Parser]::ParseFile($env:IP3_SCRIPT_PATH,[ref]$tokens,[ref]$errors); "
                "$function=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-HttpProbe'},$true); "
                "if($errors.Count -or $null -eq $function){exit 2}; "
                ". ([scriptblock]::Create($function.Extent.Text)); "
                "Invoke-HttpProbe -Python $env:IP3_TEST_PYTHON -ProbeScript $env:IP3_TEST_PROBE -ReportPath $env:IP3_TEST_REPORT"
            )
            env = os.environ.copy()
            env.update({
                "IP3_SCRIPT_PATH": str(self.script_path),
                "IP3_TEST_PYTHON": os.sys.executable,
                "IP3_TEST_PROBE": str(probe),
                "IP3_TEST_REPORT": str(report),
            })
            result = subprocess.run([powershell, "-NoProfile", "-Command", command], cwd=self.root,
                                    env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(report.is_file())
            self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["output"], str(report))

    def test_http_probe_preserves_multiline_stderr_and_nonzero_exit(self):
        powershell = shutil.which("powershell")
        self.assertIsNotNone(powershell, "Windows PowerShell 5.1 is required for native process regression")
        with tempfile.TemporaryDirectory(prefix="ip3 probe failure path with spaces ") as temp_name:
            temp = Path(temp_name)
            probe = temp / "fake failing probe.py"
            report = temp / "http report.json"
            probe.write_text(
                "import sys\n"
                "sys.stderr.write('Traceback (most recent call last):\\n  File \\\"probe.py\\\", line 1\\nRuntimeError: synthetic\\n')\n"
                "sys.exit(7)\n",
                encoding="utf-8",
            )
            command = (
                "$tokens=$null; $errors=$null; "
                "$ast=[System.Management.Automation.Language.Parser]::ParseFile($env:IP3_SCRIPT_PATH,[ref]$tokens,[ref]$errors); "
                "$function=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-HttpProbe'},$true); "
                "if($errors.Count -or $null -eq $function){exit 2}; "
                ". ([scriptblock]::Create($function.Extent.Text)); "
                "try { Invoke-HttpProbe -Python $env:IP3_TEST_PYTHON -ProbeScript $env:IP3_TEST_PROBE "
                "-ReportPath $env:IP3_TEST_REPORT; exit 3 } catch { Write-Output $_.Exception.Message; exit 0 }"
            )
            env = os.environ.copy()
            env.update({"IP3_SCRIPT_PATH": str(self.script_path), "IP3_TEST_PYTHON": os.sys.executable,
                        "IP3_TEST_PROBE": str(probe), "IP3_TEST_REPORT": str(report)})
            result = subprocess.run([powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
                                    cwd=self.root, env=env, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=15)
            stderr_log = report.with_suffix(".stderr.log")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("exit code: 7", result.stdout, msg=(
                f"stdout={result.stdout!r} stderr={result.stderr!r}; "
                f"diagnostic={stderr_log.read_text(encoding='utf-8')!r}"
            ))
            diagnostic = stderr_log.read_text(encoding="utf-8")
            self.assertIn("Traceback (most recent call last):", diagnostic)
            self.assertIn('File "probe.py", line 1', diagnostic)
            self.assertIn("RuntimeError: synthetic", diagnostic)
            self.assertFalse(stderr_log.with_suffix(stderr_log.suffix + ".raw").exists())

    def test_logged_process_preserves_traceback_redacts_values_and_returns_exit_code(self):
        powershell = shutil.which("powershell")
        self.assertIsNotNone(powershell, "Windows PowerShell 5.1 is required for native process regression")
        with tempfile.TemporaryDirectory(prefix="ip3 logged process with spaces ") as temp_name:
            temp = Path(temp_name)
            probe = temp / "fake process.py"
            stdout = temp / "captured stdout.log"
            stderr = temp / "captured stderr.log"
            probe.write_text(
                "import sys\n"
                "sys.stdout.write('probe started\\n')\n"
                "sys.stderr.write('Traceback (most recent call last):\\n  File \\\"probe.py\\\", line 1\\nBearer synthetic-secret\\nAPI_KEY=synthetic-key\\nRuntimeError: synthetic\\n')\n"
                "sys.exit(9)\n",
                encoding="utf-8",
            )
            command = (
                "$tokens=$null; $errors=$null; "
                "$ast=[System.Management.Automation.Language.Parser]::ParseFile($env:IP3_SCRIPT_PATH,[ref]$tokens,[ref]$errors); "
                "$quote=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'ConvertTo-WindowsProcessArgument'},$true); "
                "$invoke=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-LoggedProcess'},$true); "
                "if($errors.Count -or $null -eq $quote -or $null -eq $invoke){exit 2}; "
                ". ([scriptblock]::Create($quote.Extent.Text)); . ([scriptblock]::Create($invoke.Extent.Text)); "
                "$result=Invoke-LoggedProcess -FilePath $env:IP3_TEST_PYTHON -Arguments @($env:IP3_TEST_PROBE) "
                "-WorkingDirectory $env:IP3_TEST_WORK -StdoutPath $env:IP3_TEST_STDOUT -StderrPath $env:IP3_TEST_STDERR; "
                "$result | ConvertTo-Json -Compress"
            )
            env = os.environ.copy()
            env.update({"IP3_SCRIPT_PATH": str(self.script_path), "IP3_TEST_PYTHON": os.sys.executable,
                        "IP3_TEST_PROBE": str(probe), "IP3_TEST_WORK": str(temp),
                        "IP3_TEST_STDOUT": str(stdout), "IP3_TEST_STDERR": str(stderr)})
            result = subprocess.run([powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
                                    cwd=self.root, env=env, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            captured = json.loads(result.stdout)
            self.assertEqual(captured["ExitCode"], 9)
            self.assertIn("Traceback (most recent call last):", captured["Stderr"])
            self.assertIn("RuntimeError: synthetic", captured["Stderr"])
            self.assertIn("Bearer [REDACTED]", captured["Stderr"])
            self.assertIn("API_KEY=[REDACTED]", captured["Stderr"])
            self.assertNotIn("synthetic-secret", captured["Stderr"])
            self.assertEqual(stdout.read_text(encoding="utf-8"), "probe started\n")
            self.assertFalse(stdout.with_suffix(stdout.suffix + ".raw").exists())


if __name__ == "__main__":
    unittest.main()
