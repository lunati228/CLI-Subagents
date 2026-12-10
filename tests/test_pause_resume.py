"""Pause, resume and cancel-after-pause for running jobs.

Pause stops the worker but keeps its conversation: the job reads
state/outcome ``paused`` (with ``paused_at`` set), stops counting against the
limits, and resumes as a new job continuing the old conversation. Cancel is
the hard stop; resume also works on a cancelled job (like ``csa message``).
Fake CLIs only; no real model job runs.
"""

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import accounts, hooks, jobs, limits, peek, tools
from cli_subagents.config import load_config, save_config
from cli_subagents.fsutil import process_start_time, write_text
from cli_subagents.watch import watch

HERE = Path(__file__).resolve().parent


class PauseResumeTests(TempHome):
    def setUp(self):
        super().setUp()
        os.environ.update(
            CLAUDE_CONFIG_DIR=str(self.primary), CODEX_HOME=str(self.root / "codex"),
            CLI_SUBAGENTS_CODEX_COMMAND=json.dumps([sys.executable, str(HERE / "fake_codex.py")]),
        )
        config = load_config()
        for name, runtime in config.runtimes.items():
            runtime.primary = self.primary if name == "claude" else self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.accounts = []
            runtime.include_primary = True
        save_config(config)
        self.unavailable = patch.object(limits, "_available_runtime", return_value=False)
        self.unavailable.start()
        self.open_records = []

    def tearDown(self):
        os.environ.pop("FAKE_CODEX_SCENARIO", None)
        for job_id in self.open_records:
            try:
                jobs.update_status(job_id, state="done", outcome="success")
            except OSError:
                pass
        self.unavailable.stop()
        super().tearDown()

    # Helpers -----------------------------------------------------------------

    def make_record(self, state="done", outcome="error", session="thread-1"):
        """A job record that never ran a runner (start=False), shaped as given."""

        status = jobs.create_job(runtime="codex", prompt="map the area", cwd=str(self.project), start=False)
        now = time.time()
        fields = {"state": state, "outcome": outcome, "session_id": session, "account": "primary",
                  "finished_at": now}
        if state == "paused":
            fields["paused_at"] = now
        jobs.update_status(status["job_id"], **fields)
        return status["job_id"]

    def paused_record(self):
        return self.make_record(state="paused", outcome="paused")

    def running_fake(self):
        """A real fake Codex job kept running after its turn, with its session known."""

        os.environ["FAKE_CODEX_SCENARIO"] = "success_pause"  # the worker keeps running after its turn
        job_id = jobs.create_job(runtime="codex", prompt="map the area", cwd=str(self.project))["job_id"]
        self.open_records.append(job_id)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            current = jobs.read_status(job_id)
            if current.get("state") == "running" and current.get("session_id"):
                break
            time.sleep(0.2)
        os.environ.pop("FAKE_CODEX_SCENARIO", None)
        self.assertEqual(jobs.read_status(job_id).get("session_id"), "thread-codex")
        return job_id

    # Pause and resume a real running job --------------------------------------

    def test_pause_running_job_then_resume_it(self):
        job = self.running_fake()
        before = limits.count_active().total
        self.assertGreaterEqual(before, 1)
        with self.assertRaisesRegex(ValueError, "still running"):
            tools.resume_job(job, "carry on")

        paused = jobs.pause(job)
        self.assertEqual((paused["state"], paused["outcome"]), ("paused", "paused"))
        self.assertTrue(paused.get("paused_at"))
        self.assertTrue(paused.get("finished_at"))
        self.assertEqual(limits.count_active().total, before - 1)  # paused jobs do not count
        self.assertEqual(peek.pane_state(job, paused, "paused"), ("paused", "paused"))

        feed_all = peek.job_feed(20, include_finished=True)
        row = next(item for item in feed_all["jobs"] if item["job_id"] == job)
        self.assertEqual((row["state"], row["outcome"]), ("paused", "paused"))
        self.assertNotIn(job, [item["job_id"] for item in peek.job_feed(20)["jobs"]])

        snapshot = peek.snapshot(job)
        self.assertEqual((snapshot["state"], snapshot["outcome"]), ("paused", "paused"))
        self.assertIn("csa resume", snapshot["verdict"])
        self.assertIn("csa resume", tools.resume_hint(paused) or "")

        reply = tools.resume_job(job, "continue please")
        new_job = reply["new_job"]["job_id"]
        self.open_records.append(new_job)
        spec = jobs.read_spec(new_job)
        self.assertEqual(spec.resume_session, "thread-codex")  # same conversation
        self.assertEqual(jobs.read_status(new_job)["continues"], job)
        self.assertEqual(jobs.latest_continuation(job), new_job)
        final = jobs.wait_for(new_job, 60)
        self.assertEqual(final["outcome"], "success", final)

    def test_cancel_a_paused_job(self):
        job = self.paused_record()
        write_text(jobs.job_dir(job) / "pause", str(time.time()))  # the runner's pause marker, kept
        cancelled = jobs.cancel(job)
        self.assertEqual((cancelled["state"], cancelled["outcome"]), ("done", "cancelled"))
        self.assertIsNone(cancelled.get("paused_at"))  # no stale pause anchor for elapsed times
        self.assertFalse((jobs.job_dir(job) / "pause").exists())

    # Refusals and no-ops -------------------------------------------------------

    def test_pause_queued_job_without_a_session_refuses(self):
        job = jobs.create_job(runtime="codex", prompt="map the area", cwd=str(self.project), start=False)["job_id"]
        with self.assertRaisesRegex(ValueError, "no session"):
            jobs.pause(job)
        self.assertEqual(jobs.read_status(job)["state"], "queued")
        self.assertFalse((jobs.job_dir(job) / "pause").exists())

    def test_pause_a_finished_job_is_a_noop(self):
        job = self.make_record(state="done", outcome="success")
        status = jobs.pause(job)
        self.assertEqual((status["state"], status["outcome"]), ("done", "success"))
        self.assertFalse((jobs.job_dir(job) / "pause").exists())

    def test_pause_a_lost_job_without_a_session_stays_lost(self):
        job = jobs.create_job(runtime="codex", prompt="map the area", cwd=str(self.project), start=False)["job_id"]
        jobs.update_status(job, state="done", outcome="lost", session_id=None, finished_at=time.time())
        status = jobs.pause(job)
        self.assertEqual((status["state"], status["outcome"]), ("done", "lost"))
        self.assertIsNone(status.get("paused_at"))
        self.assertIsNone(tools.resume_hint(status))  # nothing to resume: no session was ever reported
        verdict = peek.snapshot(job)["verdict"]
        self.assertNotIn("Paused:", verdict)
        self.assertNotIn("csa resume", verdict)

    def test_pause_an_already_paused_job_is_a_noop(self):
        job = self.paused_record()
        status = jobs.pause(job)
        self.assertEqual((status["state"], status["outcome"]), ("paused", "paused"))

    def test_resume_refuses_while_the_worker_process_lives(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            job = self.paused_record()
            jobs.update_status(job, child_pid=sleeper.pid, child_started=process_start_time(sleeper.pid))
            with self.assertRaisesRegex(ValueError, "still running"):
                tools.resume_job(job)
        finally:
            sleeper.kill()
            sleeper.wait()

    # Resume --------------------------------------------------------------------

    def test_resume_defaults_the_follow_up_text(self):
        old = self.paused_record()
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            reply = tools.resume_job(old)
        new_job = reply["new_job"]["job_id"]
        self.open_records.append(new_job)
        spec = jobs.read_spec(new_job)
        self.assertEqual(spec.prompt, "Continue the task from where you stopped.")
        self.assertEqual(spec.resume_session, "thread-1")
        self.assertEqual(jobs.read_status(new_job)["continues"], old)

    def test_resume_claims_the_old_jobs_delivery(self):
        old = self.paused_record()
        jobs.mark_pending(old)
        self.assertIn(old, [item["job_id"] for item in hooks.pending_jobs(str(self.project))])
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            reply = tools.resume_job(old, "carry on")
        self.open_records.append(reply["new_job"]["job_id"])
        self.assertFalse(jobs.is_pending(old))  # the caller resumed it: its paused result is collected
        self.assertNotIn(old, [item["job_id"] for item in hooks.pending_jobs(str(self.project))])

    def test_resume_inherits_the_host_session_when_the_env_var_is_absent(self):
        # The Agents pane spawns `csa resume` without CLAUDE_CODE_SESSION_ID in its
        # environment; the continuation must keep the old job's session or the pane
        # files it under another session (chain_context) and shows no controls.
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "session-x"}):
            old = self.paused_record()
        self.assertEqual(jobs.read_spec(old).host_session_id, "session-x")

        saved = os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        try:
            with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
                reply = tools.resume_job(old, "carry on")
        finally:
            if saved is not None:
                os.environ["CLAUDE_CODE_SESSION_ID"] = saved
        new_job = reply["new_job"]["job_id"]
        self.open_records.append(new_job)
        self.assertEqual(jobs.read_spec(new_job).host_session_id, "session-x")

        # The environment still wins when it is present.
        now = time.time()
        jobs.update_status(new_job, state="paused", outcome="paused", session_id="thread-1",
                           account="primary", paused_at=now, finished_at=now)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "session-y"}):
            with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
                reply = tools.resume_job(new_job, "carry on")
        newest = reply["new_job"]["job_id"]
        self.open_records.append(newest)
        self.assertEqual(jobs.read_spec(newest).host_session_id, "session-y")

    def test_a_fresh_job_without_the_env_var_has_no_host_session(self):
        saved = os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        try:
            job = jobs.create_job(runtime="codex", prompt="map the area", cwd=str(self.project), start=False)["job_id"]
        finally:
            if saved is not None:
                os.environ["CLAUDE_CODE_SESSION_ID"] = saved
        self.assertIsNone(jobs.read_spec(job).host_session_id)

    def test_resume_a_cancelled_job(self):
        old = self.make_record(state="done", outcome="cancelled")
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            reply = tools.resume_job(old, "carry on")
        new_job = reply["new_job"]["job_id"]
        self.open_records.append(new_job)
        self.assertEqual(jobs.read_spec(new_job).resume_session, "thread-1")
        self.assertEqual(jobs.read_status(new_job)["continues"], old)
        self.assertEqual(jobs.latest_continuation(old), new_job)

    def test_resume_queues_when_the_account_slot_is_taken_then_pauses_while_queued(self):
        old = self.paused_record()
        lease, _reset, _busy = accounts.acquire(load_config().runtime("codex"))
        self.assertIsNotNone(lease)
        try:
            reply = tools.resume_job(old, "carry on")  # real runner, but every account slot is taken
            new_job = reply["new_job"]["job_id"]
            self.open_records.append(new_job)
            deadline = time.monotonic() + 30
            status = jobs.read_status(new_job)
            while status.get("state") != "queued" and time.monotonic() < deadline:
                time.sleep(0.5)
                status = jobs.read_status(new_job)
            self.assertEqual(status["state"], "queued", status)  # queued, not refused
            self.assertEqual(status["continues"], old)
            self.assertEqual(jobs.read_spec(new_job).resume_session, "thread-1")

            paused = jobs.pause(new_job)  # its conversation is inherited, so it can pause while queued
            self.assertEqual((paused["state"], paused["outcome"]), ("paused", "paused"))
            self.assertTrue(paused.get("paused_at"))
            self.assertEqual(limits.count_active().total, 0)  # neither paused job counts
        finally:
            lease.release()

    # Feeds and watch -------------------------------------------------------------

    def test_watch_reports_a_paused_job_with_how_to_resume(self):
        job = self.paused_record()
        out = io.StringIO()
        code = watch(job, every=0, out=out)
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("[csa] PAUSED", text)
        self.assertIn(f"csa resume {job}", text)
        self.assertIn(f"csa watch {job}", text)  # a resumed job is re-attached by its old id

    def test_mcp_tools_include_pause_and_resume(self):
        names = {definition["name"] for definition in tools.DEFINITIONS}
        self.assertIn("subagent_pause", names)
        self.assertIn("subagent_resume", names)
        self.assertEqual(tools._COMMAND_TOOLS["pause"], "subagent_pause")
        self.assertEqual(tools._COMMAND_TOOLS["resume"], "subagent_resume")
