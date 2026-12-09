"""Issue-2 core/cli regressions for jobs.py: CORE-9, CORE-11, CORE-12, CORE-13, CORE-28."""

import json
import os
import subprocess
import sys
import time
import unittest

from helpers import TempHome
from cli_subagents import jobs
from cli_subagents.fsutil import write_text


def bare_job(test, runtime="codex", **status_fields):
    status = jobs.create_job(runtime=runtime, prompt="task", cwd=str(test.project), start=False)
    fields = {"state": "done", "outcome": "error", "finished_at": time.time()}
    fields.update(status_fields)
    jobs.update_status(status["job_id"], **fields)
    return status["job_id"]


class DriveRootTests(TempHome):
    @unittest.skipUnless(os.name == "nt", "Windows drive anchors")
    def test_junction_to_another_drives_root_is_rejected(self):
        own_drive = self.project.resolve().anchor[:2].upper()
        target = None
        for letter in "DEFGHIJ":
            candidate = f"{letter}:\\"
            if letter != own_drive[:1] and os.path.isdir(candidate):
                target = candidate
                break
        if target is None:
            self.skipTest("no second drive available")
        link = self.project / "root-junction"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), target],
                              capture_output=True, text=True)
        if made.returncode != 0:
            self.skipTest(f"could not create a junction: {made.stdout} {made.stderr}")
        try:
            with self.assertRaisesRegex(ValueError, "drive root"):
                jobs.check_access("read", str(link), None)
        finally:
            subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
            if link.exists() or link.is_symlink():
                os.rmdir(link)


class ResumePointPhantomTests(TempHome):
    def test_never_started_attempt_session_is_not_resumable(self):
        job = bare_job(self, attempts=[{
            "account": "a1", "before_start": True, "session_id": "phantom-uuid",
            "outcome": "error", "ended_at": time.time(),
        }])
        self.assertIsNone(jobs.resume_point(job))

    def test_never_started_attempt_keeps_the_inherited_session(self):
        original = bare_job(self, session_id="thread-original", account="primary")
        continuation = jobs.create_job(runtime="codex", prompt="continue", cwd=str(self.project),
                                         resume_job=original, start=False)["job_id"]
        # The continuation's only attempt allocated a fresh Claude-style id but never started.
        jobs.update_status(continuation, state="done", outcome="error", session_id=None, attempts=[{
            "account": "a1", "before_start": True, "session_id": "phantom-uuid",
            "outcome": "error", "ended_at": time.time(),
        }])
        self.assertEqual(jobs.resume_point(continuation), ("thread-original", "primary"))

    def test_started_attempt_session_is_resumable(self):
        job = bare_job(self, attempts=[{
            "account": "a1", "before_start": False, "session_id": "thread-real",
            "outcome": "error", "ended_at": time.time(), "exit_code": 1,
        }])
        self.assertEqual(jobs.resume_point(job), ("thread-real", "a1"))


class ResumePointEventLogTests(TempHome):
    def events(self, job, *thread_ids):
        folder = jobs.job_dir(job)
        write_text(folder / "events.jsonl",
                   "".join(json.dumps({"type": "thread.started", "thread_id": t}) + "\n" for t in thread_ids))

    def test_latest_event_announcement_wins_over_stale_stored_session(self):
        job = bare_job(
            self, outcome="lost", session_id="thread-A", account="a1",
            attempts=[
                {"account": "a1", "before_start": False, "session_id": "thread-A", "outcome": "usage_limit"},
                {"account": "a2", "before_start": False, "session_id": None},
            ])
        self.events(job, "thread-A", "thread-B")
        self.assertEqual(jobs.resume_point(job), ("thread-B", "a2"))

    def test_latest_event_wins_over_stale_top_level_session_in_attempts(self):
        # Top-level status.session_id is stale (thread-A) but a later attempt's
        # session (thread-B) was stored and announced in the event log after it.
        job = bare_job(
            self, outcome="lost", session_id="thread-A", account="a1",
            attempts=[
                {"account": "a1", "before_start": False, "session_id": "thread-A", "outcome": "usage_limit"},
                {"account": "a2", "before_start": False, "session_id": "thread-B", "outcome": "error"},
            ])
        self.events(job, "thread-A", "thread-B")
        self.assertEqual(jobs.resume_point(job), ("thread-B", "a2"))

    def test_stored_latest_session_wins_over_an_older_event_announcement(self):
        job = bare_job(
            self, outcome="lost", session_id="thread-B", account="a2",
            attempts=[
                {"account": "a1", "before_start": False, "session_id": "thread-A", "outcome": "usage_limit"},
                {"account": "a2", "before_start": False, "session_id": "thread-B", "outcome": "error"},
            ])
        self.events(job, "thread-A")
        self.assertEqual(jobs.resume_point(job), ("thread-B", "a2"))


class NeverRanTests(TempHome):
    def test_legacy_attempt_with_exit_code_ran(self):
        self.assertFalse(jobs._never_ran({"attempts": [{"account": "a1", "exit_code": 1}]}))

    def test_legacy_attempt_without_evidence_is_neutral(self):
        self.assertFalse(jobs._never_ran({"attempts": [{"account": "a1", "outcome": "error"}]}))

    def test_explicit_before_start_never_ran(self):
        self.assertTrue(jobs._never_ran({"attempts": [{"account": "a1", "before_start": True}]}))
        self.assertTrue(jobs._never_ran({"attempts": []}))

    def test_explicit_started_attempt_ran(self):
        self.assertFalse(jobs._never_ran({"attempts": [{"account": "a1", "before_start": False}]}))
        self.assertFalse(jobs._never_ran({"attempts": [{"account": "a1", "started_at": time.time()}]}))

    def test_legacy_exit_code_resume_advice_does_not_claim_nothing_ran(self):
        job = bare_job(self, attempts=[{"account": "a1", "exit_code": 1, "outcome": "error"}])
        with self.assertRaises(ValueError) as caught:
            jobs.create_job(runtime="codex", prompt="go", cwd=str(self.project), resume_job=job, start=False)
        message = str(caught.exception)
        self.assertNotIn("nothing ran", message)
        self.assertIn("no session to continue", message)


class ReadResultBoundedTests(TempHome):
    """CORE-28 (jobs half): previews read a bounded prefix, with exact truncation flags."""

    def job_with_long_result(self):
        job = bare_job(self)
        content = "".join(str(i % 10) for i in range(100_000))
        write_text(jobs.job_dir(job) / "result.md", content)
        return job, content

    def test_preview_is_exact_prefix_and_flagged_truncated(self):
        job, content = self.job_with_long_result()
        result = jobs.read_result(job, 100)
        self.assertEqual(result["result"], content[:100])
        self.assertTrue(result["result_truncated"])

    def test_full_read_when_limit_exceeds_content(self):
        job, content = self.job_with_long_result()
        result = jobs.read_result(job, 200_000)
        self.assertEqual(result["result"], content)
        self.assertFalse(result["result_truncated"])

    def test_none_limit_reads_everything_untruncated(self):
        job, content = self.job_with_long_result()
        result = jobs.read_result(job, None)
        self.assertEqual(result["result"], content)
        self.assertFalse(result["result_truncated"])

    def test_negative_max_chars_is_empty_truncated_preview(self):
        job, _content = self.job_with_long_result()
        result = jobs.read_result(job, -5)
        self.assertEqual(result["result"], "")
        self.assertTrue(result["result_truncated"])

    def test_exact_limit_is_not_truncated(self):
        job = bare_job(self)
        write_text(jobs.job_dir(job) / "result.md", "ab" * 50)
        result = jobs.read_result(job, 100)
        self.assertEqual(result["result"], "ab" * 50)
        self.assertFalse(result["result_truncated"])


if __name__ == "__main__":
    unittest.main()
