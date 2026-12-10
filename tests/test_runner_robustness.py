"""Runner regressions: process trees, continuations, caps, budgets and live events."""

import contextlib
import io
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time
import tomllib
import unittest
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import accounts, jobs, limits, messages, quota, tools
from cli_subagents.config import Account, QuotaPool, load_config, save_config
from cli_subagents.fsutil import kill_tree, process_start_time, same_process
from cli_subagents.runner import Runner
from cli_subagents.runtimes.base import AUTH, ERROR, NO_ACCOUNT, SUCCESS, USAGE_LIMIT, AttemptResult, JobSpec
from cli_subagents.runtimes.codex import CodexRuntime

HERE = Path(__file__).resolve().parent


class RobustnessBase(TempHome):
    def setUp(self):
        super().setUp()
        os.environ.update(
            CLAUDE_CONFIG_DIR=str(self.primary), CODEX_HOME=str(self.root / "codex"),
            CLI_SUBAGENTS_CODEX_COMMAND=json.dumps([sys.executable, str(HERE / "fake_codex.py")]),
            CLI_SUBAGENTS_AGY_COMMAND=json.dumps([sys.executable, str(HERE / "fake_agy.py")]),
        )
        for key in ("FAKE_CODEX_LIMITED", "FAKE_CLAUDE_DELAY", "FAKE_AGY_SCENARIO"):
            os.environ.pop(key, None)
        config = load_config()
        for name, runtime in config.runtimes.items():
            if name == "opencode":  # the native profile has its own adapter tests
                continue
            runtime.primary = self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.include_primary = False
            runtime.accounts = [Account(account, self.root / name / account) for account in ("a1", "a2")]
            runtime.failover = "on-limit"
            runtime.when_full = "queue"
        save_config(config)

    def runner(self, runtime="codex", account=None, model=None):
        record = jobs.create_job(runtime=runtime, prompt="task", cwd=str(self.project), account=account,
                                 model=model, access="read", start=False)
        return Runner(record["job_id"])

    def wait_until(self, predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail("condition did not become true before timeout")


class DescendantCleanupTests(RobustnessBase):
    def executing(self, pid):
        if sys.platform.startswith("linux"):
            try:
                raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
                if raw[raw.rindex(")") + 2:].split()[0] == "Z":
                    return False  # killed orphan waiting for init to reap it
            except FileNotFoundError:
                return False
        return same_process(pid, process_start_time(pid))

    def check_descendant(self, mode):
        child_file = self.root / "child.pid"
        os.environ.update(
            CLI_SUBAGENTS_CODEX_COMMAND=json.dumps([sys.executable, str(HERE / "fake_robust_worker.py")]),
            FAKE_ROBUST_MODE=mode, FAKE_ROBUST_CHILD_PID=str(child_file),
        )
        runner = self.runner(account="a1")
        lease = runner._wait_for_account(set(), pinned="a1")
        try:
            before = time.monotonic()
            result = runner._attempt(lease, "task")
            self.assertEqual(result.outcome, SUCCESS, result)
            self.assertLess(time.monotonic() - before, 10)
            pid = int(child_file.read_text(encoding="ascii"))
            self.assertFalse(self.executing(pid), "descendant survived while its lease was still held")
            self.assertIsNone(accounts.try_lease(runner.runtime_config, lease.account))
        finally:
            lease.release()
            if child_file.exists():
                pid = int(child_file.read_text(encoding="ascii"))
                if self.executing(pid):
                    if os.name == "nt":
                        kill_tree(pid)
                    else:
                        os.kill(pid, 9)

    def test_redirected_descendant_is_dead_before_lease_release(self):
        self.check_descendant("tree")

    def test_descendant_inheriting_stdout_does_not_hold_the_job_open(self):
        self.check_descendant("pipe_tree")

    @unittest.skipUnless(os.name == "nt", "Windows Job Object lifetime")
    def test_runner_death_closes_the_job_object_and_kills_descendants(self):
        child_file = self.root / "child.pid"
        os.environ.update(
            CLI_SUBAGENTS_CODEX_COMMAND=json.dumps([sys.executable, str(HERE / "fake_robust_worker.py")]),
            FAKE_ROBUST_MODE="tree_wait", FAKE_ROBUST_CHILD_PID=str(child_file),
            FAKE_ROBUST_RELEASE=str(self.root / "release"),
        )
        status = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), account="a1", access="read")
        try:
            self.wait_until(child_file.exists)
            status = jobs.read_status(status["job_id"])
            child = int(child_file.read_text(encoding="ascii"))
            self.assertTrue(self.executing(child))
            os.kill(status["runner_pid"], signal.SIGTERM)
            self.wait_until(lambda: not self.executing(child))
        finally:
            jobs.update_status(status["job_id"], state="done")

    @unittest.skipUnless(os.name == "nt", "Windows suspended process assignment")
    def test_failed_job_assignment_cannot_run_the_worker(self):
        from cli_subagents.fsutil import _WindowsJob

        os.environ.update(
            CLI_SUBAGENTS_CODEX_COMMAND=json.dumps([sys.executable, str(HERE / "fake_robust_worker.py")]),
            FAKE_ROBUST_MODE="tree", FAKE_ROBUST_CHILD_PID=str(self.root / "child.pid"),
        )
        runner = self.runner(account="a1")
        with patch.object(_WindowsJob, "start", side_effect=OSError("assignment failed")):
            self.assertEqual(runner.run(), 1)
        self.assertFalse((self.root / "child.pid").exists())
        lease = accounts.try_lease(runner.runtime_config, runner.runtime_config.find("a1"))
        self.assertIsNotNone(lease)
        lease.release()


class ContinuationAccountTests(RobustnessBase):
    def test_internal_continuation_waits_for_its_owner_on_codex_and_antigravity(self):
        for runtime in ("codex", "antigravity"):
            with self.subTest(runtime=runtime):
                runner = self.runner(runtime=runtime)
                held = []
                calls = []

                def attempt(lease, prompt, session, owner, fallback):
                    calls.append((lease.account.name, session, owner))
                    if len(calls) == 1:
                        messages.post_to_worker(runner.job_id, "continue")
                    return AttemptResult(SUCCESS, text="done", session_id="session-a1")

                original_acquire = accounts.acquire

                def acquire(config, **kwargs):
                    if len(calls) == 1 and not held:
                        competitor = accounts.try_lease(config, config.find("a1"))
                        self.assertIsNotNone(competitor)
                        held.append(competitor)
                        threading.Timer(0.15, competitor.release).start()
                    return original_acquire(config, **kwargs)

                with patch.object(runner, "_attempt", side_effect=attempt), patch.object(accounts, "acquire", side_effect=acquire):
                    self.assertEqual(runner.run(), 0)
                self.assertEqual(calls, [("a1", None, None), ("a1", "session-a1", "a1")])

    def test_follow_up_survives_a_usage_limit_failover(self):
        # The follow-up was taken from the inbox for its own turn; when that turn hits a
        # usage limit, the restart on the next account must still carry it.
        for runtime in ("codex", "claude"):
            with self.subTest(runtime=runtime):
                runner = self.runner(runtime=runtime)
                calls = []

                def attempt(lease, prompt, session, owner, fallback):
                    calls.append((lease.account.name, prompt, fallback))
                    if len(calls) == 1:
                        messages.post_to_worker(runner.job_id, "also update the changelog")
                        return AttemptResult(SUCCESS, text="first answer", session_id="s1")
                    if len(calls) == 2:
                        return AttemptResult(USAGE_LIMIT, message="usage limit reached", session_id="s1")
                    return AttemptResult(SUCCESS, text="done")

                with patch.object(runner, "_attempt", side_effect=attempt):
                    self.assertEqual(runner.run(), 0)
                self.assertEqual([call[0] for call in calls], ["a1", "a1", "a2"], calls)
                self.assertIn("also update the changelog", calls[1][1])
                # Codex can't move the session, so the restart gets the task again, follow-up included;
                # Claude continues the session and needs the follow-up only if the move fails.
                restart = calls[2][1] if runtime == "codex" else calls[2][2]
                self.assertIn("task", restart)
                self.assertIn("also update the changelog", restart)


class InboxFinalizationTests(RobustnessBase):
    def test_message_after_final_drain_starts_a_continuation_before_done_is_written(self):
        config = load_config()
        config.max_jobs = 1
        config.runtime("codex").when_full = "refuse"
        save_config(config)
        runner = self.runner(account="a1")
        runner.status(state="running", account="a1", session_id="stale-session")
        (runner.folder / "runner.pid").write_text(str(os.getpid()), encoding="ascii")
        self.assertEqual(messages.close_or_continue(runner.job_id, "final-session", "a1", True), [])
        self.assertEqual(jobs.read_status(runner.job_id)["state"], "running")
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            report = tools.call("subagent_message", {"job_id": runner.job_id, "text": "late follow-up"})
        continued = report["new_job"]["job_id"]
        try:
            spec = jobs.read_spec(continued)
            self.assertEqual((spec.resume_session, spec.resume_account, spec.account), ("final-session", "a1", "a1"))
            self.assertEqual(spec.prompt, "late follow-up")
            self.assertEqual(messages.take_for_worker(runner.job_id), [])
        finally:
            jobs.update_status(continued, state="done")
            jobs.update_status(runner.job_id, state="done")

    def run_queueing(self, results, turns=None, hook=False):
        """Run a job whose every attempt queues a follow-up, then ends with the next result."""

        runner = self.runner()
        sent = []

        def attempt(lease, prompt, session, owner, fallback):
            record = messages.queue_for_worker(runner.job_id, f"follow-up {len(sent) + 1}")
            self.assertIsNotNone(record)
            sent.append(record)
            if hook:
                messages.take_for_hook(runner.job_id)
            return results[len(sent) - 1]

        from cli_subagents import runner as runner_module

        limit = patch.object(runner_module, "MAX_FOLLOW_UP_TURNS", turns) if turns is not None else contextlib.nullcontext()
        with patch.object(runner, "_attempt", side_effect=attempt), limit:
            runner.run()
        status = jobs.read_status(runner.job_id)
        result = jobs.read_result(runner.job_id)["result"]
        return sent, status, result

    def test_follow_up_queued_during_a_run_without_a_session_is_reported(self):
        sent, status, result = self.run_queueing([AttemptResult(SUCCESS, text="done")])
        self.assertEqual(status["outcome"], "success")
        note = [item for item in status["warnings"] if "never read by the worker" in item]
        self.assertEqual(len(note), 1, status["warnings"])
        self.assertIn("without a session to continue", note[0])
        self.assertIn(f"[{sent[0]['id']}] follow-up 1", note[0])
        self.assertTrue(result.startswith("done\n\n"))
        self.assertIn(note[0], result)
        self.assertIn(note[0], tools.call("subagent_result", {"job_id": status["job_id"]})["warnings"])

    def test_follow_up_that_cannot_acquire_an_account_fails_and_reports_undelivered(self):
        runner = self.runner(account="a1")
        sent = []
        waits = 0
        real_wait = runner._wait_for_account

        def wait_once(excluded, prefer=None, pinned=None, **_):
            nonlocal waits
            waits += 1
            if waits == 1:
                return real_wait(excluded, prefer=prefer, pinned=pinned)
            return None

        def attempt(lease, prompt, session, owner, fallback):
            record = messages.queue_for_worker(runner.job_id, "critical follow-up")
            self.assertIsNotNone(record)
            sent.append(record)
            return AttemptResult(SUCCESS, text="first answer", session_id="s1")

        with patch.object(runner, "_wait_for_account", side_effect=wait_once), \
                patch.object(runner, "_attempt", side_effect=attempt):
            code = runner.run()
        status = jobs.read_status(runner.job_id)
        result = jobs.read_result(runner.job_id)["result"]
        self.assertEqual(code, 1)
        self.assertEqual(status["outcome"], "no_account")
        self.assertEqual(status["session_id"], "s1")
        self.assertTrue(any(f"[{sent[0]['id']}] critical follow-up" in w for w in status["warnings"]), status["warnings"])
        self.assertIn(f"[{sent[0]['id']}] critical follow-up", result)

    def test_follow_up_past_the_turn_limit_is_reported(self):
        sent, status, result = self.run_queueing(
            [AttemptResult(SUCCESS, text="first", session_id="s1"), AttemptResult(SUCCESS, text="second", session_id="s1")],
            turns=1)
        self.assertEqual(status.get("follow_up_turns"), 1)
        note = [item for item in status["warnings"] if "never read by the worker" in item]
        self.assertEqual(len(note), 1, status["warnings"])
        self.assertIn("1 follow-up turns", note[0])
        self.assertIn("follow-up 2", note[0])
        self.assertNotIn("follow-up 1", note[0])  # that one had its own turn
        self.assertIn(note[0], result)

    def test_follow_up_queued_before_a_failure_is_reported(self):
        from cli_subagents.runtimes.base import ERROR

        sent, status, result = self.run_queueing([AttemptResult(ERROR, message="worker crashed", session_id="s1")],
                                                 hook=True)
        self.assertEqual(status["outcome"], "error")
        # The inbox hook's text is only a hint, so a message it showed still counts as unread.
        self.assertTrue(any("outcome error" in item and "hook hint) follow-up 1" in item for item in status["warnings"]),
                        status["warnings"])
        self.assertIn("follow-up 1", result)

    def test_follow_ups_the_worker_read_are_not_reported(self):
        runner = self.runner()

        def attempt(lease, prompt, session, owner, fallback):
            messages.queue_for_worker(runner.job_id, "read during the run")
            messages.take_for_worker(runner.job_id)  # check_parent_messages
            return AttemptResult(SUCCESS, text="done")

        with patch.object(runner, "_attempt", side_effect=attempt):
            runner.run()
        self.assertEqual(jobs.read_status(runner.job_id)["warnings"], [])
        self.assertEqual(jobs.read_result(runner.job_id)["result"], "done")

    def test_message_accepted_before_closure_becomes_an_internal_turn(self):
        runner = self.runner()
        report = tools.call("subagent_message", {"job_id": runner.job_id, "text": "follow-up"})
        self.assertEqual(report["delivered"], "queued for the running subagent")
        pending = messages.close_or_continue(runner.job_id, "session", "a1", True)
        self.assertEqual([item["text"] for item in pending], ["follow-up"])
        self.assertFalse((runner.folder / "inbox-closed.json").exists())
        self.assertEqual(messages.close_or_continue(runner.job_id, "session", "a1", True), [])
        self.assertIsNone(messages.queue_for_worker(runner.job_id, "late"))

    def test_acceptance_racing_closure_is_drained_or_rejected(self):
        for _ in range(12):
            runner = self.runner()
            barrier = threading.Barrier(2)
            accepted, drained = [], []

            def send():
                barrier.wait()
                accepted.append(messages.queue_for_worker(runner.job_id, "follow-up"))

            thread = threading.Thread(target=send)
            thread.start()
            barrier.wait()
            drained.extend(messages.close_or_continue(runner.job_id, "session", "a1", True))
            thread.join(5)
            self.assertFalse(thread.is_alive())
            if accepted[0] is not None:
                self.assertEqual(drained, accepted)
            else:
                self.assertEqual(drained, [])


class ExecutionCapTests(RobustnessBase):
    def check_cap(self, global_cap):
        config = load_config()
        if global_cap:
            config.max_jobs = 1
        else:
            config.runtime("codex").max_jobs = 1
        save_config(config)
        first = self.runner(account="a1")
        second = self.runner(runtime="claude" if global_cap else "codex", account="a2")
        # Queueing still permits admission while all execution slots are occupied.
        limits.admit(config, second.spec.runtime, account="a2")
        lease = first._wait_for_account(set())
        self.assertIsNotNone(lease)
        acquired = []
        thread = threading.Thread(target=lambda: acquired.append(second._wait_for_account(set())))
        thread.start()
        try:
            self.wait_until(lambda: jobs.read_status(second.job_id).get("message") == "waiting for a free account slot")
            self.assertEqual(acquired, [])
        finally:
            lease.release()
            thread.join(10)
            if thread.is_alive():
                (second.folder / "cancel").touch()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(acquired), 1)
        self.assertIsNotNone(acquired[0])
        acquired[0].release()

    def test_queued_jobs_obey_the_global_cap_across_runtimes(self):
        self.check_cap(True)

    def test_queued_jobs_obey_the_runtime_cap_across_accounts(self):
        self.check_cap(False)

    def test_runtime_cap_failure_releases_its_partial_global_lease(self):
        config = load_config()
        config.max_jobs = 2
        config.runtime("codex").max_jobs = 1
        save_config(config)
        first = self.runner(account="a1")
        lease = first._wait_for_account(set())
        try:
            self.assertIsNone(limits.acquire_execution_slots(config, "codex"))
            other = self.runner(runtime="claude", account="a1")
            other_lease = other._wait_for_account(set())
            self.assertIsNotNone(other_lease)
            other_lease.release()
        finally:
            lease.release()


class SuffixRewriteAllowanceTests(RobustnessBase):
    def test_rewritten_model_disallowed_on_leased_account_never_reaches_prepare(self):
        # ACCT-6 follow-up: admission never saw this lease (failover/queued path), so the
        # runner re-checks the rewritten model id before prepare()/launch().
        config = load_config()
        account = config.runtime("antigravity").find("a1")
        account.models = ["gemini-4-hydrogen-high"]
        account.max_effort = "low"
        save_config(config)
        runner = self.runner(runtime="antigravity", model="gemini-4-hydrogen-high")
        prepared = []
        launched = []

        def fake_prepare(cfg, acct, spec):
            prepared.append(spec.model)
            return {}

        def fake_launch(cfg, acct, spec, prompt, setup):
            launched.append(spec.model)
            raise AssertionError("launch must not be reached")

        runner.runtime = type("StubRuntime", (), {"prepare": staticmethod(fake_prepare),
                                                  "launch": staticmethod(fake_launch)})()
        lease = runner._wait_for_account(set(), pinned="a1")
        self.assertIsNotNone(lease)
        try:
            with contextlib.ExitStack() as resources:
                result = runner._execute_attempt(resources, lease, "task", None, None, None)
        finally:
            lease.release()
        self.assertEqual(prepared, [])
        self.assertEqual(launched, [])
        # M1: NO_ACCOUNT (not a terminal ERROR) so the run loop excludes this
        # account and fails over to the next one.
        self.assertEqual(result.outcome, NO_ACCOUNT)
        self.assertTrue(result.before_start)
        self.assertIn("gemini-4-hydrogen-low", result.message)
        self.assertIn("a1", result.message)
        self.assertEqual(runner.attempts[0]["outcome"], NO_ACCOUNT)

    def test_suffix_cap_refusal_is_no_account_not_terminal_error(self):
        # M1: a failover lease whose cap (minimal) cannot rewrite the suffixed
        # model must also fail over, not end the job.
        config = load_config()
        account = config.runtime("antigravity").find("a1")
        account.models = ["gemini-4-hydrogen-high"]
        account.max_effort = "minimal"
        save_config(config)
        runner = self.runner(runtime="antigravity", model="gemini-4-hydrogen-high")
        prepared = []

        def fake_prepare(cfg, acct, spec):
            prepared.append(spec.model)
            return {}

        runner.runtime = type("StubRuntime", (), {"prepare": staticmethod(fake_prepare)})()
        lease = runner._wait_for_account(set(), pinned="a1")
        self.assertIsNotNone(lease)
        try:
            with contextlib.ExitStack() as resources:
                result = runner._execute_attempt(resources, lease, "task", None, None, None)
        finally:
            lease.release()
        self.assertEqual(prepared, [])
        self.assertEqual(result.outcome, NO_ACCOUNT)
        self.assertTrue(result.before_start)
        self.assertIn("gemini-4-hydrogen-high", result.message)
        self.assertIn("a1", result.message)
        self.assertEqual(runner.attempts[0]["outcome"], NO_ACCOUNT)

    def test_rewrite_refusal_fails_over_to_a_compatible_account(self):
        # M1 end to end: a1 cannot take the rewritten model, a2 can; the job
        # must run on a2 instead of dying on a1's refusal.
        config = load_config()
        runtime = config.runtime("antigravity")
        a1 = runtime.find("a1")
        a1.models = ["gemini-4-hydrogen-high"]
        a1.max_effort = "low"
        a2 = runtime.find("a2")
        a2.models = ["gemini-4-hydrogen-high", "gemini-4-hydrogen-low"]
        for account in (a1, a2):
            token = Path(account.home) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
            token.parent.mkdir(parents=True, exist_ok=True)
            token.write_text("fake", encoding="utf-8")
        save_config(config)
        runner = self.runner(runtime="antigravity", model="gemini-4-hydrogen-high")
        self.assertEqual(runner.run(), 0)
        self.assertEqual([attempt["account"] for attempt in runner.attempts], ["a1", "a2"])
        self.assertEqual(runner.attempts[0]["outcome"], NO_ACCOUNT)
        self.assertEqual(runner.attempts[1]["effective_model"], "gemini-4-hydrogen-high")


class EffectiveAttemptTests(RobustnessBase):
    """Ship-gate defect 1: the runner records the effective (capped/rewritten)
    effort and model on the attempt, so identity can compare against those."""

    def execute(self, runner):
        prepared = []

        def fake_prepare(cfg, acct, spec):
            prepared.append((spec.model, spec.effort))
            return {}

        def fake_launch(cfg, acct, spec, prompt, setup):
            raise AssertionError("launch must not be reached")

        runner.runtime = type("StubRuntime", (), {"prepare": staticmethod(fake_prepare),
                                                  "launch": staticmethod(fake_launch)})()
        lease = runner._wait_for_account(set(), pinned="a1")
        self.assertIsNotNone(lease)
        try:
            with contextlib.ExitStack() as resources:
                runner._execute_attempt(resources, lease, "task", None, None, None)
        finally:
            lease.release()
        return prepared

    def test_capped_effort_is_recorded_as_effective_on_the_attempt(self):
        import dataclasses

        config = load_config()
        config.runtime("codex").find("a1").max_effort = "high"
        save_config(config)
        runner = self.runner(account="a1", model="gpt-test")
        runner.spec = dataclasses.replace(runner.spec, effort="max")
        self.assertEqual(self.execute(runner), [("gpt-test", "high")])
        self.assertEqual(runner.attempts[0]["effective_effort"], "high")
        self.assertEqual(runner.attempts[0]["effective_model"], "gpt-test")

    def test_rewritten_antigravity_model_is_recorded_as_effective_on_the_attempt(self):
        config = load_config()
        account = config.runtime("antigravity").find("a1")
        account.models = ["gemini-4-hydrogen-high", "gemini-4-hydrogen-low"]
        account.max_effort = "low"
        save_config(config)
        runner = self.runner(runtime="antigravity", model="gemini-4-hydrogen-high")
        self.assertEqual(self.execute(runner), [("gemini-4-hydrogen-low", "low")])
        self.assertEqual(runner.attempts[0]["effective_model"], "gemini-4-hydrogen-low")
        self.assertEqual(runner.attempts[0]["effective_effort"], "low")

    def test_preflight_blocked_attempt_carries_no_effective_values(self):
        # L7: recording effective_* before preflight let a blocked attempt win
        # follow's identity comparison. A blocked attempt never launched, so
        # it must carry neither field.
        runner = self.runner(account="a1", model="gpt-test")

        def fake_preflight(cfg, acct):
            return AttemptResult(AUTH, message="login needed")

        def fake_prepare(cfg, acct, spec):
            raise AssertionError("prepare must not be reached")

        runner.runtime = type("StubRuntime", (), {
            "preflight": staticmethod(fake_preflight),
            "prepare": staticmethod(fake_prepare),
        })()
        lease = runner._wait_for_account(set(), pinned="a1")
        self.assertIsNotNone(lease)
        try:
            with contextlib.ExitStack() as resources:
                result = runner._execute_attempt(resources, lease, "task", None, None, None)
        finally:
            lease.release()
        self.assertEqual(result.outcome, AUTH)
        self.assertTrue(result.before_start)
        self.assertNotIn("effective_model", runner.attempts[0])
        self.assertNotIn("effective_effort", runner.attempts[0])


class StartedBudgetTests(RobustnessBase):
    def setUp(self):
        super().setUp()
        config = load_config()
        config.runtime("codex").pools = [QuotaPool("test", ["gpt-test"], weekly_jobs=1)]
        save_config(config)

    def budget(self):
        return quota.pool_state(load_config().runtime("codex"), limits.count_active(), time.time()).weekly.get(("a1", "test"), 0)

    def test_failed_preflight_does_not_spend_weekly_budget(self):
        runner = self.runner(account="a1", model="gpt-test")
        with patch.object(runner.runtime, "preflight", create=True, return_value=AttemptResult(AUTH, message="login needed")):
            self.assertEqual(runner.run(), 1)
        self.assertTrue(runner.attempts[0]["before_start"])
        self.assertNotIn("started_at", runner.attempts[0])
        self.assertEqual(self.budget(), 0)

    def test_launch_configuration_failure_does_not_spend_weekly_budget(self):
        runner = self.runner(account="a1", model="gpt-test")
        with patch.object(runner.runtime, "launch", side_effect=RuntimeError("bad configuration")):
            self.assertEqual(runner.run(), 1)
        self.assertNotIn("started_at", runner.attempts[0])
        self.assertEqual(self.budget(), 0)

    def test_process_creation_failure_does_not_spend_weekly_budget(self):
        runner = self.runner(account="a1", model="gpt-test")
        with patch("cli_subagents.fsutil.subprocess.Popen", side_effect=OSError("cannot create process")):
            self.assertEqual(runner.run(), 1)
        self.assertNotIn("started_at", runner.attempts[0])
        self.assertEqual(self.budget(), 0)

    def test_launched_process_spends_weekly_budget(self):
        runner = self.runner(account="a1", model="gpt-test")
        self.assertEqual(runner.run(), 0)
        self.assertFalse(runner.attempts[0]["before_start"])
        self.assertIn("started_at", runner.attempts[0])
        self.assertEqual(self.budget(), 1)

    def test_explicit_before_start_marker_excludes_a_legacy_timestamp(self):
        runner = self.runner(account="a1", model="gpt-test")
        runner.attempts.append({"account": "a1", "pool": "test", "started_at": time.time(),
                                "before_start": True, "outcome": AUTH})
        runner.finish(AUTH, "login needed")
        self.assertEqual(self.budget(), 0)


class LiveEventTests(RobustnessBase):
    def test_complete_events_are_readable_while_the_worker_is_running(self):
        gate = self.root / "release"
        os.environ.update(
            CLI_SUBAGENTS_CODEX_COMMAND=json.dumps([sys.executable, str(HERE / "fake_robust_worker.py")]),
            FAKE_ROBUST_MODE="stream", FAKE_ROBUST_RELEASE=str(gate),
        )
        runner = self.runner(account="a1")
        runner.spec.timeout_seconds = 20  # broken streaming must not leave the gated fake waiting forever
        path = runner.folder / "events.jsonl"
        handle_line = runner._handle_line

        def observe(raw, parser, account):
            # Read through a separate handle while the worker is waiting for us.
            if not gate.exists():
                with path.open(encoding="utf-8") as events:
                    self.assertEqual(json.loads(events.readline())["type"], "thread.started")
                self.assertEqual(jobs.read_status(runner.job_id)["state"], "running")
                gate.touch()
            handle_line(raw, parser, account)

        with patch.object(runner, "_handle_line", side_effect=observe):
            runner.run()
        self.assertTrue(gate.exists(), "the worker did not stream an event")
        final = jobs.read_status(runner.job_id)
        self.assertEqual(final["outcome"], SUCCESS, final)

    def test_output_read_just_after_the_worker_exited_still_reaches_the_parser(self):
        # The reader thread can still be putting the CLI's last line when the main loop
        # sees the process gone: that line holds the final answer and must not be dropped.
        exit_seen = threading.Event()

        class LateStdout:
            def __iter__(self):
                if exit_seen.wait(10):
                    yield b'{"type":"item.completed","item":{"type":"agent_message","text":"final answer"}}\n'

        class ExitedProcess:
            pid = 0
            stdin = io.BytesIO()
            stdout = LateStdout()

            def poll(self):
                exit_seen.set()
                return 0

        from cli_subagents.runtimes.codex import CodexParser

        runner = self.runner()
        parser = CodexParser()
        events = io.BytesIO()
        account = load_config().runtime("codex").find("a1")
        self.assertIsNone(runner._pump(ExitedProcess(), "task", parser, account, events, time_limit=30))
        self.assertEqual(parser.last_text, "final answer")


class ParentApprovalTests(RobustnessBase):
    def test_only_parent_server_tools_are_autoapproved_for_read_edit_and_resume(self):
        config = load_config().runtime("codex")
        account = config.find("a1")
        account.home.mkdir(parents=True)
        for access in ("read", "edit"):
            for resume in (None, "existing-thread"):
                with self.subTest(access=access, resume=resume):
                    spec = JobSpec(job_id="test", runtime="codex", prompt="task", cwd=str(self.project),
                                   access=access, resume_session=resume)
                    launch = CodexRuntime().launch(config, account, spec, "task", {})
                    overrides = [launch.argv[i + 1] for i, arg in enumerate(launch.argv[:-1]) if arg == "-c"]
                    approval = [value for value in overrides if "approval_mode=" in value]
                    self.assertEqual(len(approval), 4)
                    parsed = tomllib.loads("\n".join(approval))["mcp_servers"]
                    self.assertEqual(list(parsed), ["csa_parent"])
                    parent = parsed["csa_parent"]
                    self.assertEqual(parent["default_tools_approval_mode"], "approve")
                    self.assertEqual(parent["tools"], {name: {"approval_mode": "approve"} for name in
                                                     ("message_parent", "ask_parent", "check_parent_messages")})
                    self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", launch.argv)


class CoreHardeningTests(RobustnessBase):
    def test_detached_runner_uses_isolated_mode_and_cannot_import_project_package(self):
        planted = self.project / "cli_subagents"
        planted.mkdir()
        marker = self.root / "planted-imported"
        (planted / "__init__.py").write_text(
            f"from pathlib import Path; Path({str(marker)!r}).write_text('pwned', encoding='utf-8')\n",
            encoding="utf-8",
        )
        (planted / "__main__.py").write_text(
            f"from pathlib import Path; Path({str(marker)!r}).write_text('pwned', encoding='utf-8')\n",
            encoding="utf-8",
        )
        old_cwd = os.getcwd()
        os.chdir(self.project)
        try:
            status = jobs.create_job(runtime="codex", prompt="hello", cwd=str(self.project), access="read")
            done = jobs.wait_for(status["job_id"], 30)
        finally:
            os.chdir(old_cwd)
        self.assertEqual(done["state"], "done", done)
        self.assertFalse(marker.exists(), "detached runner imported project-local cli_subagents package")

    def test_nested_helper_must_stay_within_parent_authorized_roots(self):
        config = load_config()
        config.max_depth = 2
        save_config(config)
        sibling = self.root / "sibling-project"
        sibling.mkdir()
        sub = self.project / "sub"
        sub.mkdir()
        parent = jobs.create_job(runtime="codex", prompt="parent", cwd=str(self.project), access="edit", start=False)
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent["job_id"]}):
            with self.assertRaisesRegex(ValueError, "parent"):
                jobs.create_job(runtime="codex", prompt="escape cwd", cwd=str(sibling), access="edit", start=False)
            with self.assertRaisesRegex(ValueError, "parent"):
                jobs.create_job(runtime="codex", prompt="escape add_dirs", cwd=str(self.project),
                                add_dirs=[str(sibling)], access="edit", start=False)
            child = jobs.create_job(runtime="codex", prompt="sub task", cwd=str(sub), access="edit", start=False)
            self.assertEqual(Path(child["cwd"]), sub.resolve())
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1"}, clear=False):
            os.environ.pop("CLI_SUBAGENTS_JOB_ID", None)
            with self.assertRaisesRegex(ValueError, "parent"):
                jobs.create_job(runtime="codex", prompt="missing parent", cwd=str(self.project), access="read", start=False)

    def test_resuming_older_claude_job_routes_to_latest_continuation_and_preserves_transcript(self):
        from cli_subagents import accounts as accounts_mod
        from cli_subagents.runtimes.claude import _project_dir_name

        config = load_config()
        a1 = config.runtime("claude").find("a1")
        a2 = config.runtime("claude").find("a2")
        sess = "11111111-2222-3333-4444-555555555555"
        proj_key = _project_dir_name(str(self.project))
        t1 = a1.home / "projects" / proj_key / f"{sess}.jsonl"
        t2 = a2.home / "projects" / proj_key / f"{sess}.jsonl"
        t1.parent.mkdir(parents=True, exist_ok=True)
        t1.write_text('{"turn":1}\n', encoding="utf-8")

        # Job 1 finished on a1.
        job1 = jobs.create_job(runtime="claude", prompt="turn 1", cwd=str(self.project), start=False)["job_id"]
        jobs.update_status(job1, state="done", outcome=SUCCESS, account="a1", session_id=sess,
                           attempts=[{"account": "a1", "session_id": sess, "before_start": False, "outcome": SUCCESS}])

        # a1 cools down; first follow-up continues on a2 and appends turn 2 to a2's transcript.
        accounts_mod.set_cooldown("claude", "a1", time.time() + 3600, "limit")
        job2 = jobs.create_job(runtime="claude", prompt="turn 2", cwd=str(self.project), resume_job=job1, start=False)["job_id"]
        r2 = Runner(job2)

        def fake_launch_2(cfg, acct, spec, prompt, setup):
            self.assertEqual(acct.name, "a2")
            # Append turn 2 to a2's copied transcript.
            with t2.open("a", encoding="utf-8") as fh:
                fh.write('{"turn":2}\n')
            raise RuntimeError("stop-after-turn2")

        with patch.object(r2.runtime, "launch", side_effect=fake_launch_2):
            r2.run()
        jobs.update_status(job2, state="done", outcome=SUCCESS, account="a2", session_id=sess,
                           attempts=[{"account": "a2", "session_id": sess, "before_start": False, "outcome": SUCCESS}])
        self.assertIn('{"turn":2}', t2.read_text(encoding="utf-8"))

        # Second follow-up addressed to the ORIGINAL job1 must route through job2 (owner=a2),
        # never copying a1's older transcript over a2's updated transcript.
        job3 = jobs.create_job(runtime="claude", prompt="turn 3", cwd=str(self.project), resume_job=job1, start=False)["job_id"]
        spec3 = jobs.read_spec(job3)
        self.assertEqual(spec3.resume_account, "a2")
        r3 = Runner(job3)
        with patch.object(r3.runtime, "launch", side_effect=RuntimeError("stop-turn3")):
            r3.run()
        self.assertIn('{"turn":2}', t2.read_text(encoding="utf-8"))

    def test_copy_exclusive_and_transcript_transfer_preserve_private_permissions(self):
        from types import SimpleNamespace
        from cli_subagents import fsutil
        from cli_subagents.runtimes.claude import ClaudeRuntime, _project_dir_name

        src = self.root / "secret.toml"
        src.write_text("token = 'x'\n", encoding="utf-8")
        dst = self.root / "secret.bak"
        modes: list[int] = []
        real_open = os.open

        def spy_open(path, flags, mode=0o777, *args, **kwargs):
            modes.append(mode)
            return real_open(path, flags, mode, *args, **kwargs)

        with patch.object(fsutil.os, "open", side_effect=spy_open), \
                patch.object(Path, "stat", return_value=SimpleNamespace(st_mode=0o100600)):
            fsutil.copy_exclusive(src, dst)
        self.assertEqual(modes[-1], 0o600)

        # Claude transcript transfer must create the destination with 0o600.
        config = load_config()
        a1 = config.runtime("claude").find("a1")
        a2 = config.runtime("claude").find("a2")
        sess = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        t1 = a1.home / "projects" / _project_dir_name(str(self.project)) / f"{sess}.jsonl"
        t1.parent.mkdir(parents=True, exist_ok=True)
        t1.write_text('{"turn":1}\n', encoding="utf-8")
        modes.clear()
        with patch.object(fsutil.os, "open", side_effect=spy_open):
            self.assertTrue(ClaudeRuntime().transfer_session(a1, a2, sess, str(self.project)))
        self.assertEqual(modes[-1], 0o600)


if __name__ == "__main__":
    unittest.main()
