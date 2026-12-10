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


class MaxTurnsValidationTests(TempHome):
    """CORE-33: a supplied max_turns of 0 must not silently become None."""

    def create(self, **kwargs):
        return jobs.create_job(runtime="codex", prompt="go", cwd=str(self.project), start=False, **kwargs)

    def test_zero_max_turns_raises(self):
        with self.assertRaisesRegex(ValueError, "max_turns must be a positive integer"):
            self.create(max_turns=0)

    def test_negative_max_turns_raises(self):
        with self.assertRaisesRegex(ValueError, "max_turns must be a positive integer"):
            self.create(max_turns=-1)

    def test_positive_max_turns_is_preserved(self):
        job = self.create(max_turns=3)["job_id"]
        self.assertEqual(jobs.read_spec(job).max_turns, 3)

    def test_omitted_max_turns_stays_none(self):
        job = self.create()["job_id"]
        self.assertIsNone(jobs.read_spec(job).max_turns)


class ListOrderingTests(TempHome):
    """CORE-32: order by the stored created_at, not by the random job-id suffix."""

    def two_jobs(self):
        # Name order and created_at order deliberately disagree: the job whose
        # id sorts first carries the newer created_at.
        first = bare_job(self)
        second = bare_job(self)
        small, large = sorted((first, second))
        now = time.time()
        jobs.update_status(small, created_at=now + 1000)
        jobs.update_status(large, created_at=now)
        return small, large

    def test_list_is_sorted_by_created_at_not_suffix(self):
        small, large = self.two_jobs()
        listed = [entry["job_id"] for entry in jobs.list_jobs(limit=10)]
        self.assertEqual(listed, [small, large])

    def test_continued_by_picks_newest_by_created_at(self):
        parent = bare_job(self)
        small, large = self.two_jobs()
        for child in (small, large):
            jobs.update_status(child, continues=parent)
        entries = {entry["job_id"]: entry for entry in jobs.list_jobs(limit=10)}
        self.assertEqual(entries[parent]["continued_by"], small)

    def test_non_dict_status_record_falls_back_without_crashing(self):
        # status.json holding valid JSON of the wrong type ("x", not an object):
        # ordering falls through to spec.json, and the job is still listed,
        # rebuilt as damaged like any other unreadable record.
        job = bare_job(self)
        write_text(jobs.job_dir(job) / "status.json", '"x"')
        listed = jobs.list_jobs(limit=10)
        entry = next((item for item in listed if item["job_id"] == job), None)
        self.assertIsNotNone(entry)
        self.assertTrue(entry.get("damaged"))


class QueuedLaunchRecoveryTests(TempHome):
    """CORE-14: a queued job whose launcher died before recording a runner pid
    is recovered as lost after the grace period, not queued forever."""

    def queued_job(self, age_seconds):
        # A production-shaped record: written by a launcher that meant to start a runner
        # (start=True records carry no stub marker), or by a build before the marker existed.
        status = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), start=False)
        path = jobs.job_dir(status["job_id"]) / "status.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record.pop("stub", None)
        write_text(path, json.dumps(record))
        jobs.update_status(status["job_id"], created_at=time.time() - age_seconds)
        return status["job_id"]

    def test_old_unstarted_stub_stays_queued(self):
        # A start=False stub never had a runner to lose: the launch grace must not reap it.
        status = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), start=False)
        job = status["job_id"]
        self.assertTrue(status.get("stub"))
        jobs.update_status(job, created_at=time.time() - 3600)
        # The marker survives a persist/reload round trip.
        self.assertTrue(jobs.load_status(jobs.job_dir(job)).get("stub"))
        aged = jobs.read_status(job)
        self.assertEqual(aged["state"], "queued")
        self.assertIsNone(aged["outcome"])
        self.assertTrue(aged.get("stub"))

    def test_old_queued_without_pid_is_lost(self):
        job = self.queued_job(3600)
        status = jobs.read_status(job)
        self.assertEqual(status["state"], "done")
        self.assertEqual(status["outcome"], jobs.LOST)
        # The recovery is persisted, not re-derived on every read.
        self.assertEqual(jobs.load_status(jobs.job_dir(job))["state"], "done")

    def test_young_queued_without_pid_stays_queued(self):
        job = self.queued_job(0)
        status = jobs.read_status(job)
        self.assertEqual(status["state"], "queued")
        self.assertIsNone(status["outcome"])

    def test_old_queued_with_pid_is_unchanged(self):
        job = self.queued_job(3600)
        write_text(jobs.job_dir(job) / "runner.pid", "999999")
        status = jobs.read_status(job)
        self.assertEqual(status["state"], "queued")
        self.assertIsNone(status["outcome"])


if __name__ == "__main__":
    unittest.main()
