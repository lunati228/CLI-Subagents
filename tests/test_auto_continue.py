"""Auto-continue: a worker that ends its turn while its helper jobs still run is continued in place."""

import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import follow, jobs, messages, peek
from cli_subagents.config import Account, load_config, save_config
from cli_subagents.fsutil import read_json, write_json
from cli_subagents.runner import Runner
from cli_subagents.runtimes.base import SUCCESS, TIMEOUT, AttemptResult

HERE = Path(__file__).resolve().parent


class AutoContinueBase(TempHome):
    def setUp(self):
        super().setUp()
        os.environ.update(
            CLI_SUBAGENTS_CODEX_COMMAND=json.dumps([os.sys.executable, str(HERE / "fake_codex.py")]),
        )
        config = load_config()
        for name, runtime in config.runtimes.items():
            if name == "opencode":
                continue
            runtime.primary = self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.accounts = [Account("a1", self.root / name / "a1")]
            runtime.when_full = "queue"
        save_config(config)

    def runner(self):
        record = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), account="a1",
                                 access="read", start=False)
        return Runner(record["job_id"])

    def child(self, parent_id):
        record = jobs.create_job(runtime="codex", prompt="helper task", cwd=str(self.project), account="a1",
                                 access="read", start=False)
        spec = read_json(jobs.job_dir(record["job_id"]) / "spec.json")
        spec["parent_job"] = parent_id
        write_json(jobs.job_dir(record["job_id"]) / "spec.json", spec)
        return record["job_id"]

    def finish_child(self, child_id):
        jobs.update_status(child_id, state="done", outcome=SUCCESS, finished_at=1)


class AutoContinueTests(AutoContinueBase):
    def test_success_turn_continues_while_helper_still_running(self):
        runner = self.runner()
        child_id = self.child(runner.job_id)
        calls = []

        def attempt(lease, prompt, session, owner, fallback):
            calls.append(prompt)
            if len(calls) == 2:
                self.assertIn(child_id, prompt)
                self.assertIn("subagent_wait", prompt)
                self.assertIn("still running", prompt)
                self.finish_child(child_id)
            return AttemptResult(SUCCESS, text="working", session_id="s1")

        with patch.object(runner, "_attempt", side_effect=attempt):
            self.assertEqual(runner.run(), 0)
        self.assertEqual(len(calls), 2)
        status = jobs.read_status(runner.job_id)
        self.assertEqual(status.get("auto_continue_turns"), 1)
        events = (runner.folder / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn('"csa.auto_continue"', events)
        self.assertIn(child_id, events)

    def test_no_continue_without_active_child(self):
        runner = self.runner()
        calls = []

        def attempt(lease, prompt, session, owner, fallback):
            calls.append(prompt)
            return AttemptResult(SUCCESS, text="done", session_id="s1")

        with patch.object(runner, "_attempt", side_effect=attempt):
            self.assertEqual(runner.run(), 0)
        self.assertEqual(len(calls), 1)

    def test_no_continue_with_open_question(self):
        runner = self.runner()
        child_id = self.child(runner.job_id)
        calls = []

        def attempt(lease, prompt, session, owner, fallback):
            calls.append(prompt)
            messages.post_from_worker(runner.job_id, "may I proceed?", kind="question")
            return AttemptResult(SUCCESS, text="asked", session_id="s1")

        with patch.object(runner, "_attempt", side_effect=attempt):
            self.assertEqual(runner.run(), 0)
        self.assertEqual(len(calls), 1)

    def test_no_continue_at_cap(self):
        runner = self.runner()
        runner.runtime_config.auto_continue_max_turns = 1
        self.child(runner.job_id)
        calls = []

        def attempt(lease, prompt, session, owner, fallback):
            calls.append(prompt)
            return AttemptResult(SUCCESS, text="working", session_id="s1")

        with patch.object(runner, "_attempt", side_effect=attempt):
            self.assertEqual(runner.run(), 0)
        self.assertEqual(len(calls), 2)  # first turn + the one allowed auto-continue
        self.assertEqual(jobs.read_status(runner.job_id).get("auto_continue_turns"), 1)

    def test_no_continue_when_setting_off(self):
        runner = self.runner()
        runner.runtime_config.auto_continue_with_helpers = False
        self.child(runner.job_id)
        calls = []

        def attempt(lease, prompt, session, owner, fallback):
            calls.append(prompt)
            return AttemptResult(SUCCESS, text="done", session_id="s1")

        with patch.object(runner, "_attempt", side_effect=attempt):
            self.assertEqual(runner.run(), 0)
        self.assertEqual(len(calls), 1)

    def test_timeout_note_lists_still_running_helper(self):
        runner = self.runner()
        child_id = self.child(runner.job_id)
        runner.finish(TIMEOUT, "stopped after 30 seconds",
                      AttemptResult(TIMEOUT, message="stopped after 30 seconds", session_id="s1"))
        result = (runner.folder / "result.md").read_text(encoding="utf-8")
        self.assertIn(child_id, result)
        self.assertIn("still running", result)

    def test_waiting_child_still_counts_as_active_helper(self):
        # A child with its own open question to its parent is "waiting", but its stored
        # state stays active, so it still holds the parent's turn open.
        runner = self.runner()
        child_id = self.child(runner.job_id)
        messages.post_from_worker(child_id, "which option?", kind="question")
        calls = []

        def attempt(lease, prompt, session, owner, fallback):
            calls.append(prompt)
            if len(calls) == 2:
                self.assertIn(child_id, prompt)
                self.finish_child(child_id)
            return AttemptResult(SUCCESS, text="working", session_id="s1")

        with patch.object(runner, "_attempt", side_effect=attempt):
            self.assertEqual(runner.run(), 0)
        self.assertEqual(len(calls), 2)

    def test_follow_up_rides_along_on_auto_continue_turn(self):
        runner = self.runner()
        child_id = self.child(runner.job_id)
        calls = []

        def attempt(lease, prompt, session, owner, fallback):
            calls.append(prompt)
            if len(calls) == 1:
                messages.post_to_worker(runner.job_id, "also update the changelog")
            if len(calls) == 2:
                self.assertIn(child_id, prompt)
                self.assertIn("also update the changelog", prompt)
                self.finish_child(child_id)
            return AttemptResult(SUCCESS, text="working", session_id="s1")

        with patch.object(runner, "_attempt", side_effect=attempt):
            self.assertEqual(runner.run(), 0)
        self.assertEqual(len(calls), 2)

    def test_auto_continue_counter_restored_on_runner_restart(self):
        for turns, events in ((2, []), (1, [{"turn": 1}, {"turn": 2}, {"turn": 3}])):
            with self.subTest(turns=turns, events=len(events)):
                record = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), account="a1",
                                         access="read", start=False)
                path = jobs.job_dir(record["job_id"]) / "status.json"
                status = read_json(path) or {}
                status["auto_continue_turns"] = turns
                if events:
                    status["auto_continue_events"] = events
                write_json(path, status)
                runner = Runner(record["job_id"])
                self.assertEqual(runner.auto_continues, max(turns, len(events)))


class PeekAutoContinueTests(AutoContinueBase):
    def set_status(self, job_id, **fields):
        path = jobs.job_dir(job_id) / "status.json"
        status = read_json(path) or {}
        status.update(fields)
        write_json(path, status)

    def test_peek_excludes_helper_whose_runner_died_without_mutating_it(self):
        runner = self.runner()
        live = self.child(runner.job_id)
        dead = self.child(runner.job_id)
        # Stored "running", but its runner pid/start stamp no longer match any live
        # runner and the record is stale: peek's liveness collapses it to "lost".
        self.set_status(dead, state="running", runner_pid=os.getpid(), runner_started=1.0, updated_at=0)
        self.set_status(runner.job_id, auto_continue_turns=1,
                        auto_continue_helpers=[{"job_id": live, "state": "running"}, {"job_id": dead, "state": "running"}])
        snapshot = peek.snapshot(runner.job_id)
        self.assertEqual([item["job_id"] for item in snapshot["active_helpers"]], [live])
        self.assertEqual(read_json(jobs.job_dir(dead) / "status.json")["state"], "running")  # peek never writes

    def test_peek_checks_only_recorded_helpers(self):
        # Peek runs on every pane poll, so it never scans every job folder for children:
        # a job that never auto-continued lists no helpers, even with an active child.
        runner = self.runner()
        self.child(runner.job_id)
        with patch.object(jobs, "active_children", side_effect=AssertionError("folder scan")):
            snapshot = peek.snapshot(runner.job_id)
        self.assertEqual(snapshot["active_helpers"], [])

    def test_peek_rejects_bool_auto_continue_turns(self):
        runner = self.runner()
        self.set_status(runner.job_id, auto_continue_turns=True,
                        auto_continue_helpers=["bad", {"job_id": "j1", "state": "running"}])
        snapshot = peek.snapshot(runner.job_id)
        self.assertEqual(snapshot["auto_continue_turns"], 0)
        self.assertEqual(snapshot["auto_continue_helpers"], [{"job_id": "j1", "state": "running"}])


class FollowAutoContinueTests(AutoContinueBase):
    def shown_control_lines(self, records):
        runner = self.runner()
        line = json.dumps({"type": "csa.auto_continue", "event_offset": 0, "message": "fake"}) + "\n"
        events = runner.folder / "events.jsonl"
        events.write_text(line, encoding="utf-8")
        status = read_json(runner.folder / "status.json") or {}
        status["auto_continue_events"] = records
        write_json(runner.folder / "status.json", status)

        follower = follow.Follower.__new__(follow.Follower)
        follower.job_id = runner.job_id
        follower.events = events
        follower.position = 0
        follower.status = {}
        shown = []
        follower.control = lambda text: shown.append(text)
        follower._feed = lambda *args: None
        follower.emit_worker = lambda *args: None
        follower.read_events(final=True)
        return shown

    def test_follow_ignores_malformed_auto_continue_records(self):
        self.assertEqual(self.shown_control_lines(["bad", 42, None]), [])

    def test_follow_prints_authenticated_auto_continue_line(self):
        message = "auto-continuing in place (1 of 20): helper job(s) still running: j1 (running)"
        shown = self.shown_control_lines([{"event_offset": 0, "message": message}])
        self.assertEqual(shown, [message])


class AutoContinueConfigTests(TempHome):
    def test_config_keys_parse_and_round_trip(self):
        self.write_config(extra="auto_continue_with_helpers = false\nauto_continue_max_turns = 3")
        runtime = load_config().runtime("claude")
        self.assertEqual((runtime.auto_continue_with_helpers, runtime.auto_continue_max_turns), (False, 3))
        save_config(load_config())
        reloaded = load_config().runtime("claude")
        self.assertEqual((reloaded.auto_continue_with_helpers, reloaded.auto_continue_max_turns), (False, 3))

    def test_config_defaults(self):
        runtime = load_config().runtime("claude")
        self.assertEqual((runtime.auto_continue_with_helpers, runtime.auto_continue_max_turns), (True, 20))

    def test_config_rejects_bad_cap(self):
        self.write_config(extra="auto_continue_max_turns = -1")
        with self.assertRaises(ValueError):
            load_config()


if __name__ == "__main__":
    unittest.main()
