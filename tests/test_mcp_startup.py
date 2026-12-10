import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import mcp_server, tools

HEAVY = [
    "cli_subagents.accounts",
    "cli_subagents.jobs",
    "cli_subagents.limits",
    "cli_subagents.messages",
    "cli_subagents.plans",
    "cli_subagents.quota",
    "cli_subagents.spend",
    "cli_subagents.usage_view",
]


class LazyImportTests(unittest.TestCase):
    def test_mcp_entry_imports_no_heavy_module_until_a_tool_needs_it(self):
        src = str(Path(__file__).resolve().parents[1] / "src")
        script = (
            "import sys, json\n"
            "import cli_subagents.mcp_server\n"
            "import cli_subagents.tools as tools\n"
            f"heavy = {HEAVY!r}\n"
            "absent_before = [m for m in heavy if m not in sys.modules]\n"
            "try:\n"
            "    tools.call('check_parent_messages', {}, worker_job='20260101-000000-abcdef')\n"
            "except Exception:\n"
            "    pass\n"
            "print(json.dumps({'absent_before': absent_before,\n"
            "                  'messages_after': 'cli_subagents.messages' in sys.modules}))\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
        env["CLI_SUBAGENTS_HOME"] = tempfile.mkdtemp(prefix="csa-u3-lazy-")
        out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                             encoding="utf-8", env=env, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(sorted(got["absent_before"]), sorted(HEAVY),
                         f"heavy modules imported eagerly: {sorted(set(HEAVY) - set(got['absent_before']))}")
        self.assertTrue(got["messages_after"], "messages must load on first tool use")


class StartupDeferredTests(TempHome):
    def test_startup_returns_before_cleanup_and_cleanup_runs_deferred(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_clean(days):
            calls.append((days, threading.current_thread()))
            started.set()
            release.wait(timeout=10)
            return 0

        main_thread = threading.current_thread()
        with patch("cli_subagents.jobs.clean_old_jobs", fake_clean):
            runner = threading.Thread(target=tools.startup)
            runner.start()
            runner.join(timeout=3)
            try:
                self.assertFalse(runner.is_alive(), "startup() blocked on clean_old_jobs")
                self.assertTrue(started.wait(timeout=3), "deferred cleanup never ran")
                self.assertEqual(len(calls), 1)
                self.assertIsInstance(calls[0][0], int)
                self.assertIsNot(calls[0][1], main_thread,
                                 "cleanup must run off the startup thread")
            finally:
                release.set()
                runner.join(timeout=10)
                thread = getattr(tools, "_startup_thread", None)
                if thread is not None:
                    thread.join(timeout=10)


class BoundedServeTests(unittest.TestCase):
    def test_every_request_is_answered(self):
        requests = [{"jsonrpc": "2.0", "id": i, "method": "ping"} for i in range(12)]
        stdin = io.BytesIO(("\n".join(json.dumps(r) for r in requests) + "\n").encode())
        stdout = io.BytesIO()
        mcp_server.serve(stdin, stdout)
        lines = [json.loads(line) for line in stdout.getvalue().decode().splitlines() if line.strip()]
        self.assertEqual(sorted(line["id"] for line in lines), list(range(12)))
        self.assertTrue(all(line["result"] == {} for line in lines))

    def _blocking_call(self, release):
        state = {"in_flight": 0, "peak": 0, "calls": 0}
        lock = threading.Lock()

        def fake_call(name, arguments, **kwargs):
            with lock:
                state["calls"] += 1
                state["in_flight"] += 1
                state["peak"] = max(state["peak"], state["in_flight"])
            release.wait(timeout=10)
            with lock:
                state["in_flight"] -= 1
            return {"ok": True}

        return fake_call, state

    def _tool_line(self, request_id):
        return json.dumps({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                           "params": {"name": "subagent_wait", "arguments": {"job_ids": ["j"]}}})

    def test_peak_concurrency_is_bounded_and_drain_delivers(self):
        release = threading.Event()
        fake_call, state = self._blocking_call(release)
        total = 20
        stdin = io.BytesIO(("\n".join(self._tool_line(i) for i in range(total)) + "\n").encode())
        stdout = io.BytesIO()
        with patch("cli_subagents.mcp_server.tools.call", fake_call):
            server_thread = threading.Thread(target=mcp_server.serve, args=(stdin, stdout), daemon=True)
            server_thread.start()
            # All workers busy, the rest queued: peak must be exactly the bound.
            end = time.monotonic() + 5
            while time.monotonic() < end and state["calls"] < mcp_server.MAX_REQUEST_WORKERS:
                time.sleep(0.01)
            self.assertEqual(state["calls"], mcp_server.MAX_REQUEST_WORKERS)
            self.assertEqual(state["peak"], mcp_server.MAX_REQUEST_WORKERS)
            release.set()
            server_thread.join(timeout=10)
        self.assertFalse(server_thread.is_alive())
        lines = [json.loads(line) for line in stdout.getvalue().decode().splitlines() if line.strip()]
        self.assertEqual(sorted(line["id"] for line in lines), list(range(total)))
        self.assertLessEqual(state["peak"], mcp_server.MAX_REQUEST_WORKERS)

    def test_queued_work_never_starts_after_drain_timeout(self):
        release = threading.Event()
        fake_call, state = self._blocking_call(release)
        total = mcp_server.MAX_REQUEST_WORKERS + 2
        stdin = io.BytesIO(("\n".join(self._tool_line(i) for i in range(total)) + "\n").encode())
        stdout = io.BytesIO()
        with patch("cli_subagents.mcp_server.tools.call", fake_call), \
                patch.object(mcp_server, "SHUTDOWN_JOIN_SECONDS", 0.3):
            server_thread = threading.Thread(target=mcp_server.serve, args=(stdin, stdout), daemon=True)
            server_thread.start()
            end = time.monotonic() + 5
            while time.monotonic() < end and state["calls"] < mcp_server.MAX_REQUEST_WORKERS:
                time.sleep(0.01)
            self.assertEqual(state["calls"], mcp_server.MAX_REQUEST_WORKERS)
            server_thread.join(timeout=5)  # EOF drain times out; serve returns
            self.assertFalse(server_thread.is_alive())
            release.set()
            time.sleep(0.5)
        self.assertEqual(state["calls"], mcp_server.MAX_REQUEST_WORKERS,
                         "queued requests must not start after serve() returned")

    def test_ping_stays_responsive_when_workers_are_full_of_long_waits(self):
        release = threading.Event()
        allow_ping = threading.Event()
        fake_call, state = self._blocking_call(release)
        workers = mcp_server.MAX_REQUEST_WORKERS

        def stdin_lines():
            for i in range(workers):
                yield (self._tool_line(i) + "\n").encode()
            allow_ping.wait(timeout=10)
            yield (json.dumps({"jsonrpc": "2.0", "id": "ping-1", "method": "ping"}) + "\n").encode()
            release.wait(timeout=10)

        stdout = io.BytesIO()
        with patch("cli_subagents.mcp_server.tools.call", fake_call):
            server_thread = threading.Thread(
                target=mcp_server.serve, args=(stdin_lines(), stdout), daemon=True)
            server_thread.start()
            end = time.monotonic() + 5
            while time.monotonic() < end and state["calls"] < workers:
                time.sleep(0.01)
            self.assertEqual(state["calls"], workers)
            allow_ping.set()
            end = time.monotonic() + 5
            ping_seen = False
            while time.monotonic() < end:
                if b'"ping-1"' in stdout.getvalue():
                    ping_seen = True
                    break
                time.sleep(0.01)
            self.assertTrue(ping_seen, "ping must answer while every worker waits")
            release.set()
            server_thread.join(timeout=10)
        self.assertFalse(server_thread.is_alive())

if __name__ == "__main__":
    unittest.main()
