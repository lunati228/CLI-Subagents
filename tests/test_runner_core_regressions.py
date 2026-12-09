"""Issue-2 core/cli regressions for runner.py: CORE-15 (cancelled-while-queued launch)."""

import json
import os
import sys
import threading
import unittest
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import accounts, jobs
from cli_subagents.config import Account, load_config, save_config
from cli_subagents.runner import Runner
from cli_subagents.runtimes.base import CANCELLED, SUCCESS, AttemptResult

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


if __name__ == "__main__":
    unittest.main()
