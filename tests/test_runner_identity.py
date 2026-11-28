"""A runner PID that another process took over (after a crash or a reboot) is not the runner."""

import json
import os
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import jobs, limits
from cli_subagents.fsutil import process_start_time, write_text
from cli_subagents.runner import Runner
from cli_subagents.runtimes.base import CANCELLED, LOST


class ReusedRunnerPidTests(TempHome):
    def stale_job(self, started):
        """A job whose recorded runner PID now belongs to this test process."""

        self.write_config()
        job_id = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), start=False)["job_id"]
        folder = jobs.job_dir(job_id)
        write_text(folder / "runner.pid", str(os.getpid()))
        path = folder / "status.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw.update(state="running", runner_pid=os.getpid(), runner_started=started, updated_at=time.time() - 120)
        path.write_text(json.dumps(raw), encoding="utf-8")
        return job_id

    def test_reused_pid_reads_as_lost(self):
        own = process_start_time(os.getpid())
        if own is None:
            self.skipTest("no process start times on this system")
        job_id = self.stale_job(own + 1)
        self.assertEqual(jobs.read_status(job_id)["outcome"], LOST)

    def test_reused_pid_does_not_count_as_running(self):
        own = process_start_time(os.getpid())
        if own is None:
            self.skipTest("no process start times on this system")
        self.stale_job(own + 1)
        self.assertEqual(limits.count_active().total, 0)

    def test_cancel_never_kills_the_process_that_reused_the_pid(self):
        own = process_start_time(os.getpid())
        if own is None:
            self.skipTest("no process start times on this system")
        job_id = self.stale_job(own + 1)
        with patch.object(jobs, "kill_tree") as kill:
            status = jobs.cancel(job_id)
        self.assertNotIn(os.getpid(), [call.args[0] for call in kill.call_args_list])
        self.assertEqual(status["outcome"], CANCELLED)

    def test_live_runner_with_its_own_start_time_stays_running(self):
        job_id = self.stale_job(process_start_time(os.getpid()))
        self.assertEqual(jobs.read_status(job_id)["state"], "running")
        self.assertEqual(limits.count_active().total, 1)

    def test_runner_records_its_start_time(self):
        self.write_config()
        job_id = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), start=False)["job_id"]
        Runner(job_id).status(state="starting")
        status = jobs.read_status(job_id)
        self.assertEqual(status["runner_pid"], os.getpid())
        self.assertEqual(status["runner_started"], process_start_time(os.getpid()))

    def test_orphan_cleanup_requires_positive_identity_match_and_persists_recovery(self):
        from unittest.mock import Mock
        from cli_subagents import fsutil

        own = process_start_time(os.getpid())
        # Legacy record with no child_started: must never kill the live PID on status read.
        job_id = self.stale_job((own + 1) if own is not None else 1)
        path = jobs.job_dir(job_id) / "status.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw.update(child_pid=os.getpid(), child_started=None)
        path.write_text(json.dumps(raw), encoding="utf-8")
        with patch.object(jobs, "kill_tree") as kill:
            status = jobs.read_status(job_id)
        kill.assert_not_called()
        self.assertEqual(status["outcome"], LOST)
        persisted = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(persisted["state"], "done")
        self.assertEqual(persisted["outcome"], LOST)
        self.assertIsNone(persisted.get("child_pid"))
        # Unknown current start time (e.g. unreadable /proc or ps): require_match refuses to kill.
        with patch.object(fsutil, "pid_alive", return_value=True), \
                patch.object(fsutil, "process_start_time", return_value=None):
            self.assertFalse(fsutil.same_process(4321, 9999, require_match=True))
        # macOS ps fallback produces a deterministic integer start time.
        done = Mock(returncode=0, stdout="Sat Nov 28 21:00:00 2026\n")
        with patch.object(fsutil.os, "name", "posix"), \
                patch.object(fsutil, "Path", side_effect=OSError("no /proc")), \
                patch.object(fsutil.subprocess, "run", return_value=done) as run:
            stamp = fsutil.process_start_time(4321)
        self.assertIsInstance(stamp, int)
        self.assertEqual(run.call_args.args[0], ["ps", "-o", "lstart=", "-p", "4321"])


if __name__ == "__main__":
    unittest.main()
