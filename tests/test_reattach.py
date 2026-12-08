import os
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import hooks, jobs
from cli_subagents.fsutil import process_start_time, write_json, write_text


class ReattachTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()

    def make(self, session, state="running", cwd=None, **status):
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session} if session else {}):
            if not session:
                os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
            job = jobs.create_job(runtime="claude", prompt="task", cwd=str(cwd or self.project), start=False)["job_id"]
        fields = {"state": state, "runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid())}
        if state == "done":
            fields.update(outcome="success", finished_at=time.time())
        jobs.update_status(job, **{**fields, **status})
        return job

    def context(self, **payload):
        out = hooks.pending_context({"cwd": str(self.project), **payload})
        return out["hookSpecificOutput"]["additionalContext"] if out else None

    def test_a_running_job_of_this_session_is_listed_with_its_watch_command(self):
        job = self.make("s1")
        text = self.context(session_id="s1", source="resume")
        self.assertIn(f"csa watch {job}", text)
        self.assertIn("without asking the user", text)
        self.assertIn("csa peek", text)

    def test_another_sessions_running_job_is_not_listed(self):
        self.make("s2")
        self.assertIsNone(self.context(session_id="s1", source="resume"))

    def test_a_job_without_a_recorded_session_matches_on_its_folder(self):
        job = self.make(None)
        self.assertIn(f"csa watch {job}", self.context(session_id="s1", source="resume"))
        other = self.root / "elsewhere"
        other.mkdir()
        self.assertIsNone(hooks.pending_context({"cwd": str(other), "session_id": "s1", "source": "resume"}))

    def test_a_job_whose_runner_is_gone_is_not_listed_as_running(self):
        job = self.make("s1", runner_pid=2 ** 22 + 12345, runner_started=None)
        status = jobs.load_status(jobs.job_dir(job))
        write_json(jobs.job_dir(job) / "status.json", {**status, "updated_at": time.time() - 3600})
        self.assertNotIn("csa watch", self.context(session_id="s1", source="resume") or "")

    def test_helpers_of_a_worker_are_left_to_the_worker(self):
        parent = self.make("s1", state="done")
        helper = self.make("s1")
        spec = jobs.job_dir(helper) / "spec.json"
        write_text(spec, spec.read_text(encoding="utf-8").replace('"parent_job": null', f'"parent_job": "{parent}"'))
        self.assertIsNone(self.context(session_id="s1", source="resume"))

    def test_finished_jobs_still_appear_and_come_before_the_running_ones(self):
        done = self.make("s1", state="done")
        jobs.mark_pending(done)
        running = self.make("s1")
        text = self.context(session_id="s1", source="resume")
        self.assertIn(f"{done}: success", text)
        self.assertIn(f"csa watch {running}", text)
        self.assertLess(text.index(done), text.index(running))
        self.assertNotIn(f"csa watch {done}", text)

    def test_a_fresh_start_lists_only_this_sessions_running_jobs(self):
        done = self.make("s1", state="done")
        jobs.mark_pending(done)
        running = self.make("s1")
        text = self.context(session_id="s1", source="startup")
        self.assertIn(f"csa watch {running}", text)
        self.assertNotIn("finished without", text)

    def test_nothing_to_say_prints_nothing(self):
        self.assertIsNone(self.context(session_id="s1", source="resume"))


if __name__ == "__main__":
    unittest.main()
