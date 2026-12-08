"""Continuing a job with other access, folder or extra folders, also while it runs.

Covers the 2026-12-08 incident: four Codex jobs ran read-only for phase 1, then were continued
with `csa message` for phase 2 (edits, each in its own worktree). The continuations kept
access=read and the old folder, because continue_job copied them from the old job and neither
`csa message` nor subagent_message could change them. Fake CLIs only; no real job runs.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import cli, jobs, limits, peek, tools
from cli_subagents.config import load_config, save_config
from cli_subagents.fsutil import read_json, write_json, write_text
from cli_subagents.runtimes.antigravity import AntigravityRuntime
from cli_subagents.runtimes.base import JobSpec
from cli_subagents.runtimes.claude import ClaudeRuntime
from cli_subagents.runtimes.codex import CodexRuntime
from cli_subagents.runtimes.opencode import OpenCodeRuntime

HERE = Path(__file__).resolve().parent


class ContinueAccessTests(TempHome):
    def setUp(self):
        super().setUp()
        os.environ.update(
            CLAUDE_CONFIG_DIR=str(self.primary), CODEX_HOME=str(self.root / "codex"),
            CLI_SUBAGENTS_CODEX_COMMAND=json.dumps([sys.executable, str(HERE / "fake_codex.py")]),
            CLI_SUBAGENTS_OPENCODE_COMMAND=json.dumps([sys.executable, str(HERE / "fake_opencode.py")]),
        )
        config = load_config()
        for name, runtime in config.runtimes.items():
            runtime.primary = self.primary if name == "claude" else self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.accounts = []
            runtime.include_primary = True
        save_config(config)
        self.other = self.root / "worktree"
        self.extra = self.root / "extra"
        self.other.mkdir()
        self.extra.mkdir()
        self.unavailable = patch.object(limits, "_available_runtime", return_value=False)
        self.unavailable.start()
        self.open_records = []

    def tearDown(self):
        for job_id in self.open_records:
            jobs.update_status(job_id, state="done", outcome="success")
        self.unavailable.stop()
        super().tearDown()

    # Helpers -----------------------------------------------------------------

    def stopped(self, runtime="codex", access="read", session="thread-1", add_dirs=None):
        status = jobs.create_job(runtime=runtime, prompt="map the area", cwd=str(self.project), access=access,
                                 add_dirs=add_dirs, start=False)
        jobs.update_status(status["job_id"], state="done", outcome="success", session_id=session,
                           account="primary", finished_at=time.time())
        return status["job_id"]

    def running_record(self, session="thread-1"):
        """A job that looks like it runs (its runner PID is this test process)."""

        job_id = self.stopped()
        now = time.time()
        jobs.update_status(job_id, state="running", outcome=None, session_id=session, started_at=now - 5,
                           finished_at=None)
        write_text(jobs.job_dir(job_id) / "runner.pid", str(os.getpid()))
        self.open_records.append(job_id)
        return job_id

    def cont(self, job_id, text="phase 2: make the edits", **switch):
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            reply = tools.continue_job(job_id, text, **switch)
        self.open_records.append(reply["new_job"]["job_id"])
        return reply, jobs.read_spec(reply["new_job"]["job_id"])

    # Stopped jobs ------------------------------------------------------------

    def test_stopped_job_continues_with_new_access_folder_and_extra_folders(self):
        job = self.stopped()
        reply, spec = self.cont(job, access="edit", cwd=str(self.other), add_dirs=[str(self.extra)])
        self.assertEqual((spec.access, spec.cwd, spec.add_dirs),
                         ("edit", str(self.other.resolve()), [str(self.extra.resolve())]))
        self.assertEqual(spec.resume_session, "thread-1")
        new_status = jobs.read_status(spec.job_id)
        self.assertEqual(new_status["continues"], job)
        self.assertEqual(jobs.latest_continuation(job), spec.job_id)
        self.assertFalse(reply.get("paused"))
        self.assertEqual(reply["changed"], {"access": "edit", "cwd": str(self.other.resolve()),
                                            "add_dirs": [str(self.extra.resolve())]})

    def test_worker_is_told_what_changed(self):
        _reply, spec = self.cont(self.stopped(), access="edit", cwd=str(self.other))
        first, rest = spec.prompt.split("\n\n", 1)
        self.assertTrue(first.startswith("[csa] Your access is now edit"), first)
        self.assertIn(f"your folder is now {self.other.resolve()}", first)
        self.assertIn("read-only limits no longer apply", first)
        self.assertEqual(rest, "phase 2: make the edits")

    def test_access_goes_down_too(self):
        _reply, spec = self.cont(self.stopped(access="edit"), access="read")
        self.assertEqual(spec.access, "read")
        self.assertIn("Your access is now read", spec.prompt)
        self.assertNotIn("no longer apply", spec.prompt.split("\n\n", 1)[0])

    def test_extra_folders_can_be_dropped(self):
        _reply, spec = self.cont(self.stopped(add_dirs=[str(self.extra)]), add_dirs=[])
        self.assertEqual(spec.add_dirs, [])
        self.assertIn("extra folders are now none", spec.prompt)

    def test_same_values_continue_as_before_without_a_note(self):
        _reply, spec = self.cont(self.stopped(), access="read", cwd=str(self.project))
        self.assertEqual(spec.prompt, "phase 2: make the edits")

    def test_a_bad_folder_is_refused(self):
        job = self.stopped()
        with self.assertRaisesRegex(ValueError, "cwd must be an existing absolute directory"):
            tools.continue_job(job, "go", cwd=str(self.root / "missing"))
        with self.assertRaisesRegex(ValueError, "add_dirs entry is not an existing absolute folder"):
            tools.continue_job(job, "go", add_dirs=[str(self.root / "missing")])
        self.assertEqual(jobs.latest_continuation(job), job)

    def test_reply_to_cannot_be_combined_with_a_switch(self):
        with self.assertRaisesRegex(ValueError, "reply_to"):
            tools.continue_job(self.stopped(), "yes", reply_to="q1", access="edit")

    def test_opencode_and_antigravity_refuse_a_folder_change_but_switch_access(self):
        for runtime, name in (("opencode", "OpenCode"), ("antigravity", "Antigravity")):
            with self.subTest(runtime=runtime):
                job = self.stopped(runtime=runtime, session="ses_1" if runtime == "opencode" else "conv-1")
                with self.assertRaisesRegex(ValueError, name):
                    tools.continue_job(job, "go", cwd=str(self.other))
                _reply, spec = self.cont(job, access="edit", add_dirs=[str(self.extra)])
                self.assertEqual((spec.access, spec.add_dirs), ("edit", [str(self.extra.resolve())]))

    def test_antigravity_note_stays_neutral(self):
        _reply, spec = self.cont(self.stopped(runtime="antigravity", session="conv-1"), access="edit")
        self.assertTrue(spec.prompt.startswith("[note] Your access is now edit"), spec.prompt[:80])

    # Running jobs --------------------------------------------------------------

    def test_running_job_is_paused_then_continued(self):
        os.environ["FAKE_CODEX_SCENARIO"] = "success_pause"  # the worker keeps running after its turn
        job = jobs.create_job(runtime="codex", prompt="map the area", cwd=str(self.project), access="read")["job_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            current = read_json(jobs.job_dir(job) / "status.json", {}) or {}
            if current.get("state") == "running" and current.get("session_id"):
                break
            time.sleep(0.2)
        self.assertEqual(jobs.read_status(job).get("session_id"), "thread-codex")
        os.environ.pop("FAKE_CODEX_SCENARIO")
        reply = tools.continue_job(job, "phase 2", access="edit", cwd=str(self.other))
        self.assertTrue(reply["paused"])
        self.assertIn("paused", reply["delivered"])
        new_job = reply["new_job"]["job_id"]
        old = jobs.read_status(job)
        self.assertEqual((old["state"], old["outcome"]), ("done", "cancelled"))
        self.assertIn(f"paused to continue as job {new_job}", old["message"])
        self.assertFalse(jobs.is_pending(job))  # the caller paused it: no wake-up for "cancelled"
        self.assertEqual(jobs.read_status(new_job)["continues"], job)
        final = jobs.wait_for(new_job, 60)
        self.assertEqual(final["outcome"], "success", final)
        self.assertEqual(jobs.latest_continuation(job), new_job)
        record = self.records()[-1]
        argv = record["argv"]
        self.assertEqual(argv[argv.index("resume") + 1], "thread-codex")
        self.assertEqual(argv[argv.index("-C") + 1], str(self.other.resolve()))
        self.assertIn("sandbox_mode=workspace-write", argv)
        self.assertIn("[csa] Your access is now edit", record["stdin"])

    def test_running_job_without_a_session_is_refused_and_left_running(self):
        job = self.running_record(session=None)
        with self.assertRaisesRegex(ValueError, "no session yet"):
            tools.continue_job(job, "phase 2", access="edit")
        self.assertEqual(jobs.read_status(job)["state"], "running")
        self.assertFalse((jobs.job_dir(job) / "cancel").exists())

    def test_refusals_come_before_the_pause(self):
        job = self.running_record()
        with self.assertRaisesRegex(ValueError, "cwd must be an existing absolute directory"):
            tools.continue_job(job, "phase 2", access="edit", cwd=str(self.root / "missing"))
        self.assertFalse((jobs.job_dir(job) / "cancel").exists())
        self.assertEqual(jobs.read_status(job)["state"], "running")

    def test_running_job_with_unchanged_values_gets_the_message_queued(self):
        job = self.running_record()
        reply = tools.continue_job(job, "a follow-up", access="read")
        self.assertEqual(reply["delivered"], "queued for the running subagent")
        self.assertFalse((jobs.job_dir(job) / "cancel").exists())

    # Parent cap and full -----------------------------------------------------

    def helper_of(self, parent_access):
        parent = jobs.create_job(runtime="codex", prompt="lead", cwd=str(self.project), access=parent_access,
                                 add_dirs=[str(self.other), str(self.extra)], start=False)["job_id"]
        os.environ.update(CLI_SUBAGENTS_DEPTH="1", CLI_SUBAGENTS_JOB_ID=parent)
        self.addCleanup(lambda: [os.environ.pop(key, None) for key in ("CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID")])
        config = load_config()
        config.max_depth = 3
        save_config(config)
        return self.stopped(access="read")

    def test_a_worker_cannot_raise_its_helper_past_its_own_access(self):
        helper = self.helper_of("read")
        with self.assertRaisesRegex(ValueError, "access=read can't start a helper with access=edit"):
            tools.continue_job(helper, "go", access="edit")
        self.assertEqual(jobs.latest_continuation(helper), helper)

    def test_full_keeps_the_fresh_start_gate(self):
        helper = self.helper_of("edit")
        with self.assertRaisesRegex(ValueError, "access=edit can't start a helper with access=full"):
            tools.continue_job(helper, "go", access="full")
        _reply, spec = self.cont(helper, access="edit", cwd=str(self.other))  # within the parent's folders
        self.assertEqual(spec.access, "edit")

    def test_a_helper_cannot_move_outside_its_parents_folders(self):
        helper = self.helper_of("edit")
        outside = self.root / "outside"
        outside.mkdir()
        with self.assertRaisesRegex(ValueError, "outside the parent job's authorized folders"):
            tools.continue_job(helper, "go", cwd=str(outside))

    # Front ends --------------------------------------------------------------

    def test_cli_message_takes_the_switch_options(self):
        job = self.stopped()
        output = io.StringIO()
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()), contextlib.redirect_stdout(output):
            code = cli.main(["message", job, "phase 2", "--access", "edit", "--cwd", str(self.other),
                             "--add-dir", str(self.extra)])
        self.assertEqual(code, 0)
        new_job = json.loads(output.getvalue())["new_job"]["job_id"]
        self.open_records.append(new_job)
        spec = jobs.read_spec(new_job)
        self.assertEqual((spec.access, spec.cwd, spec.add_dirs),
                         ("edit", str(self.other.resolve()), [str(self.extra.resolve())]))
        self.assertEqual(peek.snapshot(new_job, text=False)["access"], "edit")
        row = next(item for item in peek.job_feed(None, include_finished=True)["jobs"] if item["job_id"] == new_job)
        self.assertEqual((row["access"], row["cwd"]), ("edit", str(self.other.resolve())))
        # Its runner PID is this test process: finish it before the next switch would pause it.
        jobs.update_status(new_job, state="done", outcome="success", session_id="thread-1")
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()), contextlib.redirect_stdout(io.StringIO()):
            cli.main(["message", new_job, "drop it", "--no-add-dir"])
        self.assertEqual(jobs.read_spec(jobs.latest_continuation(job)).add_dirs, [])

    def test_mcp_schema_offers_the_switch(self):
        definition = next(item for item in tools.DEFINITIONS if item["name"] == "subagent_message")
        properties = definition["inputSchema"]["properties"]
        self.assertEqual(properties["access"]["enum"], ["read", "edit", "full"])
        self.assertIn("cwd", properties)
        self.assertEqual(properties["add_dirs"]["type"], "array")
        self.assertIn("pauses", definition["description"])

    def test_message_help_says_how_to_switch(self):
        help_text = cli.build_parser()._subparsers._group_actions[0].choices["message"].format_help()
        for option in ("--access", "--cwd", "--add-dir", "--no-add-dir"):
            self.assertIn(option, help_text)


class ResumeArgvTests(TempHome):
    """Each runtime builds a resumed worker from the continuation's own access and folders."""

    def setUp(self):
        super().setUp()
        self.other = self.root / "worktree"
        self.extra = self.root / "extra"
        self.other.mkdir()
        self.extra.mkdir()

    def spec(self, runtime, access, session, **values):
        return JobSpec(job_id="resumed", runtime=runtime, prompt="p", cwd=str(self.other), access=access,
                       add_dirs=[str(self.extra)], resume_session=session, **values)

    def test_codex_resume_names_the_folder_before_the_subcommand(self):
        os.environ["CLI_SUBAGENTS_CODEX_COMMAND"] = json.dumps([sys.executable, "fake"])
        (self.home / "config.toml").write_text(f"[codex]\nprimary = {json.dumps(str(self.primary))}\n", encoding="utf-8")
        config = load_config().runtime("codex")
        for access, mode in (("read", "sandbox_mode=read-only"), ("edit", "sandbox_mode=workspace-write")):
            with self.subTest(access=access):
                argv = CodexRuntime().launch(config, config.primary_account(), self.spec("codex", access, "t-1"),
                                             "p", {}).argv
                # `codex exec resume` keeps the thread's saved folder unless `exec -C` names one, and
                # -C after `resume` is rejected (codex-cli 0.172.0).
                self.assertLess(argv.index("-C"), argv.index("resume"))
                self.assertEqual(argv[argv.index("-C") + 1], str(self.other))
                self.assertIn(mode, argv)
        argv = CodexRuntime().launch(config, config.primary_account(), self.spec("codex", "edit", "t-1"), "p", {}).argv
        roots = f"sandbox_workspace_write.writable_roots={json.dumps([str(self.extra)])}"
        self.assertEqual(argv[argv.index(roots) - 1], "-c")

    def test_claude_resume_gets_the_new_mode_tools_and_folders(self):
        (self.home / "config.toml").write_text(f"[claude]\nprimary = {json.dumps(str(self.primary))}\n", encoding="utf-8")
        config = load_config().runtime("claude")
        account = config.primary_account()
        runtime = ClaudeRuntime()
        for access in ("read", "edit"):
            with self.subTest(access=access):
                spec = self.spec("claude", access, "sess-1")
                argv = runtime.launch(config, account, spec, "p", runtime.prepare(config, account, spec)).argv
                self.assertEqual(argv[argv.index("--resume") + 1], "sess-1")
                self.assertEqual(argv[argv.index("--permission-mode") + 1],
                                 "dontAsk" if access == "read" else config.edit_permission_mode)
                self.assertEqual(argv[argv.index("--add-dir") + 1], str(self.extra))
                disallowed = argv[argv.index("--disallowedTools") + 1].split(",") if "--disallowedTools" in argv else []
                self.assertEqual("Edit" in disallowed, access == "read")

    def test_antigravity_resume_gets_the_new_mode(self):
        os.environ["CLI_SUBAGENTS_AGY_COMMAND"] = json.dumps([sys.executable, "fake"])
        (self.home / "config.toml").write_text(f"[antigravity]\nprimary = {json.dumps(str(self.root / 'agy'))}\n",
                                               encoding="utf-8")
        config = load_config().runtime("antigravity")
        runtime = AntigravityRuntime()
        for access, mode in (("read", "plan"), ("edit", "accept-edits"), ("full", "accept-edits")):
            with self.subTest(access=access), patch.object(runtime, "worker_home", return_value=None):
                argv = runtime.launch(config, config.primary_account(), self.spec("antigravity", access, "conv-1"),
                                      "p", {}).argv
                self.assertEqual(argv[argv.index("--mode") + 1], mode)
                self.assertEqual(argv[argv.index("--conversation") + 1], "conv-1")
                self.assertIn(f"--add-dir={self.extra}", argv)
                self.assertEqual("--dangerously-skip-permissions" in argv, access == "full")

    def test_opencode_resume_gets_the_new_rules_and_workspaces(self):
        os.environ["CLI_SUBAGENTS_OPENCODE_COMMAND"] = json.dumps([sys.executable, str(HERE / "fake_opencode.py")])
        for name in ("DATA", "CONFIG", "STATE", "CACHE"):
            os.environ[f"XDG_{name}_HOME"] = str(self.root / name.lower())
        from cli_subagents.config import RuntimeConfig

        config = RuntimeConfig(runtime="opencode", primary=self.root / "config" / "opencode")
        runtime = OpenCodeRuntime()
        for access in ("read", "edit", "full"):
            with self.subTest(access=access):
                spec = JobSpec(job_id=f"oc-{access}", runtime="opencode", prompt="p", cwd=str(self.project),
                               access=access, add_dirs=[str(self.extra)], resume_session="ses_1")
                launch = runtime.launch(config, config.primary_account(), spec, "p", {})
                self.assertEqual(launch.argv[launch.argv.index("-s") + 1], "ses_1")
                self.assertEqual("--auto" in launch.argv, access == "full")
                context = jobs.job_dir(spec.job_id) / "review-context.json"
                if access == "full":
                    continue
                data = read_json(context)
                self.assertEqual((data["access"], data["workspaces"]), (access, [str(self.project), str(self.extra)]))
