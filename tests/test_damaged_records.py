"""A torn status.json (2026-12-01: 1,311 bytes of padding after a PC restart) never blocks other jobs.

Covers the fsync before the rename, admission and listing with a torn record, the repair into a
lost job, a live runner's record that must keep counting, and resuming the rebuilt job.
"""

import json
import os
import subprocess
import sys
import time
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import fsutil, jobs, limits, spend
from cli_subagents.config import load_config
from cli_subagents.fsutil import read_json, write_json, write_text

DEAD_PID = 999_999_99
PADDING = b" " * 1311


class DamagedRecordTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config(accounts=())  # the primary account only

    def torn_job(self, runner_pid=DEAD_PID, events=True):
        job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), start=False)["job_id"]
        folder = jobs.job_dir(job)
        jobs.update_status(job, state="running", account="primary", runner_pid=runner_pid, started_at=time.time())
        write_text(folder / "runner.pid", str(runner_pid))
        if events:
            (folder / "events.jsonl").write_text(json.dumps(
                {"type": "system", "subtype": "init", "session_id": "session-7", "model": "claude-haiku-5-5"}) + "\n",
                encoding="utf-8")
        (folder / "status.json").write_bytes(PADDING)
        return job

    def test_write_private_syncs_before_the_rename(self):
        calls = []
        real_fsync, real_replace = os.fsync, os.replace
        with patch.object(fsutil.os, "fsync", side_effect=lambda fd: (calls.append("fsync"), real_fsync(fd))), \
                patch.object(fsutil.os, "replace", side_effect=lambda a, b: (calls.append("replace"), real_replace(a, b))):
            fsutil.write_json(self.root / "status.json", {"state": "running"})
        self.assertEqual(calls, ["fsync", "replace"])
        self.assertEqual(read_json(self.root / "status.json"), {"state": "running"})

    def test_a_torn_record_with_a_dead_runner_is_marked_lost_and_never_blocks(self):
        job = self.torn_job()
        counts = limits.count_active()
        self.assertEqual(counts.total, 0)  # it no longer holds the account's one slot
        self.assertEqual(counts.damaged, [job])
        status = jobs.read_status(job)
        self.assertEqual((status["state"], status["outcome"]), ("done", "lost"))
        self.assertTrue(status["damaged"])
        self.assertEqual(status["session_id"], "session-7")
        folder = jobs.job_dir(job)
        self.assertEqual((folder / jobs.DAMAGED_COPY).read_bytes(), PADDING)  # kept for a look later
        self.assertEqual(read_json(folder / "status.json")["outcome"], "lost")  # repaired on disk
        listed = jobs.list_jobs(5)
        self.assertTrue(listed[0]["damaged"])
        self.assertTrue(listed[0]["resumable"])

    def test_admission_warns_once_and_goes_ahead(self):
        self.torn_job()
        admission = limits.admit(load_config(), "claude")
        self.assertTrue(any("unreadable status.json" in note for note in admission.warnings), admission.warnings)
        again = limits.admit(load_config(), "claude")
        self.assertFalse(any("unreadable" in note for note in again.warnings))

    def test_a_torn_record_does_not_block_a_spend_capped_account(self):
        job = self.torn_job()
        account = load_config().runtime("claude").find("primary")
        account.spend_cap_usd, account.spend_period = 20.0, "week"
        summary = spend.snapshot("claude", account)
        self.assertEqual(summary["remaining_usd"], 20.0)
        self.assertEqual(read_json(jobs.job_dir(job) / "status.json")["outcome"], "lost")
        self.assertEqual(jobs.clean_old_jobs(30), 0)  # retention's spend flush doesn't fail either

    def test_a_reservation_of_the_torn_job_still_counts(self):
        account = load_config().runtime("claude").find("primary")
        account.spend_cap_usd, account.spend_period = 20.0, "week"
        job = self.torn_job()
        ledger = self.home / "state" / "claude-spend.json"
        write_json(ledger, {"version": 1, "attempts": {f"{job}:0": {
            "account": "primary", "state": "reserved", "started_at": time.time() - 60, "budget_usd": 5.0,
            "cost_usd": None, "before_start": False, "runner_pid": DEAD_PID, "runner_started": None}}})
        summary = spend.snapshot("claude", account)
        self.assertEqual(summary["spent_usd"] + summary["reserved_usd"], 5.0)  # the whole grant stays debited

    def test_a_torn_record_with_a_live_runner_keeps_counting_and_is_left_alone(self):
        runner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            time.sleep(0.1)
            job = self.torn_job(runner_pid=runner.pid)  # runner.pid written after the process started
            counts = limits.count_active()
            self.assertEqual(counts.total, 1)
            status = jobs.read_status(job)
            self.assertEqual(status["state"], "running")
            self.assertEqual((jobs.job_dir(job) / "status.json").read_bytes(), PADDING)  # the runner owns it
            jobs.update_status(job, state="running", progress={"tool_uses": 1})  # the runner's next write
            repaired = read_json(jobs.job_dir(job) / "status.json")
            self.assertEqual(repaired["runtime"], "claude")
            self.assertNotIn("damaged", repaired)
        finally:
            runner.kill()
            runner.wait()

    def test_a_reused_pid_is_not_the_runner(self):
        job = self.torn_job(runner_pid=os.getpid())  # a live process...
        started = fsutil.process_started_at(os.getpid())
        self.assertIsNotNone(started)
        os.utime(jobs.job_dir(job) / "runner.pid", (started - 60, started - 60))  # ...that started after the file
        self.assertEqual(jobs.read_status(job)["outcome"], "lost")

    def test_resuming_the_rebuilt_job_continues_its_conversation(self):
        job = self.torn_job()
        point = jobs.resume_point(job)
        self.assertEqual(point[0], "session-7")
        follow_up = jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project), resume_job=job,
                                    start=False)
        spec = jobs.read_spec(follow_up["job_id"])
        self.assertEqual(spec.resume_session, "session-7")

    def test_bytes_that_are_not_even_utf8_count_as_torn(self):
        job = self.torn_job()
        (jobs.job_dir(job) / "status.json").write_bytes(bytes([0xFF, 0xFE, 0x00]) + b"garbage")
        self.assertEqual(jobs.read_status(job)["outcome"], "lost")

    def test_a_torn_record_without_a_conversation_says_start_again(self):
        job = self.torn_job(events=False)
        self.assertIsNone(jobs.resume_point(job))
        with self.assertRaises(ValueError):
            jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project), resume_job=job, start=False)
