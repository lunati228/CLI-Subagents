"""A session lists its own jobs by default, under an owner id that survives restarts.

Before, `csa jobs` and `subagent_list` showed every session's jobs, so a session
with many neighbours had to read task names to guess which jobs were its own.
Each top-level job now records `owner_session`: the desktop app's session id
when there is one (it survives app restarts, rewinds and compactions, while
Claude Code's own session id changes), else the host CLI's session or thread id.
The listings default to the caller's jobs and their helpers.
"""

import contextlib
import io
import os
from unittest.mock import patch

from test_watch_peek import JobFiles

from cli_subagents import cli, jobs, tools
from cli_subagents.fsutil import read_json, write_json


def _spec(job):
    return read_json(jobs.job_dir(job) / "spec.json", {})


class OwnJobsTests(JobFiles):
    def setUp(self):
        super().setUp()
        config = self.home / "config.toml"
        config.write_text("max_depth = 2\n" + config.read_text(encoding="utf-8"), encoding="utf-8")

    def job_as(self, host=None, session=None, **env):
        values = {key: value for key, value in (("CLAUDE_CODE_HOST_SESSION_ID", host),
                                                 ("CLAUDE_CODE_SESSION_ID", session)) if value}
        with patch.dict(os.environ, {**values, **env}):
            job = self.make_job()
        self.finish(job)
        return job

    def listing(self, **env):
        with patch.dict(os.environ, env):
            return [job["job_id"] for job in jobs.list_jobs(50, owner=jobs.caller_owner(),
                                                            legacy_session=os.environ.get("CLAUDE_CODE_SESSION_ID"))]

    def test_the_owner_prefers_the_desktop_session_id_and_survives_a_new_claude_session_id(self):
        mine = self.job_as(host="local_a", session="cc-1")
        theirs = self.job_as(host="local_b", session="cc-2")
        self.assertEqual(_spec(mine)["owner_session"], "local_a")
        # After an app restart Claude Code hands the same desktop session a new id.
        self.assertEqual(self.listing(CLAUDE_CODE_HOST_SESSION_ID="local_a", CLAUDE_CODE_SESSION_ID="cc-9"), [mine])
        self.assertEqual(self.listing(CLAUDE_CODE_HOST_SESSION_ID="local_b"), [theirs])
        everyone = [job["job_id"] for job in jobs.list_jobs(50)]
        self.assertCountEqual(everyone, [mine, theirs])

    def test_helpers_belong_to_their_root_jobs_owner(self):
        root = self.job_as(host="local_a")
        with patch.dict(os.environ, {"CLAUDE_CODE_HOST_SESSION_ID": "local_a", "CLI_SUBAGENTS_DEPTH": "1",
                                     "CLI_SUBAGENTS_JOB_ID": root}):
            helper = self.make_job()
        self.finish(helper)
        self.job_as(host="local_b")
        self.assertIsNone(_spec(helper)["owner_session"])
        self.assertCountEqual(self.listing(CLAUDE_CODE_HOST_SESSION_ID="local_a"), [root, helper])

    def test_a_worker_has_no_owner_and_keeps_its_helper_scope(self):
        self.assertIsNone(jobs.caller_owner({"CLAUDE_CODE_HOST_SESSION_ID": "local_a",
                                             "CLI_SUBAGENTS_JOB_ID": "20261212-000000-abcdef"}))

    def test_codex_sessions_own_jobs_by_thread_id(self):
        self.assertEqual(jobs.caller_owner({"CODEX_THREAD_ID": "thread-1"}), "thread-1")
        self.assertIsNone(jobs.caller_owner({}))
        job = self.job_as(CODEX_THREAD_ID="thread-1")
        self.job_as(CODEX_THREAD_ID="thread-2")
        self.assertEqual(self.listing(CODEX_THREAD_ID="thread-1"), [job])

    def test_jobs_from_before_owners_match_on_the_current_claude_session(self):
        mine = self.job_as(session="cc-1")
        other = self.job_as(session="cc-2")
        # Drop the owner as an older csa would have written the spec.
        for job in (mine, other):
            spec = _spec(job)
            spec.pop("owner_session")
            write_json(jobs.job_dir(job) / "spec.json", spec)
        jobs._write_session_index({})  # force a rebuild from the specs
        self.assertEqual(self.listing(CLAUDE_CODE_HOST_SESSION_ID="local_x", CLAUDE_CODE_SESSION_ID="cc-1"), [mine])

    def test_a_continuation_without_session_variables_keeps_the_owner(self):
        root = self.job_as(host="local_a")
        self.finish(root, session_id="worker-session", account="a1")
        create = jobs.create_job
        with patch.object(jobs, "create_job", side_effect=lambda **kwargs: create(**kwargs, start=False)):
            follow_up = tools.continue_job(root, "Keep going.")["new_job"]["job_id"]
        self.assertEqual(_spec(follow_up)["owner_session"], "local_a")

    def test_an_index_written_before_owners_still_reads(self):
        write_json(self.home / "state" / "session-jobs.json",
                   {"version": 1, "jobs": {"20261212-000000-abcdef": {"session": "s", "parent": None,
                                                                       "continues": None}}})
        self.assertEqual(jobs._read_session_index(),
                         {"20261212-000000-abcdef": {"session": "s", "parent": None, "continues": None}})

    def test_csa_jobs_lists_this_sessions_jobs_unless_asked_for_all(self):
        mine = self.job_as(host="local_a")
        theirs = self.job_as(host="local_b")

        def run(*argv):
            out = io.StringIO()
            with patch.dict(os.environ, {"CLAUDE_CODE_HOST_SESSION_ID": "local_a"}), contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["jobs", *argv]), 0)
            return out.getvalue()

        scoped = run()
        self.assertIn("Jobs of this session", scoped)
        self.assertIn(mine, scoped)
        self.assertNotIn(theirs, scoped)
        everyone = run("--all-sessions")
        self.assertIn(mine, everyone)
        self.assertIn(theirs, everyone)
        self.assertNotIn("Jobs of this session", everyone)

    def test_subagent_list_is_scoped_with_an_opt_out(self):
        mine = self.job_as(host="local_a")
        theirs = self.job_as(host="local_b")
        with patch.dict(os.environ, {"CLAUDE_CODE_HOST_SESSION_ID": "local_a"}):
            scoped = tools.call("subagent_list", {})
            everyone = tools.call("subagent_list", {"all_sessions": True})
        self.assertEqual([job["job_id"] for job in scoped["jobs"]], [mine])
        self.assertIn("scope", scoped)
        self.assertCountEqual([job["job_id"] for job in everyone["jobs"]], [mine, theirs])
        self.assertNotIn("scope", everyone)
