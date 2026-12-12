"""The session job feed reads only the session's own folders once its index exists.

A per-session read used to open status.json and spec.json for every job folder
before filtering by host session, so the pane poll got slower as jobs piled up.
`jobs.session_index` keeps one small index (host session, parent job and
continues per job, captured when the job is created); `_session_jobs` follows
the same parent/continuation links from that index and opens only the matched
folders. A missing or torn index falls back to one full scan and rebuilds it.
"""

import json
import os
import time
from unittest.mock import patch

from test_watch_peek import JobFiles

from cli_subagents import jobs, peek, tools
from cli_subagents.config import state_dir
from cli_subagents.fsutil import write_json

FOREIGN = 60


def _index_path():
    return state_dir() / "session-jobs.json"


class SessionIndexReadTests(JobFiles):
    def _foreign_job(self, session):
        env = {"CLAUDE_CODE_SESSION_ID": session} if session else {}
        with patch.dict(os.environ, env, clear=False):
            if not session:
                os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
            job = jobs.create_job(runtime="claude", prompt="foreign task", cwd=str(self.project),
                                  start=False)["job_id"]
        now = time.time()
        jobs.update_status(job, state="done", outcome="success", created_at=now - 10,
                           started_at=now - 10, updated_at=now - 5, finished_at=now - 5)
        return job

    def _seed(self):
        """A session job + its helper + a cross-session continuation, among foreign jobs."""

        config = self.home / "config.toml"
        config.write_text("max_depth = 2\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            parent = self.make_job()
        self.finish(parent, session_id="worker-session", account="a1")
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent}):
            helper = self.make_job()
        self.finish(helper)
        create = jobs.create_job
        with (patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-b"}),
              patch.object(jobs, "create_job", side_effect=lambda **kwargs: create(**kwargs, start=False))):
            continuation = tools.continue_job(parent, "Keep going.")["new_job"]["job_id"]
        self.finish(continuation, session_id="worker-session", account="a1")
        foreign = [self._foreign_job("host-other" if index % 2 else None) for index in range(FOREIGN)]
        return parent, helper, continuation, foreign

    def _feed(self, session="host-a"):
        return peek.job_feed(None, include_finished=True, session_id=session)["jobs"]

    def _counted_feed(self, session="host-a"):
        """One session feed with every status/spec read recorded by job id."""

        status_reads, spec_reads = [], []
        real_status, real_spec = jobs.load_status, peek._feed_spec

        def counting_status(folder, **kwargs):
            status_reads.append(folder.name)
            return real_status(folder, **kwargs)

        def counting_spec(folder):
            spec_reads.append(folder.name)
            return real_spec(folder)

        with patch.object(jobs, "load_status", side_effect=counting_status), \
                patch.object(peek, "_feed_spec", side_effect=counting_spec):
            rows = self._feed(session)
        return rows, set(status_reads), set(spec_reads)

    def test_indexed_feed_matches_full_scan_and_reads_only_matched_folders(self):
        parent, helper, continuation, foreign = self._seed()
        matched = {parent, helper, continuation}

        # A missing index rebuilds from one full scan and returns the same rows.
        _index_path().unlink(missing_ok=True)
        scanned_rows = self._feed()
        self.assertTrue(_index_path().is_file())
        index = json.loads(_index_path().read_text(encoding="utf-8"))
        self.assertEqual(index["jobs"][parent]["session"], "host-a")
        self.assertEqual(index["jobs"][helper]["parent"], parent)
        self.assertEqual(index["jobs"][continuation]["continues"], parent)

        rows, status_reads, spec_reads = self._counted_feed()
        self.assertEqual(rows, scanned_rows)
        self.assertEqual({row["job_id"] for row in rows}, matched)
        self.assertEqual({row["job_id"] for row in rows if row.get("chain_context")}, {continuation})
        self.assertTrue(status_reads <= matched, status_reads - matched)
        self.assertTrue(spec_reads <= matched, spec_reads - matched)

    def test_torn_index_rebuilds_and_pre_index_jobs_stay_found(self):
        parent, helper, continuation, foreign = self._seed()
        expected = {parent, helper, continuation}
        _index_path().write_text("{", encoding="utf-8")
        rows, status_reads, spec_reads = self._counted_feed()
        self.assertEqual({row["job_id"] for row in rows}, expected)
        self.assertTrue(status_reads <= set(foreign) | expected)  # the one rebuild scan may read all
        # The rebuild left a usable index: the next read touches only matched folders.
        json.loads(_index_path().read_text(encoding="utf-8"))
        rows, status_reads, spec_reads = self._counted_feed()
        self.assertEqual({row["job_id"] for row in rows}, expected)
        self.assertTrue(status_reads <= expected, status_reads - expected)
        self.assertTrue(spec_reads <= expected, spec_reads - expected)

    def test_continuation_torn_at_index_build_is_found_once_status_restored(self):
        # A rebuild scan that meets a torn status must not freeze its links as
        # absent: the runner-alive recovery later rewrites the genuine status,
        # and the feed has to find the continuation with no folder churn.
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            origin = self.make_job()
        self.finish(origin, session_id="worker-session", account="a1")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-b"}):
            continuation = jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project),
                                           resume_job=origin, start=False)["job_id"]
        self.finish(continuation, session_id="worker-session", account="a1")
        for _ in range(3):
            self._foreign_job(None)
        genuine = json.loads((jobs.job_dir(continuation) / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(genuine["continues"], origin)

        (jobs.job_dir(continuation) / "status.json").write_text("{ torn", encoding="utf-8")
        _index_path().unlink(missing_ok=True)
        rows = {row["job_id"]: row for row in self._feed()}
        # While torn, the rebuilt stand-in has no continues link (old scan agrees).
        self.assertEqual(set(rows), {origin})

        write_json(jobs.job_dir(continuation) / "status.json", genuine)
        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {origin, continuation})
        self.assertEqual(rows[origin]["continued_by"], continuation)
        self.assertTrue(rows[continuation].get("chain_context"))

    def test_continuation_sparse_status_at_build_is_found_once_restored(self):
        # A parseable status that simply lacks `continues` is not a known-absent
        # link: at build time it must not freeze continues=None, or the genuine
        # status restored later stays invisible until folder churn.
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            origin = self.make_job()
        self.finish(origin, session_id="worker-session", account="a1")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-b"}):
            continuation = jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project),
                                           resume_job=origin, start=False)["job_id"]
        self.finish(continuation, session_id="worker-session", account="a1")
        for _ in range(3):
            self._foreign_job(None)
        genuine = json.loads((jobs.job_dir(continuation) / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(genuine["continues"], origin)

        sparse = {key: value for key, value in genuine.items() if key != "continues"}
        write_json(jobs.job_dir(continuation) / "status.json", sparse)
        _index_path().unlink(missing_ok=True)
        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {origin})

        write_json(jobs.job_dir(continuation) / "status.json", genuine)
        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {origin, continuation})
        self.assertTrue(rows[continuation].get("chain_context"))

    def test_wrong_type_index_fields_rebuild_instead_of_empty_feed(self):
        # A parseable index with wrong-typed link fields and a matching folder
        # set is malformed, not a coerced all-None index: reject and rebuild.
        parent, helper, continuation, foreign = self._seed()
        index = json.loads(_index_path().read_text(encoding="utf-8"))
        index["jobs"][continuation]["continues"] = 123
        index["jobs"][helper]["parent"] = ["not", "a", "str"]
        index["jobs"][parent]["session"] = 42
        write_json(_index_path(), index)

        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {parent, helper, continuation})
        self.assertEqual(rows[continuation]["continues"], parent)
        rebuilt = json.loads(_index_path().read_text(encoding="utf-8"))
        self.assertEqual(rebuilt["jobs"][continuation]["continues"], parent)
        self.assertEqual(rebuilt["jobs"][parent]["session"], "host-a")

    def test_unreadable_index_falls_back_to_a_scan(self):
        # A persistent read failure on the index file (here: a directory where
        # the file belongs) must degrade to the old full scan, not crash the feed.
        parent, helper, continuation, foreign = self._seed()
        _index_path().unlink()
        _index_path().mkdir()
        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {parent, helper, continuation})

    def _deep_config(self):
        config = self.home / "config.toml"
        config.write_text("max_depth = 3\n" + config.read_text(encoding="utf-8"), encoding="utf-8")

    def _record(self, job, name):
        return json.loads((jobs.job_dir(job) / name).read_text(encoding="utf-8"))

    def _rewrite(self, job, name, value):
        write_json(jobs.job_dir(job) / name, value)

    def _helper_of(self, parent):
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent}):
            helper = self.make_job()
        self.finish(helper)
        return helper

    def _continuation_of(self, origin):
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-b"}):
            continuation = jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project),
                                           resume_job=origin, start=False)["job_id"]
        self.finish(continuation, session_id="worker-session", account="a1")
        return continuation

    def test_helper_of_restored_unknown_member_rejoins_feed(self):
        # The member is sparse (no host_session_id) at index build, so it is an
        # "unknown" candidate; its helper must become a candidate too, or the
        # restored member rejoins alone.
        self._deep_config()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            member = self.make_job()
        self.finish(member)
        helper = self._helper_of(member)
        genuine = self._record(member, "spec.json")
        self._rewrite(member, "spec.json",
                      {key: value for key, value in genuine.items() if key != "host_session_id"})
        _index_path().unlink(missing_ok=True)
        self.assertEqual(self._feed(), [])

        self._rewrite(member, "spec.json", genuine)
        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {member, helper})

    def test_helper_of_restored_unknown_continuation_rejoins_feed(self):
        # The continuation's status lacks `continues` at index build ("unknown");
        # after restore, its helper (parent_job -> continuation) must rejoin too.
        self._deep_config()
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            origin = self.make_job()
        self.finish(origin, session_id="worker-session", account="a1")
        continuation = self._continuation_of(origin)
        helper = self._helper_of(continuation)
        genuine = self._record(continuation, "status.json")
        self.assertEqual(genuine["continues"], origin)
        self._rewrite(continuation, "status.json",
                      {key: value for key, value in genuine.items() if key != "continues"})
        _index_path().unlink(missing_ok=True)
        self.assertEqual({row["job_id"] for row in self._feed()}, {origin})

        self._rewrite(continuation, "status.json", genuine)
        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {origin, continuation, helper})
        self.assertTrue(rows[continuation].get("chain_context"))

    def test_continuation_of_restored_unknown_member_rejoins_feed(self):
        # The member's host_session_id is wrong-typed at index build ("unknown");
        # its continuation must become a candidate through the seeded closure.
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            member = self.make_job()
        self.finish(member, session_id="worker-session", account="a1")
        continuation = self._continuation_of(member)
        genuine = self._record(member, "spec.json")
        self._rewrite(member, "spec.json", {**genuine, "host_session_id": 123})
        _index_path().unlink(missing_ok=True)
        self.assertEqual(self._feed(), [])

        self._rewrite(member, "spec.json", genuine)
        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {member, continuation})
        self.assertTrue(rows[continuation].get("chain_context"))

    def test_malformed_top_level_and_empty_link_fields_rebuild(self):
        parent, helper, continuation, foreign = self._seed()
        index = json.loads(_index_path().read_text(encoding="utf-8"))
        index["extra"] = True
        index["jobs"][parent]["session"] = ""
        write_json(_index_path(), index)

        rows = {row["job_id"]: row for row in self._feed()}
        self.assertEqual(set(rows), {parent, helper, continuation})
        rebuilt = json.loads(_index_path().read_text(encoding="utf-8"))
        self.assertEqual(set(rebuilt), {"version", "jobs"})
        self.assertEqual(rebuilt["jobs"][parent]["session"], "host-a")

    def test_sessionless_jobs_stay_invisible_to_sessions(self):
        parent, helper, continuation, foreign = self._seed()
        orphan = foreign[0]  # created with no host session at all
        rows = {row["job_id"]: row for row in self._feed("host-never")}
        self.assertEqual(rows, {})
        rows = {row["job_id"]: row for row in self._feed("host-other")}
        self.assertNotIn(orphan, rows)
        self.assertNotIn(parent, rows)
