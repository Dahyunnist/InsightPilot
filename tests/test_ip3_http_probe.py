from __future__ import annotations

import unittest
from unittest.mock import patch

from scripts import probe_ip3_http


class ImmediateFuture:
    def done(self) -> bool:
        return False

    def result(self, timeout: float | None = None) -> tuple[int, dict, dict]:
        return 409, {"run_id": "run-cancel", "status": "cancelled"}, {}


class ImmediateExecutor:
    def __init__(self, **_kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def submit(self, _function, *_args, **_kwargs):
        return ImmediateFuture()


class GateRaceFuture:
    def __init__(self, state):
        self.state = state

    def done(self):
        return self.state["completed"]

    def result(self, timeout: float | None = None):
        return 202, {"run_id": "run-initial", "status": "running"}, {}


class GateRaceExecutor(ImmediateExecutor):
    state = None

    def submit(self, _function, *_args, **_kwargs):
        return GateRaceFuture(type(self).state)


class IP3HttpProbeTests(unittest.TestCase):
    def test_cancellation_observes_gated_replay_before_cancel_then_releases_worker(self):
        calls = []

        def fake_request(path, *, payload=None, headers=None, method=None):
            calls.append((path, method))
            if path == "/_probe/cancel-gate":
                return 200, {"held": True}, {}
            if path == "/analysis":
                return 202, {"run_id": "run-cancel", "status": "running"}, {
                    "idempotency-replay": "true"}
            if path == "/runs/run-cancel/cancel":
                return 202, {"run_id": "run-cancel"}, {}
            if path == "/_probe/release-cancel-gate":
                return 200, {"released": True}, {}
            if path == "/runs/run-cancel":
                return 200, {"status": "cancelled", "cancel_requested": True}, {}
            self.fail(f"unexpected HTTP request: {path}")

        with patch.object(probe_ip3_http.concurrent.futures, "ThreadPoolExecutor", ImmediateExecutor), \
             patch.object(probe_ip3_http, "request", side_effect=fake_request), \
             patch.object(probe_ip3_http.time, "sleep"):
            result = probe_ip3_http.cancellation_case()

        self.assertEqual(
            calls,
            [
                ("/_probe/cancel-gate", None),
                ("/analysis", None),
                ("/runs/run-cancel/cancel", "POST"),
                ("/_probe/release-cancel-gate", "POST"),
                ("/runs/run-cancel", None),
            ],
        )
        self.assertEqual(result["running_replay_status"], 202)
        self.assertEqual(result["final_status"], "cancelled")

    def test_non_running_replay_fails_and_still_releases_worker(self):
        calls = []

        def fake_request(path, *, payload=None, headers=None, method=None):
            calls.append(path)
            if path == "/_probe/cancel-gate":
                return 200, {"held": True}, {}
            if path == "/analysis":
                return 200, {"run_id": "run-cancel", "status": "answered"}, {}
            if path == "/_probe/release-cancel-gate":
                return 200, {"released": True}, {}
            self.fail(f"unexpected HTTP request: {path}")

        with patch.object(probe_ip3_http.concurrent.futures, "ThreadPoolExecutor", ImmediateExecutor), \
             patch.object(probe_ip3_http, "request", side_effect=fake_request), \
             patch.object(probe_ip3_http.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "replay was not observed"):
                probe_ip3_http.cancellation_case()

        self.assertEqual(calls[-1], "/_probe/release-cancel-gate")

    def test_initial_202_race_after_gate_is_not_mistaken_for_replay(self):
        calls = []
        state = {"completed": False}
        GateRaceExecutor.state = state

        def fake_request(path, *, payload=None, headers=None, method=None):
            calls.append((path, method))
            if path == "/_probe/cancel-gate":
                state["completed"] = True
                return 200, {"held": True}, {}
            if path == "/_probe/release-cancel-gate":
                return 200, {"released": True}, {}
            self.fail(f"request after premature initial 202: {path}")

        with patch.object(probe_ip3_http.concurrent.futures, "ThreadPoolExecutor", GateRaceExecutor), \
             patch.object(probe_ip3_http, "request", side_effect=fake_request), \
             patch.object(probe_ip3_http.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "completed while entering its gate.*http_status=202"):
                probe_ip3_http.cancellation_case()

        self.assertEqual(calls, [
            ("/_probe/cancel-gate", None),
            ("/_probe/release-cancel-gate", "POST"),
        ])

    def test_202_without_idempotency_replay_header_is_rejected(self):
        calls = []

        def fake_request(path, *, payload=None, headers=None, method=None):
            calls.append(path)
            if path == "/_probe/cancel-gate":
                return 200, {"held": True}, {}
            if path == "/analysis":
                return 202, {"run_id": "run-cancel", "status": "running"}, {}
            if path == "/_probe/release-cancel-gate":
                return 200, {"released": True}, {}
            self.fail(f"unexpected HTTP request: {path}")

        with patch.object(probe_ip3_http.concurrent.futures, "ThreadPoolExecutor", ImmediateExecutor), \
             patch.object(probe_ip3_http, "request", side_effect=fake_request), \
             patch.object(probe_ip3_http.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "replay_header=None"):
                probe_ip3_http.cancellation_case()

        self.assertEqual(calls[-1], "/_probe/release-cancel-gate")


if __name__ == "__main__":
    unittest.main()
