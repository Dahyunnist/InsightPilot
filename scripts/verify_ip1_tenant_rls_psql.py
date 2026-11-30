"""Run a small PostgreSQL RLS canary without importing the SQL compiler stack."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "docker-compose.ip1-parity.yml"
COMPOSE_PROJECT = "insightpilot-ip1-rls-"
SQL = r"""
CREATE ROLE ip1_rls_owner NOLOGIN NOSUPERUSER NOBYPASSRLS;
CREATE ROLE ip1_rls_reader NOLOGIN NOSUPERUSER NOBYPASSRLS;
CREATE TABLE public.ip1_tenant_rls_canary (tenant_id text NOT NULL, marker text NOT NULL);
ALTER TABLE public.ip1_tenant_rls_canary OWNER TO ip1_rls_owner;
INSERT INTO public.ip1_tenant_rls_canary VALUES ('tenant-a', 'marker-a'), ('tenant-b', 'marker-b');
ALTER TABLE public.ip1_tenant_rls_canary ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ip1_tenant_rls_canary FORCE ROW LEVEL SECURITY;
CREATE POLICY ip1_tenant_isolation ON public.ip1_tenant_rls_canary
  USING (tenant_id = current_setting('app.tenant_id', true));
GRANT SELECT ON public.ip1_tenant_rls_canary TO ip1_rls_reader;
DO $$ BEGIN
  IF (SELECT rolsuper OR rolbypassrls OR rolcanlogin FROM pg_roles WHERE rolname='ip1_rls_reader')
  THEN RAISE EXCEPTION 'reader role attributes violate least privilege'; END IF;
END $$;
SET ROLE ip1_rls_reader;
DO $$ BEGIN
  IF (SELECT count(*) FROM public.ip1_tenant_rls_canary) <> 0
  THEN RAISE EXCEPTION 'missing tenant context exposed rows'; END IF;
END $$;
BEGIN;
SELECT set_config('app.tenant_id', 'tenant-a', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM public.ip1_tenant_rls_canary WHERE tenant_id='tenant-a') <> 1
     OR (SELECT count(*) FROM public.ip1_tenant_rls_canary WHERE tenant_id='tenant-b') <> 0
  THEN RAISE EXCEPTION 'tenant-a RLS assertion failed'; END IF;
END $$;
COMMIT;
BEGIN;
SELECT set_config('app.tenant_id', 'tenant-b', true);
DO $$ BEGIN
  IF (SELECT count(*) FROM public.ip1_tenant_rls_canary WHERE tenant_id='tenant-b') <> 1
     OR (SELECT count(*) FROM public.ip1_tenant_rls_canary WHERE tenant_id='tenant-a') <> 0
  THEN RAISE EXCEPTION 'tenant-b RLS assertion failed'; END IF;
END $$;
COMMIT;
RESET ROLE;
SELECT 'IP1_RLS_SQL_ASSERTIONS_PASSED';
"""


def run(command: list[str], *, timeout: int, env: dict[str, str] | None = None,
        input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=ROOT, env=env, input=input_text, text=True,
                          capture_output=True, timeout=timeout, check=False)


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def main() -> int:
    docker = shutil.which("docker")
    if not docker:
        raise SystemExit("Docker CLI unavailable; no test resources created.")
    artifact = Path(tempfile.mkdtemp(prefix="ip1-rls-psql-", dir=ROOT / ".tmp"))
    env_file = artifact / "compose-empty.env"
    env_file.write_text("", encoding="utf-8")
    report_path = artifact / "report.json"
    project = COMPOSE_PROJECT + secrets.token_hex(8)
    env = os.environ.copy()
    env.update({
        "IP1_PARITY_ADMIN_PASSWORD": secrets.token_urlsafe(24),
        "IP1_PARITY_PORT": str(free_port()),
    })
    base = [docker, "compose", "--env-file", str(env_file), "--project-name", project,
            "-f", str(COMPOSE)]
    report: dict = {
        "schema_version": 1,
        "kind": "ip1_synthetic_postgres_rls_psql_canary",
        "status": "failed",
        "synthetic_only": True,
        "model_calls": 0,
        "source_git_sha": None,
        "assertions": {
            "reader_role_no_login_no_superuser_no_bypassrls": "blocked",
            "missing_tenant_context_zero_rows": "blocked",
            "tenant_a_own_only": "blocked",
            "tenant_b_own_only": "blocked",
        },
        "cleanup": {"status": "blocked", "containers_remaining": None,
                    "networks_remaining": None, "volumes_removed": False},
        "artifact_directory": str(artifact.relative_to(ROOT)).replace("\\", "/"),
    }
    started = False
    failure = None
    try:
        sha = run(["git", "rev-parse", "HEAD"], timeout=10)
        if sha.returncode or len(sha.stdout.strip()) != 40:
            raise RuntimeError("source revision unavailable")
        report["source_git_sha"] = sha.stdout.strip()
        image = run([docker, "image", "inspect", "postgres:16-alpine", "--format", "{{.Id}}"], timeout=10)
        if image.returncode:
            raise RuntimeError("local postgres:16-alpine image missing; no image pull attempted")
        configured = run(base + ["config", "--quiet"], timeout=15, env=env)
        if configured.returncode:
            raise RuntimeError("dedicated Compose config invalid")
        started = True
        up = run(base + ["up", "--detach", "--wait", "--wait-timeout", "60", "--pull", "never", "postgres"],
                 timeout=75, env=env)
        if up.returncode:
            raise RuntimeError("dedicated PostgreSQL did not become healthy")
        psql = run(base + ["exec", "--no-TTY", "postgres", "psql", "-U", "postgres", "-d",
                           "insightpilot_ip1_parity", "-v", "ON_ERROR_STOP=1", "-f", "-"],
                   timeout=30, env=env, input_text=SQL)
        (artifact / "psql.stdout.log").write_text(psql.stdout, encoding="utf-8")
        (artifact / "psql.stderr.log").write_text(psql.stderr, encoding="utf-8")
        if psql.returncode or "IP1_RLS_SQL_ASSERTIONS_PASSED" not in psql.stdout:
            raise RuntimeError("PostgreSQL RLS SQL assertions failed")
        report["assertions"] = {key: "passed" for key in report["assertions"]}
    except Exception as exc:  # report class only; never persist command text or credentials
        failure = type(exc).__name__
    finally:
        down_code = 0
        if started:
            try:
                down = run(base + ["down", "--remove-orphans"], timeout=30, env=env)
                down_code = down.returncode
            except Exception:
                down_code = 124
        try:
            containers = run([docker, "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"],
                             timeout=10)
            networks = run([docker, "network", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"],
                           timeout=10)
            container_count = len([line for line in containers.stdout.splitlines() if line.strip()]) if containers.returncode == 0 else None
            network_count = len([line for line in networks.stdout.splitlines() if line.strip()]) if networks.returncode == 0 else None
            cleanup_ok = down_code == 0 and container_count == 0 and network_count == 0
            report["cleanup"] = {"status": "passed" if cleanup_ok else "failed",
                                 "containers_remaining": container_count,
                                 "networks_remaining": network_count,
                                 "volumes_removed": False}
        except Exception:
            report["cleanup"] = {"status": "failed", "containers_remaining": None,
                                 "networks_remaining": None, "volumes_removed": False}
        report["status"] = "passed" if failure is None and report["cleanup"]["status"] == "passed" else "failed"
        if failure:
            report["failure_class"] = failure
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "report": str(report_path.relative_to(ROOT)),
                      "cleanup": report["cleanup"], "source_git_sha": report["source_git_sha"]}))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
