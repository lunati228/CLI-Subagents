"""csa says when another model runs than the start named, and stays quiet otherwise."""

import contextlib
import io
import os
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import cli, jobs
from cli_subagents.peek import render, snapshot
from cli_subagents.ran_model import problem, reported
from cli_subagents.watch import watch


class Names(unittest.TestCase):
    def test_the_same_model_is_no_problem(self):
        for asked, ran in (
            ("claude-opus-5-6", "claude-opus-5-6"), ("claude-opus-5-6[1m]", "claude-opus-5-6"),
            ("claude-haiku-5-5", "claude-haiku-5-5-20261001"), ("gemini-4-neon-high", "gemini-4-neon-medium"),
            ("deepseek/deepseek-v4.1-flash-1214", "deepseek/deepseek-v4.1-flash-1214"),
            ("opus", "claude-opus-5-6"), (None, "claude-opus-5-6"), ("claude-opus-5-6", None),
        ):
            with self.subTest(asked=asked, ran=ran):
                self.assertIsNone(problem(asked, ran))

    def test_another_model_is_named(self):
        for asked, ran in (
            ("claude-opus-5-6", "claude-haiku-5-5"), ("claude-opus-5-6", "claude-opus-5-5"),
            ("claude-opus-5", "claude-opus-5-6"), ("deepseek/deepseek-v4.1-flash-1214", "deepseek/deepseek-v4.1-flash-1017"),
            ("gemini-4-neon-high", "gemini-4-hydrogen-high"),
        ):
            with self.subTest(asked=asked, ran=ran):
                self.assertIn(f"{ran} runs, but the start asked for {asked}", problem(asked, ran))

    def test_only_the_workers_own_model_counts(self):
        def said(model, parent=None):
            return {"type": "assistant", "parent_tool_use_id": parent, "message": {"model": model}}

        self.assertEqual(reported(said("claude-opus-5-6")), "claude-opus-5-6")
        self.assertEqual(reported({"type": "system", "subtype": "init", "model": "claude-opus-5-6"}), "claude-opus-5-6")
        self.assertEqual(reported({"event": "init", "init": {"model": "gemini-4-neon-high"}}), "gemini-4-neon-high")
        for event in (said("claude-haiku-5-5", parent="toolu_1"), said("<synthetic>"), said(None), said(""), {"type": "assistant"},
                      {"type": "assistant", "message": "text"}, {"event": "init", "init": None}, {"type": "result"}, {}):
            with self.subTest(event=event):
                self.assertIsNone(reported(event))


class Jobs(TempHome):
    def run_job(self, model):
        prompt = self.root / "task.md"
        prompt.write_text("x", encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["run", "--watch", "--runtime", "claude", "--model", model, "--access", "read",
                      "--cwd", str(self.project), "--prompt-file", str(prompt)])
        job = jobs.list_jobs()[0]["job_id"]
        self.assertEqual(jobs.wait_for(job, 20)["state"], "done")
        return out.getvalue(), jobs.read_status(job).get("warnings") or [], render(snapshot(job))

    def test_watcher_job_and_peek_say_it_once(self):
        with patch.dict(os.environ, {"FAKE_CLAUDE_MODEL": "claude-haiku-5-5"}):
            for text in self.run_job("claude-opus-5-6"):
                text = "\n".join(text) if isinstance(text, list) else text
                self.assertEqual(text.count("WRONG MODEL: claude-haiku-5-5 runs"), 1, text)

    def test_a_watch_returns_at_once_and_only_the_first_time(self):
        with patch.dict(os.environ, {"FAKE_CLAUDE_MODEL": "claude-haiku-5-5", "FAKE_CLAUDE_DELAY": "6"}):
            job = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), model="claude-opus-5-6")["job_id"]
            first, second = io.StringIO(), io.StringIO()
            self.assertEqual(watch(job, out=first), 0)
            self.assertIn("STILL RUNNING", first.getvalue())
            self.assertIn(f"csa cancel {job}", first.getvalue())
            watch(job, out=second)
            self.assertIn("DONE", second.getvalue())
            self.assertEqual(second.getvalue().count("WRONG MODEL"), 1)

    def test_the_right_model_says_nothing(self):
        for text in self.run_job("claude-opus-5-6"):
            self.assertNotIn("WRONG MODEL", "\n".join(text) if isinstance(text, list) else text)


if __name__ == "__main__":
    unittest.main()
