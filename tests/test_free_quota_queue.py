"""Free OpenCode quota that no new exit can restore, and jobs waiting for OpenCode's job slot."""

import os
import sys
import time
import unittest
from unittest.mock import patch

from cli_subagents import accounts, jobs, limits
from cli_subagents.config import QuotaPool, load_config, save_config
from cli_subagents.runner import CONTINUATION_QUEUE_SECONDS, QUEUE_TIMEOUT_SECONDS, Runner, queue_seconds
from test_opencode import OpenCodeHome

FREE = "opencode/deepseek-v4.1-flash-free"


class FreeQuotaTests(OpenCodeHome):
    def setUp(self):
        super().setUp()
        os.environ["FAKE_OPENCODE_SCENARIO"] = "free_limit"

    def configure(self, *, exit_code, pool=True):
        marker = self.root / "fresh-exit"
        os.environ["FAKE_OPENCODE_FAIL_UNTIL"] = str(marker)
        script = self.root / "hook.py"
        switch = f"from pathlib import Path\nPath({str(marker)!r}).write_text('ok')\n" if exit_code == 0 else ""
        script.write_text(f"import sys\n{switch}print('switched' if {exit_code} == 0 else 'all exits used up')\n"
                          f"sys.exit({exit_code})\n", encoding="utf-8")
        config = load_config()
        runtime = config.runtime("opencode")
        runtime.on_limit = f'"{sys.executable}" "{script}"'
        runtime.default_model = FREE
        runtime.pools = [QuotaPool("deepseek-free", ["opencode/*-free"])] if pool else []
        save_config(config)

    def run_job(self, **values):
        record = jobs.create_job(runtime="opencode", prompt="task", cwd=str(self.project), access="read",
                                 start=False, model=FREE, **values)
        runner = Runner(record["job_id"])
        runner.run()
        return jobs.read_status(runner.job_id)

    def test_used_up_free_quota_blocks_the_free_pool_until_the_reset(self):
        self.configure(exit_code=2)
        status = self.run_job()
        self.assertEqual(status["outcome"], "usage_limit")
        record = accounts.load_usage("opencode").get("primary") or {}
        until = accounts.pool_cooldown_until(record, "deepseek-free")
        self.assertIsNotNone(until, record)
        self.assertEqual(time.strftime("%H:%M", time.gmtime(until)), "00:00")
        # The reset time is exact, so no job is let through early to probe it.
        self.assertNotIn("cooldown_probe_at", record["pools"]["deepseek-free"])
        # The account itself stays usable for models outside the free tier.
        self.assertIsNone(accounts.cooldown_until(record))
        # New jobs and "resume" messages are refused at once, with the reset time.
        for continuation in (None, status["job_id"]):
            with self.subTest(continuation=continuation), self.assertRaises(limits.LimitError) as refused:
                limits.admit(load_config(), "opencode", model=FREE, continuation=continuation)
            self.assertIn("(pool deepseek-free) is at its usage limit until", str(refused.exception))

    def test_without_a_pool_nothing_blocks_the_next_start(self):
        # What happened on 2026-12-18: each "resume" started and failed again a minute later.
        self.configure(exit_code=2, pool=False)
        self.assertEqual(self.run_job()["outcome"], "usage_limit")
        self.assertEqual(limits.admit(load_config(), "opencode", model=FREE).account, "primary")

    def test_a_working_hook_leaves_no_cooldown(self):
        self.configure(exit_code=0)
        status = self.run_job()
        record = accounts.load_usage("opencode").get("primary") or {}
        self.assertIsNone(accounts.pool_cooldown_until(record, "deepseek-free"), record)
        self.assertEqual((status["outcome"], len(status["attempts"])), ("success", 2))


class QueueTests(OpenCodeHome):
    def test_queue_minutes_round_trip_and_default(self):
        config = load_config()
        runtime = config.runtime("opencode")
        self.assertEqual(runtime.queue_minutes, 15)
        self.assertEqual(queue_seconds(runtime, False), QUEUE_TIMEOUT_SECONDS)
        self.assertEqual(queue_seconds(runtime, True), CONTINUATION_QUEUE_SECONDS)
        runtime.queue_minutes = 120
        save_config(config)
        runtime = load_config().runtime("opencode")
        self.assertEqual(runtime.queue_minutes, 120)
        self.assertEqual((queue_seconds(runtime, False), queue_seconds(runtime, True)), (7200, 7200))
        self.assertIn("queue_minutes = 120", (self.home / "config.toml").read_text(encoding="utf-8"))

    def test_bad_values_are_refused(self):
        for value in ("0", "-5", '"long"', "1.5"):
            with self.subTest(value=value):
                (self.home / "config.toml").write_text(f"[opencode]\nqueue_minutes = {value}\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_config()

    def test_a_job_that_never_got_the_slot_says_why(self):
        config = load_config()
        config.runtime("opencode").queue_minutes = 2
        save_config(config)
        record = jobs.create_job(runtime="opencode", prompt="task", cwd=str(self.project), access="read", start=False)
        runner = Runner(record["job_id"])
        self.assertEqual(runner.queue_seconds, 120)
        with patch.object(time, "time", return_value=runner.spec.created + 60):
            message = runner._no_account_message(set())
        self.assertIn("OpenCode's 1 job slot stayed taken by other jobs for 2 minutes", message)
        self.assertNotIn("another account", message)


if __name__ == "__main__":
    unittest.main()
