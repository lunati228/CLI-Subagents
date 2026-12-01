"""Resuming a job whose worker process still runs is refused: watch or message it instead."""

import os
import subprocess
import sys
import time

from helpers import TempHome
from cli_subagents import jobs
from cli_subagents.fsutil import process_start_time


class ResumeWhileAliveTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()

    def make_job(self, **status):
        job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), start=False)["job_id"]
        jobs.update_status(job, **{"state": "running", "account": "a1", "started_at": time.time() - 75,
                                   "runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid()),
                                   **status})
        return job

    def test_resume_refuses_while_the_worker_process_lives(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            job = self.make_job(session_id="s-1", child_pid=sleeper.pid, child_started=process_start_time(sleeper.pid))
            jobs.update_status(job, state="done", outcome="lost", finished_at=time.time())
            with self.assertRaises(ValueError) as caught:
                jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project), resume_job=job, start=False)
            self.assertIn("still running", str(caught.exception))
            self.assertIn(f"csa watch {job}", str(caught.exception))
        finally:
            sleeper.kill()
            sleeper.wait()
        # Once the worker is gone, the same resume goes ahead.
        resumed = jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project), resume_job=job, start=False)
        self.assertEqual(jobs.read_spec(resumed["job_id"]).resume_session, "s-1")

    def test_resume_of_a_running_job_says_watch_or_message(self):
        job = self.make_job(session_id="s-1")
        with self.assertRaises(ValueError) as caught:
            jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project), resume_job=job, start=False)
        self.assertIn("still running", str(caught.exception))
        self.assertIn(f"csa message {job}", str(caught.exception))
