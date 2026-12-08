"""Stop the isolated PostgreSQL service under a live API, then verify recovery."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data.ip3_reliability_fixture import create_fixture

COMPOSE = ROOT / "docker-compose.ip3-db-outage.yml"
PROJECT = "insightpilot-ip3-db-outage"
COMPOSE_ENV_FILE: Path | None = None
API_BASE = os.environ.get("IP3_DB_OUTAGE_API_BASE", "http://127.0.0.1:58082")
DB_PORT = int(os.environ.get("IP3_DB_OUTAGE_DB_PORT", "55436"))
API_PORT = int(os.environ.get("IP3_DB_OUTAGE_API_PORT", "58082"))
ADMIN_PASSWORD = "ip3-db-outage-test-only"
APP_ROLE = "insightpilot_ip3_app"
APP_PASSWORD = "ip3-app-test-only"
QUESTION = "2026-10-05 到 2026-10-11 华东批准退款金额率是多少？"
TOKEN = "ip3-db-outage-token"


def compose(*args: str, check: bool = True, timeout: int = 60,
            env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    command = ["docker", "compose"]
    if COMPOSE_ENV_FILE is not None:
        command.extend(["--env-file", str(COMPOSE_ENV_FILE)])
    command.extend(["--project-name", PROJECT, "-f", str(COMPOSE), *args])
    result = subprocess.run(command,
                            cwd=ROOT, env=env, text=True, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"docker compose {' '.join(args)} failed ({result.returncode})")
    return result


def _api(method: str, path: str, *, body: dict | None = None, key: str | None = None,
         timeout: float = 25) -> tuple[int, dict, dict]:
    payload = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if key is not None:
        headers["Idempotency-Key"] = key
    request = urllib.request.Request(API_BASE + path, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, *_decode_api_response(response.read(), response.headers)
    except urllib.error.HTTPError as response:
        return response.code, *_decode_api_response(response.read(), response.headers)


def _decode_api_response(payload: bytes, response_headers) -> tuple[dict, dict]:
    headers = {name.lower(): value for name, value in response_headers.items()}
    try:
        decoded = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        decoded = {}
        headers["api-protocol-error"] = "invalid_json"
    if not isinstance(decoded, dict):
        decoded = {}
        headers["api-protocol-error"] = "json_not_object"
    headers["api-response-bytes"] = str(len(payload))
    return decoded, headers


def _wait_postgres(timeout: float = 40) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = compose("exec", "-T", "postgres", "pg_isready", "-U", "postgres",
                         "-d", "insightpilot_ip4", check=False, timeout=5)
        if result.returncode == 0:
            return
        time.sleep(0.25)
    raise TimeoutError("synthetic PostgreSQL did not become ready")


def _wait_api(timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    last_probe_error: str | None = None
    while time.monotonic() < deadline:
        try:
            status, _body, headers = _api("GET", "/health", timeout=2)
            if status == 200 and not headers.get("api-protocol-error"):
                return
            last_probe_error = headers.get("api-protocol-error") or f"HTTP_{status}"
        except (OSError, TimeoutError, urllib.error.URLError, json.JSONDecodeError) as exc:
            # Compose may expose the port before the API is ready to return JSON.
            # Retry only during this bounded startup probe; later request failures remain visible.
            last_probe_error = type(exc).__name__
        time.sleep(0.25)
    suffix = f"; last probe: {last_probe_error}" if last_probe_error else ""
    raise TimeoutError(f"synthetic API did not become healthy{suffix}")


def _planner_call_count() -> int:
    status, body, _headers = _api("GET", "/probe/planner-calls")
    if status != 200:
        raise RuntimeError("planner probe endpoint failed")
    return int(body["total_calls"])


def _record(status: int, body: dict, headers: dict) -> dict:
    result = body.get("result") if isinstance(body.get("result"), dict) else body
    return {"http_status": status, "run_id": body.get("run_id"), "status": body.get("status"),
            "stage": body.get("stage"), "reason": body.get("reason"),
            "failure_layer": (result.get("failure_detail") or {}).get("layer"),
            "failure_category": (result.get("failure_detail") or {}).get("category"),
            "model_call_count": result.get("model_call_count"),
            "cache_hit": result.get("cache_hit"),
            "idempotency_replay": headers.get("idempotency-replay") == "true",
            "api_protocol_error": headers.get("api-protocol-error"),
            "api_response_bytes": int(headers.get("api-response-bytes", "0"))}


def _source_identity(fixture_path: Path) -> dict:
    files = (
        COMPOSE,
        ROOT / "config" / "semantic_model.yaml",
        ROOT / "data" / "ip3_reliability_fixture.py",
        ROOT / "docs" / "postgresql-ip3-reliability-bootstrap.sql",
        ROOT / "insightpilot" / "agent.py",
        ROOT / "insightpilot" / "api.py",
        ROOT / "insightpilot" / "query_engine.py",
        ROOT / "insightpilot" / "semantic_model.py",
        ROOT / "insightpilot" / "sql.py",
        ROOT / "insightpilot" / "verification.py",
        ROOT / "scripts" / "ip3_postgres_probe_app.py",
        ROOT / "scripts" / "prepare_ip4_postgres.py",
        Path(__file__).resolve(),
    )
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                              text=True, capture_output=True, timeout=5)
    return {
        "git_head": revision.stdout.strip() if revision.returncode == 0 else None,
        "git_worktree_may_be_dirty": True,
        "sha256_files": {
            str(path.relative_to(ROOT).as_posix()): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in files
        },
        "fixture_sha256": hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
    }


def _project_cleanup_state() -> dict:
    containers = compose("ps", "-a", "-q", check=False)
    networks = subprocess.run(
        ["docker", "network", "ls", "--quiet", "--filter", f"label=com.docker.compose.project={PROJECT}"],
        cwd=ROOT, text=True, capture_output=True, timeout=10,
    )
    container_ids = containers.stdout.splitlines() if containers.returncode == 0 else ["inspection_failed"]
    network_ids = networks.stdout.splitlines() if networks.returncode == 0 else ["inspection_failed"]
    return {
        "container_check": "passed" if containers.returncode == 0 else "failed",
        "container_count": len(container_ids),
        "network_check": "passed" if networks.returncode == 0 else "failed",
        "network_count": len(network_ids),
        "volumes_deleted": False,
        "empty": containers.returncode == 0 and networks.returncode == 0 and not container_ids and not network_ids,
    }


def _port_available(port: int) -> bool:
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _wait_ports_available(timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _port_available(DB_PORT) and _port_available(API_PORT):
            return
        time.sleep(0.25)
    raise RuntimeError("configured PostgreSQL or API port remained unavailable after waiting")


def _assert_project_empty() -> None:
    existing = compose("ps", "-a", "-q", check=False)
    if existing.returncode != 0:
        raise RuntimeError("cannot inspect the dedicated PostgreSQL test project")
    if existing.stdout.strip():
        raise RuntimeError("dedicated PostgreSQL test project is not empty; refusing to touch it")


def _api_log_error_classes() -> list[str]:
    result = compose("logs", "--no-color", "--tail", "100", "api", check=False, timeout=10)
    classes = []
    for line in result.stdout.splitlines():
        payload = line.split("|", 1)[-1].strip()
        match = re.match(r"(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*):", payload)
        if match and match.group(1).endswith(("Error", "Exception", "Failure", "Privilege", "Violation")):
            classes.append(match.group(1))
    return list(dict.fromkeys(classes))


def _read_fixture_identity(fixture_path: Path) -> tuple[str | None, str | None]:
    connection = sqlite3.connect(fixture_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        values = dict(connection.execute("SELECT key, value FROM data_meta"))
    finally:
        connection.close()
    return values.get("data_version"), values.get("data_fingerprint")


def _prepare_postgres_in_image() -> None:
    child_env = os.environ.copy()
    child_env["INSIGHTPILOT_IP4_ADMIN_DSN"] = (
        f"postgresql://postgres:{ADMIN_PASSWORD}@postgres:5432/insightpilot_ip4")
    child_env["INSIGHTPILOT_IP4_APP_ROLE"] = APP_ROLE
    child_env["INSIGHTPILOT_IP4_APP_PASSWORD"] = APP_PASSWORD
    result = compose("run", "--rm", "--no-deps", "-e", "INSIGHTPILOT_IP4_ADMIN_DSN",
                    "-e", "INSIGHTPILOT_IP4_APP_ROLE", "-e", "INSIGHTPILOT_IP4_APP_PASSWORD",
                    "api", "python", "/workspace/scripts/prepare_ip4_postgres.py",
                    "--database", "/workspace/data/fixture.sqlite",
                    "--bootstrap", "/workspace/docs/postgresql-ip3-reliability-bootstrap.sql",
                    timeout=90, env=child_env)
    if result.returncode:
        raise RuntimeError("synthetic PostgreSQL preparation failed inside the local app image")


def verify(fixture_path: Path, output_path: Path) -> dict:
    global COMPOSE_ENV_FILE
    if fixture_path.exists():
        raise RuntimeError("Refusing to overwrite the unique reliability fixture path")
    fixture_path.parent.mkdir(parents=True, exist_ok=True)
    configured_env = os.environ.get("IP3_COMPOSE_EMPTY_ENV_FILE")
    if configured_env:
        COMPOSE_ENV_FILE = Path(configured_env)
        if not COMPOSE_ENV_FILE.is_file():
            raise RuntimeError("Configured empty Compose environment file is unavailable")
    else:
        COMPOSE_ENV_FILE = fixture_path.with_suffix(".compose-empty.env")
        if COMPOSE_ENV_FILE.exists():
            raise RuntimeError("Refusing to overwrite the unique Compose environment file")
        COMPOSE_ENV_FILE.write_text("", encoding="utf-8")
    _wait_ports_available()
    _assert_project_empty()
    fixture_path = create_fixture(fixture_path)
    os.environ["IP3_RELIABILITY_FIXTURE_PATH"] = str(fixture_path.resolve())
    expected_identity = _read_fixture_identity(fixture_path)
    report = {"created_at_utc": datetime.now(timezone.utc).isoformat(), "status": "running",
              "scenario": "stop PostgreSQL service while API remains live; restore same container",
              "synthetic_data_only": True, "synthetic_fixture_only": True, "external_model_calls": 0,
              "fixture_profile": {"paid_orders": 1, "approved_refunds": 1,
                                  "refund_rate": 0.1, "tenant_copies": 2},
              "planner": "fixed local planner with invocation counter",
              "fixture_identity": {"data_version": expected_identity[0],
                                   "data_fingerprint": expected_identity[1]},
              "source_identity": _source_identity(fixture_path),
              "expected": {"baseline": "200 answered; planner calls 1",
                           "database_down": "502 failed at dataset; model calls 0; run persisted failed",
                           "same_key_replay": "502 same run_id with replay marker; planner count unchanged",
                           "recovery": "200 answered after PostgreSQL restart; cached plan reused; planner calls 1"},
              "steps": {}, "compose_cleanup": True}
    started = time.perf_counter()
    compose_started = False
    current_step = "start_postgres"
    try:
        compose_started = True
        compose("up", "-d", "postgres")
        current_step = "wait_postgres"
        _wait_postgres()
        current_step = "prepare_postgres"
        _prepare_postgres_in_image()
        current_step = "start_api"
        compose("up", "-d", "api")
        current_step = "wait_api"
        _wait_api()

        current_step = "connection_termination_and_recovery"
        status, connection_probe, _headers = _api(
            "POST", "/probe/terminate-pool-session", body={})
        report["steps"]["connection_termination_and_recovery"] = {
            "http_status": status,
            "status": connection_probe.get("status"),
            "error_class": connection_probe.get("error_class"),
            "failure_code": connection_probe.get("failure_code"),
            "sqlstate": connection_probe.get("sqlstate"),
            "backend_terminated": connection_probe.get("backend_terminated"),
            "disconnect_error_class": connection_probe.get("disconnect_error_class"),
            "recovery_query_completed": connection_probe.get("recovery_query_completed"),
            "recovery_backend": connection_probe.get("recovery_backend"),
            "recovery_attempts": connection_probe.get("recovery_attempts"),
            "last_recovery_error_class": connection_probe.get("last_recovery_error_class"),
            "last_recovery_failure_code": connection_probe.get("last_recovery_failure_code"),
        }
        if not (status == 200 and connection_probe.get("status") == "passed" and
                connection_probe.get("backend_terminated") is True and
                connection_probe.get("recovery_query_completed") is True):
            raise RuntimeError("pooled PostgreSQL connection termination/recovery failed")

        current_step = "baseline"
        status, baseline, headers = _api("POST", "/analysis", body={"question": QUESTION}, key="baseline")
        calls_after_baseline = _planner_call_count()
        report["steps"]["baseline"] = {**_record(status, baseline, headers),
                                         "planner_total_calls": calls_after_baseline}
        if status != 200 or baseline.get("status") != "answered" or calls_after_baseline != 1:
            raise RuntimeError("baseline API query did not pass with one fixed planner invocation")

        current_step = "database_unavailable"
        compose("stop", "postgres")
        status, health, _headers = _api("GET", "/health")
        report["steps"]["api_liveness_during_db_outage"] = {"http_status": status,
                                                                "status": health.get("status")}
        if status != 200:
            raise RuntimeError("API liveness endpoint did not survive database outage")
        status, unavailable, headers = _api("POST", "/analysis", body={"question": QUESTION},
                                             key="db-outage")
        outage_run_id = unavailable.get("run_id")
        calls_during_outage = _planner_call_count()
        status_get, saved_run, _headers = _api("GET", f"/runs/{outage_run_id}")
        state = saved_run.get("status")
        saved_result = saved_run.get("result") or {}
        trajectory = saved_result.get("trajectory") or []
        planning_not_reached = len(trajectory) > 1 and trajectory[1].get("outcome") == "not_reached"
        report["steps"]["database_unavailable"] = {
            **_record(status, unavailable, headers), "planner_total_calls": calls_during_outage,
            "run_store_http_status": status_get, "persisted_run_status": state,
            "persisted_result_stage": saved_result.get("stage"),
            "persisted_model_call_count": saved_result.get("model_call_count"),
            "planning_not_reached": planning_not_reached}
        if not (status == 502 and unavailable.get("status") == "failed" and
                unavailable.get("stage") == "dataset" and unavailable.get("planning_skipped") is True and
                calls_during_outage == 1 and status_get == 200 and state == "failed" and
                saved_result.get("model_call_count") == 0 and planning_not_reached):
            raise RuntimeError("database outage did not stop analysis before planner/model invocation")

        current_step = "idempotent_replay_while_down"
        replay_status, replay, replay_headers = _api("POST", "/analysis", body={"question": QUESTION},
                                                       key="db-outage")
        calls_after_replay = _planner_call_count()
        report["steps"]["idempotent_replay_while_down"] = {
            **_record(replay_status, replay, replay_headers), "planner_total_calls": calls_after_replay}
        if not (replay_status == 502 and replay.get("run_id") == outage_run_id and
                replay_headers.get("idempotency-replay") == "true" and calls_after_replay == 1):
            raise RuntimeError("outage idempotency replay changed result or invoked planner")

        current_step = "after_database_recovery"
        compose("start", "postgres")
        _wait_postgres()
        direct_status, direct_probe, _headers = _api("GET", "/probe/direct-db")
        pool_status, pool_before, _headers = _api("GET", "/probe/pool-stats")
        status, recovered, headers = _api("POST", "/analysis", body={"question": QUESTION},
                                          key="db-recovered")
        calls_after_recovery = _planner_call_count()
        _stats_status, pool_after, _headers = _api("GET", "/probe/pool-stats")
        report["steps"]["after_database_recovery"] = {
            **_record(status, recovered, headers), "planner_total_calls": calls_after_recovery,
            "direct_db_probe_http_status": direct_status,
            "direct_db_probe_status": direct_probe.get("status"),
            "pool_stats_http_status": pool_status, "pool_stats_before_analysis": pool_before,
            "pool_stats_after_analysis": pool_after}
        if not (status == 200 and recovered.get("status") == "answered" and
                recovered.get("cache_hit") is True and calls_after_recovery == 1):
            raise RuntimeError("API/connection pool did not recover with the cached plan after PostgreSQL service restart")
        report["status"] = "passed"
    except Exception as exc:
        report["status"] = "failed"
        report["failed_step"] = current_step
        report["error_class"] = type(exc).__name__
        try:
            report["api_log_error_classes"] = _api_log_error_classes()
        except Exception:
            report["api_log_error_classes"] = []
        diagnostic = getattr(exc, "diag", None)
        sqlstate = getattr(exc, "sqlstate", None)
        primary = getattr(diagnostic, "message_primary", None)
        if sqlstate:
            report["error_sqlstate"] = sqlstate
        if primary:
            report["error_primary"] = str(primary)[:240]
        report["error"] = "host matrix step failed; diagnostic text omitted"
    finally:
        if compose_started:
            try:
                cleanup = compose("down", "--remove-orphans", check=False, timeout=60)
                report["cleanup_verification"] = _project_cleanup_state() if cleanup.returncode == 0 else {
                    "container_check": "skipped", "network_check": "skipped", "empty": False,
                    "volumes_deleted": False,
                }
                report["compose_cleanup"] = cleanup.returncode == 0 and report["cleanup_verification"]["empty"]
                if cleanup.returncode:
                    report["cleanup_error"] = f"docker compose down exited with {cleanup.returncode}"
            except Exception as exc:
                report["compose_cleanup"] = False
                report["cleanup_error_class"] = type(exc).__name__
        report["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + chr(10), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    args = parser.parse_args()
    report = verify(args.fixture, args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["status"] != "passed" or not report["compose_cleanup"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
