from __future__ import annotations

import unittest
from unittest.mock import patch

from scripts import probe_ip3_http


class ImmediateFuture:
    def __init__(self, value):
        self.value = value

    def done(self):
        return True

    def result(self, timeout=None):
        return self.value


class ImmediateExecutor:
    def __init__(self, max_workers=1):
        self.max_workers = max_workers

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def submit(self, function, *args, **kwargs):
        return ImmediateFuture(function(*args, **kwargs))


class Ip3HttpProbeTests(unittest.TestCase):
    def test_cancellation_accepts_initial_running_response_then_verifies_terminal_replay(self):
        run_id = "synthetic-run"
        analysis_calls = 0

        def fake_request(path, *, payload=None, headers=None, method=None):
            nonlocal analysis_calls
            if path == "/analysis":
                analysis_calls += 1
                if analysis_calls < 3:
                    return 202, {"run_id": run_id, "status": "running"}, {
                        "idempotency-replay": "true" if analysis_calls == 2 else "false"
                    }
                return 409, {"run_id": run_id, "status": "cancelled"}, {
                    "idempotency-replay": "true"
                }
            if path == "/_probe/cancel-gate":
                return 200, {"held": True}, {}
            if path == "/_probe/release-cancel-gate":
                return 200, {"released": True}, {}
            if path == f"/runs/{run_id}/cancel":
                return 202, {"run_id": run_id, "status": "cancellation_requested"}, {}
            if path == f"/runs/{run_id}":
                return 200, {"run_id": run_id, "status": "cancelled", "cancel_requested": True}, {}
            raise AssertionError(f"unexpected probe path: {path}")

        with patch.object(probe_ip3_http.concurrent.futures, "ThreadPoolExecutor", ImmediateExecutor), \
             patch.object(probe_ip3_http, "request", side_effect=fake_request):
            result = probe_ip3_http.cancellation_case()

        self.assertEqual(result["initial_http_status"], 202)
        self.assertEqual(result["running_replay_status"], 202)
        self.assertEqual(result["replay_header"], "true")
        self.assertEqual(result["cancel_status"], 202)
        self.assertEqual(result["final_http_status"], 409)
        self.assertEqual(result["final_status"], "cancelled")
        self.assertEqual(result["persisted_status"], "cancelled")
        self.assertTrue(result["cancel_requested"])


if __name__ == "__main__":
    unittest.main()
