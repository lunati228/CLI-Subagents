"""Issue-2 core/cli regressions for runner.py: CORE-10/15/16/17/19/28/34."""

import io
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import accounts, jobs
from cli_subagents.config import Account, load_config, save_config
from cli_subagents.fsutil import write_text
from cli_subagents.runner import Runner
from cli_subagents.runtimes.base import CANCELLED, SUCCESS, TIMEOUT, USAGE_LIMIT, AttemptResult

HERE = os.path.dirname(os.path.abspath(__file__))


class CancelledWhileQueuedTests(TempHome):
    def setUp(self):
        super().setUp()
        os.environ["CLI_SUBAGENTS_CODEX_COMMAND"] = json.dumps([sys.executable, os.path.join(HERE, "fake_codex.py")])
        config = load_config()
        for name, runtime in config.runtimes.items():
            if name == "opencode":
                continue
            runtime.primary = self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.include_primary = False
            runtime.accounts = [Account(a, self.root / name / a) for a in ("a1", "a2")]
            runtime.failover = "on-limit"
            runtime.when_full = "queue"
        save_config(config)

    def runner(self):
        record = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project),
                                 account="a1", access="read", start=False)
        return Runner(record["job_id"])

    def a1_is_free(self):
        lease = accounts.try_lease(load_config().runtime("codex"), load_config().runtime("codex").find("a1"))
        if lease is None:
            return False
        lease.release()
        return True

    def test_cancel_during_queue_sleep_aborts_before_launch(self):
        runner = self.runner()
        competitor = accounts.try_lease(runner.runtime_config, runner.runtime_config.find("a1"))
        self.assertIsNotNone(competitor)

        def cancel_then_release():
            (runner.folder / "cancel").write_text("cancelled", encoding="utf-8")
            competitor.release()

        timer = threading.Timer(0.4, cancel_then_release)
        timer.start()
        lease = None
        try:
            lease = runner._wait_for_account(set(), pinned="a1")
            self.assertIsNone(lease)
        finally:
            timer.cancel()
            if lease is not None:
                lease.release()
            if not competitor.handle.closed:
                competitor.release()
        self.assertTrue(self.a1_is_free())

    def test_cancel_after_lease_acquisition_releases_the_lease(self):
        runner = self.runner()
        original_acquire = accounts.acquire

        def acquire_then_cancel(config, **kwargs):
            result = original_acquire(config, **kwargs)
            if result[0] is not None:
                (runner.folder / "cancel").write_text("cancelled", encoding="utf-8")
            return result

        with patch.object(accounts, "acquire", side_effect=acquire_then_cancel):
            lease = runner._wait_for_account(set(), pinned="a1")
        try:
            self.assertIsNone(lease)
        finally:
            if lease is not None:
                lease.release()
        self.assertTrue(self.a1_is_free())

    def test_cancel_during_prep_never_launches_worker(self):
        runner = self.runner()
        lease = accounts.try_lease(runner.runtime_config, runner.runtime_config.find("a1"))
        self.assertIsNotNone(lease)
        real_prepare = runner.runtime.prepare

        def prepare_then_cancel(config, account, spec):
            (runner.folder / "cancel").write_text("cancelled", encoding="utf-8")
            return real_prepare(config, account, spec)

        try:
            with patch.object(runner.runtime, "prepare", side_effect=prepare_then_cancel):
                result = runner._attempt(lease, "task")
        finally:
            lease.release()
        self.assertEqual(result.outcome, CANCELLED, result)
        self.assertTrue(result.before_start)
        self.assertTrue(runner.attempts[0]["before_start"])
        self.assertEqual(self.records(), [])
        self.assertTrue(self.a1_is_free())

    def test_run_rechecks_cancellation_immediately_before_attempt(self):
        runner = self.runner()
        lease = accounts.try_lease(runner.runtime_config, runner.runtime_config.find("a1"))
        self.assertIsNotNone(lease)
        attempts = []

        def wait_then_cancel(*args, **kwargs):
            (runner.folder / "cancel").write_text("cancelled", encoding="utf-8")
            return lease

        def attempt(*args, **kwargs):
            attempts.append(args)
            return AttemptResult(SUCCESS, text="done", session_id="s1")

        with patch.object(runner, "_wait_for_account", side_effect=wait_then_cancel), \
                patch.object(runner, "_attempt", side_effect=attempt):
            code = runner.run()
        self.assertEqual(code, 1)
        self.assertEqual(attempts, [])
        self.assertEqual(jobs.read_status(runner.job_id)["outcome"], "cancelled")
        self.assertTrue(self.a1_is_free())


class StubParser:
    session_id = None
    last_text = ""

    def feed(self, event):
        return None

    def progress(self):
        return {}


class PumpTests(TempHome):
    """CORE-16 (EOF while the process lives) and CORE-17 (exit hidden by busy stdout)."""

    def setUp(self):
        super().setUp()
        config = load_config()
        for name, runtime in config.runtimes.items():
            if name == "opencode":
                continue
            runtime.primary = self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.include_primary = False
            runtime.accounts = [Account(a, self.root / name / a) for a in ("a1", "a2")]
            runtime.failover = "on-limit"
            runtime.when_full = "queue"
        save_config(config)
        record = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), access="read", start=False)
        self.runner = Runner(record["job_id"])
        self.account = load_config().runtime("codex").find("a1")

    def test_eof_then_exit_after_deadline_is_timeout_not_success(self):
        exited = threading.Event()
        timer = threading.Timer(1.5, exited.set)
        timer.start()

        class EofProcess:
            pid = 424242
            stdin = io.BytesIO()
            stdout = []  # closes at once, while the process runs on

            def poll(self):
                return 0 if exited.is_set() else None

        killed = []
        started = time.monotonic()
        try:
            with patch("cli_subagents.runner.kill_tree", side_effect=lambda pid: killed.append(pid)):
                result = self.runner._pump(EofProcess(), "task", StubParser(), self.account,
                                           io.BytesIO(), time_limit=0.5)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started
        self.assertEqual(result, TIMEOUT)
        self.assertEqual(killed, [424242])
        self.assertLess(elapsed, 1.4)  # stopped at the deadline, not when the process exited

    def test_busy_stdout_does_not_hide_worker_exit(self):
        stop = threading.Event()

        class BusyStdout:
            def __iter__(self):
                while not stop.is_set():
                    yield b'{"type":"x"}\n'

        class BusyProcess:
            pid = 424243
            stdin = io.BytesIO()
            stdout = BusyStdout()

            def poll(self):
                return 0  # the worker is gone; a descendant keeps stdout busy

        class SlowParser(StubParser):
            def feed(self, event):
                time.sleep(0.002)  # the consumer stays behind the producer
                return None

        started = time.monotonic()
        try:
            with patch("cli_subagents.runner.EARLY_DRAIN_SECONDS", 0.5):
                result = self.runner._pump(BusyProcess(), "task", SlowParser(), self.account,
                                           io.BytesIO(), time_limit=10)
        finally:
            stop.set()
        self.assertIsNone(result)  # worker's real outcome, not TIMEOUT
        self.assertLess(time.monotonic() - started, 5)


class CooldownOrderTests(TempHome):
    """CORE-19: the cooldown must be published before the lease is released."""

    def setUp(self):
        super().setUp()
        config = load_config()
        for name, runtime in config.runtimes.items():
            if name == "opencode":
                continue
            runtime.primary = self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.include_primary = False
            runtime.accounts = [Account(a, self.root / name / a) for a in ("a1", "a2")]
            runtime.failover = "on-limit"
            runtime.when_full = "queue"
        save_config(config)

    def test_cooldown_is_published_before_lease_release(self):
        record = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), access="read", start=False)
        runner = Runner(record["job_id"])
        order = []

        class FakeLease:
            account = Account("a1", self.root / "a1")

            def release(self):
                order.append("release")

        real_set_cooldown = accounts.set_cooldown

        def publish(*args, **kwargs):
            order.append("cooldown")
            real_set_cooldown(*args, **kwargs)

        limited = AttemptResult(USAGE_LIMIT, message="quota gone")
        with patch.object(runner, "_wait_for_account", side_effect=[FakeLease(), None]), \
                patch.object(runner, "_attempt_with_capacity_retries", return_value=limited), \
                patch.object(accounts, "set_cooldown", side_effect=publish):
            code = runner.run()
        self.assertEqual(code, 1)
        self.assertEqual(order, ["cooldown", "release"])
        self.assertIsNotNone(accounts.cooldown_until(accounts.load_usage("codex").get("a1")))


class TransferRecoveryTests(TempHome):
    """CORE-10: a failed session transfer must carry the original task, not claim a summary."""

    def setUp(self):
        super().setUp()
        config = load_config()
        for name, runtime in config.runtimes.items():
            if name == "opencode":
                continue
            runtime.primary = self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.include_primary = False
            runtime.accounts = [Account(a, self.root / name / a) for a in ("a1", "a2")]
            runtime.failover = "on-limit"
            runtime.when_full = "queue"
        save_config(config)

    def test_failed_transfer_starts_new_session_with_original_task(self):
        original = jobs.create_job(runtime="codex", prompt="ORIGINAL TASK: paint the fence green",
                                     cwd=str(self.project), account="a1", access="read", start=False)
        jobs.update_status(original["job_id"], state="done", outcome="success", finished_at=time.time(),
                           session_id="sess-orig",
                           attempts=[{"account": "a1", "before_start": False, "session_id": "sess-orig",
                                      "outcome": "success", "ended_at": time.time()}])
        write_text(jobs.job_dir(original["job_id"]) / "result.md", "PREVIOUS OUTPUT TAIL MARKER: two coats done")

        from cli_subagents.runtimes.codex import CodexRuntime
        captured = {}

        def launch(config, account, spec, prompt, setup):
            captured["prompt"] = prompt
            raise RuntimeError("captured")

        # get_runtime() builds a fresh instance per call, so patch the class.
        with patch.object(CodexRuntime, "transfer_session", lambda self, *args: False, create=True):
            continuation = jobs.create_job(runtime="codex", prompt="follow up: now paint the gate",
                                             cwd=str(self.project), account="a2", access="read",
                                             resume_job=original["job_id"], start=False)
            runner = Runner(continuation["job_id"])
            with patch.object(runner.runtime, "launch", side_effect=launch):
                runner.run()
        prompt = captured["prompt"]
        self.assertIn("ORIGINAL TASK: paint the fence green", prompt)
        self.assertIn("PREVIOUS OUTPUT TAIL MARKER", prompt)
        self.assertIn("follow up: now paint the gate", prompt)
        warnings = "\n".join(jobs.read_status(continuation["job_id"]).get("warnings") or [])
        self.assertIn("could not move the session from a1", warnings)
        self.assertNotIn("with a summary", warnings)
        self.assertIn("original task", warnings)


    def test_huge_previous_output_is_tail_read_not_whole_read(self):
        # L1: the fallback tail must come from _read_tail, not a whole-file read_text
        # of a potentially huge result.md; the resulting text stays strip()[-4000:].
        original = jobs.create_job(runtime="codex", prompt="ORIGINAL TASK: paint the fence green",
                                     cwd=str(self.project), account="a1", access="read", start=False)
        jobs.update_status(original["job_id"], state="done", outcome="success", finished_at=time.time(),
                           session_id="sess-orig",
                           attempts=[{"account": "a1", "before_start": False, "session_id": "sess-orig",
                                      "outcome": "success", "ended_at": time.time()}])
        body = "a" * 200_000 + "0123456789" * 10 + "ENDMARKER"
        write_text(jobs.job_dir(original["job_id"]) / "result.md", body + "\n")
        expected_tail = (body + "\n").strip()[-4000:]

        continuation = jobs.create_job(runtime="codex", prompt="follow up: now paint the gate",
                                         cwd=str(self.project), access="read",
                                         resume_job=original["job_id"], start=False)
        runner = Runner(continuation["job_id"])
        real_read_text = Path.read_text

        def guard(self, *args, **kwargs):
            if self.name == "result.md":
                raise OSError("whole-file read of result.md is forbidden")
            return real_read_text(self, *args, **kwargs)

        with patch.object(Path, "read_text", guard):
            fallback = runner._continuation_fallback()
        self.assertIsNotNone(fallback)
        text, has_task, has_tail = fallback
        self.assertTrue(has_task)
        self.assertTrue(has_tail)
        self.assertIn(f"<previous_output>\n{expected_tail}\n</previous_output>", text)

    def test_no_previous_output_still_recovers_original_task(self):
        # CORE-10a: no result.md (the previous job produced no text) must not lose the task.
        original = jobs.create_job(runtime="codex", prompt="ORIGINAL TASK: paint the fence green",
                                     cwd=str(self.project), account="a1", access="read", start=False)
        jobs.update_status(original["job_id"], state="done", outcome="success", finished_at=time.time(),
                           session_id="sess-orig",
                           attempts=[{"account": "a1", "before_start": False, "session_id": "sess-orig",
                                      "outcome": "success", "ended_at": time.time()}])
        self.assertFalse((jobs.job_dir(original["job_id"]) / "result.md").exists())

        from cli_subagents.runtimes.codex import CodexRuntime
        captured = {}

        def launch(config, account, spec, prompt, setup):
            captured["prompt"] = prompt
            raise RuntimeError("captured")

        with patch.object(CodexRuntime, "transfer_session", lambda self, *args: False, create=True):
            continuation = jobs.create_job(runtime="codex", prompt="follow up: now paint the gate",
                                             cwd=str(self.project), account="a2", access="read",
                                             resume_job=original["job_id"], start=False)
            runner = Runner(continuation["job_id"])
            with patch.object(runner.runtime, "launch", side_effect=launch):
                runner.run()
        self.assertIn("ORIGINAL TASK: paint the fence green", captured["prompt"])
        self.assertIn("follow up: now paint the gate", captured["prompt"])
        warnings = "\n".join(jobs.read_status(continuation["job_id"]).get("warnings") or [])
        self.assertIn("original task", warnings)
        self.assertNotIn("previous output", warnings)

    def test_second_hop_preserves_original_task(self):
        # CORE-10b: after a usage-limit failover hop, the fallback must not drop the root task.
        original = jobs.create_job(runtime="codex", prompt="ORIGINAL TASK: paint the fence green",
                                     cwd=str(self.project), account="a1", access="read", start=False)
        jobs.update_status(original["job_id"], state="done", outcome="success", finished_at=time.time(),
                           session_id="sess-orig",
                           attempts=[{"account": "a1", "before_start": False, "session_id": "sess-orig",
                                      "outcome": "success", "ended_at": time.time()}])
        write_text(jobs.job_dir(original["job_id"]) / "result.md", "PREVIOUS OUTPUT TAIL MARKER")

        from cli_subagents.runtimes.codex import CodexRuntime

        class FakeLease:
            def __init__(self, account):
                self.account = account

            def release(self):
                pass

        with patch.object(CodexRuntime, "transfer_session", lambda self, *args: False, create=True):
            continuation = jobs.create_job(runtime="codex", prompt="follow up: now paint the gate",
                                             cwd=str(self.project), access="read",
                                             resume_job=original["job_id"], start=False)
        runner = Runner(continuation["job_id"])
        leases = [FakeLease(Account(name, self.root / name)) for name in ("a2", "a1")]
        seen = []

        def attempt(lease, prompt, session, owner, fallback):
            seen.append({"account": lease.account.name, "prompt": prompt, "fallback": fallback})
            if len(seen) == 1:
                return AttemptResult(USAGE_LIMIT, message="quota gone", text="SECOND PARTIAL", session_id="s-new")
            return AttemptResult(SUCCESS, text="done", session_id="s-final")

        with patch.object(runner, "_wait_for_account", side_effect=leases), \
                patch.object(runner, "_attempt_with_capacity_retries", side_effect=attempt):
            runner.run()
        self.assertEqual(len(seen), 2)
        self.assertIn("ORIGINAL TASK: paint the fence green", seen[1]["fallback"])
        self.assertIn("SECOND PARTIAL", seen[1]["fallback"])


    def test_failover_without_transfer_launches_composed_fallback(self):
        # CORE-10 round 2: codex has no transfer_session. After a usage-limit failover
        # the next attempt starts a new session (session=None), so the fallback swap in
        # _attempt never fires: the launched prompt itself must carry the root task.
        original = jobs.create_job(runtime="codex", prompt="ORIGINAL TASK: paint the fence green",
                                     cwd=str(self.project), account="a1", access="read", start=False)
        # No account on the attempt: resume_account stays None, so failover stays enabled.
        jobs.update_status(original["job_id"], state="done", outcome="success", finished_at=time.time(),
                           session_id="sess-orig",
                           attempts=[{"before_start": False, "session_id": "sess-orig",
                                      "outcome": "success", "ended_at": time.time()}])
        write_text(jobs.job_dir(original["job_id"]) / "result.md", "PREVIOUS OUTPUT TAIL MARKER: two coats done")

        continuation = jobs.create_job(runtime="codex", prompt="follow up: now paint the gate",
                                         cwd=str(self.project), access="read",
                                         resume_job=original["job_id"], start=False)
        runner = Runner(continuation["job_id"])
        self.assertFalse(hasattr(runner.runtime, "transfer_session"))
        with patch.dict(os.environ, {"FAKE_CODEX_LIMITED": "a1,a2"}):
            runner.run()
        launched = [record["stdin"] for record in self.records()]
        self.assertEqual(len(launched), 2)  # both accounts hit their limit, in turn
        second = launched[1]
        self.assertIn("ORIGINAL TASK: paint the fence green", second)
        self.assertIn("PREVIOUS OUTPUT TAIL MARKER", second)
        self.assertIn("follow up: now paint the gate", second)


class StderrTailTests(TempHome):
    """CORE-28 (runner half): the stderr tail is read from the end, exactly."""

    def test_tail_is_last_4000_chars(self):
        from cli_subagents.runner import _read_tail

        path = self.root / "stderr.log"
        content = "x" * 100_000 + "TAIL-MARKER"
        path.write_text(content, encoding="utf-8")
        self.assertEqual(_read_tail(path, 4000), content[-4000:])

    def test_tail_handles_multibyte_boundaries(self):
        from cli_subagents.runner import _read_tail

        path = self.root / "stderr.log"
        content = "é" * 10_000 + "z" * 100
        path.write_text(content, encoding="utf-8")
        self.assertEqual(_read_tail(path, 4000), content[-4000:])

    def test_tail_zero_chars_is_empty(self):
        from cli_subagents.runner import _read_tail

        path = self.root / "stderr.log"
        path.write_text("some content", encoding="utf-8")
        self.assertEqual(_read_tail(path, 0), "")

    def test_tail_of_short_and_missing_files(self):
        from cli_subagents.runner import _read_tail

        path = self.root / "stderr.log"
        path.write_text("short", encoding="utf-8")
        self.assertEqual(_read_tail(path, 4000), "short")
        self.assertEqual(_read_tail(self.root / "missing.log", 4000), "")


class ZeroCostTests(TempHome):
    """CORE-34: a known 0.0 cost stays 0.0; None only when no attempt reported one."""

    def runner_with_attempts(self, attempts):
        record = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), access="read", start=False)
        runner = Runner(record["job_id"])
        runner.attempts = attempts
        return runner

    def test_known_zero_cost_is_preserved(self):
        from cli_subagents import tools

        runner = self.runner_with_attempts([{"account": "a1", "cost_usd": 0.0}])
        runner.finish(SUCCESS, "done")
        status = jobs.read_status(runner.job_id)
        self.assertIsNotNone(status.get("cost_usd"))
        self.assertEqual(status["cost_usd"], 0.0)
        self.assertIsInstance(status["cost_usd"], float)
        self.assertEqual(tools.summarize(status).get("cost_usd"), 0.0)

    def test_no_reported_cost_stays_none(self):
        runner = self.runner_with_attempts([{"account": "a1"}])
        runner.finish(SUCCESS, "done")
        self.assertIsNone(jobs.read_status(runner.job_id).get("cost_usd"))

    def test_costs_sum_with_zero_attempt(self):
        runner = self.runner_with_attempts([{"account": "a1", "cost_usd": 0.0},
                                            {"account": "a2", "cost_usd": 1.5}])
        runner.finish(SUCCESS, "done")
        self.assertEqual(jobs.read_status(runner.job_id)["cost_usd"], 1.5)


if __name__ == "__main__":
    unittest.main()
