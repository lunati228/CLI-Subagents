"""Relays of DeepSeek workers get neutral progress built from tool events, never the worker's own words.

Job 20261201-144755-13b5ec (paid DeepSeek in Claude Code, 2026-12-01): its relay copied the block below
and was refused with [reasoning_extraction]. Every progress line names the worker model in the third person.
"""

import io
import json
import os
import sys
import unittest
from pathlib import Path

from helpers import TempHome
from cli_subagents import jobs, messages
from cli_subagents.config import load_config
from cli_subagents.follow import (IDENTITY_SHOWN, MESSAGES_END_RULE, MESSAGES_RULE, STATUS_COPY_LINE, TITLE_PREFIX,
                                  follow, model_name, test_summary)

# The refused block, message by message.
REFUSED = [
    "The classifier denied the redirect. Let me run C's bench without a shell redirect and write the output myself.",
    "The classifier is blocking `--out` to a shared path. Let me check what exactly is being denied and retry.",
    'The classifier flags the C bench as "Modify Shared Resources". Let me try giving it its own dedicated database.',
]
WORDS = ("classifier", "Let me", "redirect", "Shared Resources", "dedicated database")


def text(value):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": value}]}}


def tool(call_id, name, **data):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": name, "input": data}]}}


def result(call_id, content, error=False):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "content": content,
                                                     "is_error": error}]}}


def refused_job_events(project):
    return [
        text(REFUSED[0]),
        tool("t1", "Bash", command="python bench/c_bench.py > bench/out.txt", description="Run C's bench"),
        result("t1", "Exit code 1\nPermission denied by the classifier", error=True),
        text(REFUSED[1]),
        tool("t2", "Edit", file_path=str(project / "src" / "bench.py"), old_string="a", new_string="b"),
        result("t2", "ok"),
        tool("t3", "Read", file_path=str(project / "README.md")),
        tool("t4", "Agent", description="Let me ask a helper about the classifier", prompt="Let me think"),
        text(REFUSED[2]),
        tool("t5", "Bash", command="python -m unittest discover -s tests", description="Let me run the tests"),
        result("t5", "Exit code 1\n....\n----------------------------------------------------------------------\n"
                     "Ran 4492 tests in 300.1s\n\nFAILED (failures=1)", error=True),
    ]


class NeutralRelayTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        os.environ["CLI_SUBAGENTS_OPENCODE_COMMAND"] = json.dumps(
            [sys.executable, str(Path(__file__).with_name("fake_opencode.py"))])
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)

    def make_job(self, records, model="deepseek/deepseek-v4.1-flash-1017", runtime="claude"):
        job = jobs.create_job(runtime=runtime, prompt="task", cwd=str(self.project), model=model, start=False)["job_id"]
        (jobs.job_dir(job) / IDENTITY_SHOWN).write_text("", encoding="utf-8")
        with (jobs.job_dir(job) / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(event) + "\n" for event in records))
        jobs.update_status(job, state="running")
        return job

    def watch(self, job, start=None):
        out = io.StringIO()
        follow(job, start=start, max_wait=540, out=out, window=1)
        return out.getvalue().splitlines()

    def block(self, lines):
        if MESSAGES_RULE not in lines:
            return None
        return lines[lines.index(MESSAGES_RULE) + 1:lines.index(MESSAGES_END_RULE)]

    def title(self, lines):
        [line] = [line for line in lines if line.startswith(TITLE_PREFIX)]
        return line[len(TITLE_PREFIX):]

    def test_a_deepseek_relay_gets_none_of_the_workers_words(self):
        job = self.make_job(refused_job_events(self.project))
        lines = self.watch(job)
        output = "\n".join(lines)
        for word in WORDS:
            self.assertNotIn(word, output)
        self.assertEqual(self.block(lines), [
            "| DeepSeek took 5 steps since the last update (5 so far).",
            "| DeepSeek ran the test suite (python -m unittest discover -s tests) (exit 1).",
            "| DeepSeek's tests: 4492 run, 1 failed.",
            "| DeepSeek ran python bench/c_bench.py > bench/out.txt (exit 1).",
            "| DeepSeek edited src/bench.py.",
            "| DeepSeek read 1 file.",
            "| DeepSeek used Agent.",
        ])
        self.assertEqual(self.title(lines), "DeepSeek: running tests")
        self.assertIn(STATUS_COPY_LINE, lines)

    def test_the_title_follows_the_latest_tool_step(self):
        job = self.make_job([text(REFUSED[2]), tool("t1", "Edit", file_path=str(self.project / "src" / "foo.ts"))])
        lines = self.watch(job)
        self.assertEqual(self.title(lines), "DeepSeek: editing src/foo.ts")
        quiet = self.make_job([text(REFUSED[0])])
        lines = self.watch(quiet)
        self.assertIsNone(self.block(lines))
        self.assertEqual(self.title(lines), "DeepSeek: working")

    def test_a_continued_call_counts_on_and_reports_only_new_steps(self):
        job = self.make_job(refused_job_events(self.project))
        first = self.watch(job)
        offset = int(next(line for line in first if line.startswith("csa follow ")).split("--from ")[1].split()[0])
        with (jobs.job_dir(job) / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(text("Let me grep.")) + "\n" + json.dumps(tool("t6", "Grep", pattern="TODO")) + "\n")
        self.assertEqual(self.block(self.watch(job, start=offset)), [
            "| DeepSeek took 1 step since the last update (6 so far).", "| DeepSeek ran 1 search (latest: TODO)."])

    def test_the_result_stays_and_notes_follow_it(self):
        job = self.make_job(refused_job_events(self.project))
        messages.post_from_worker(job, "Let me note: the bench needs its own database.")
        lines = self.watch(job)
        self.assertNotIn("Let me note", "\n".join(lines))
        self.assertIn("| DeepSeek sent a note for the main session; it comes with the result.", self.block(lines))
        jobs.write_text(jobs.job_dir(job) / "result.md", "Bench fixed.\nAll tests pass.")
        jobs.update_status(job, state="done", outcome="success")
        end = self.watch(job, start=(jobs.job_dir(job) / "events.jsonl").stat().st_size)
        self.assertEqual(end[end.index("===== RESULT =====") + 1:end.index("===== END RESULT =====")], [
            "| Bench fixed.", "| All tests pass.", "| ", "| Notes DeepSeek sent during the run:", "| ",
            "| Let me note: the bench needs its own database."])
        self.assertTrue(end[-1].startswith("[csa] DONE"))

    def test_opencode_deepseek_is_neutral_too(self):
        events = [
            {"type": "text", "part": {"text": REFUSED[1]}},
            {"type": "tool_use", "part": {"id": "p1", "tool": "bash", "state": {
                "status": "completed", "input": {"command": "npm test", "description": "Let me run tests"},
                "output": "Tests:       1 failed, 41 passed, 42 total", "metadata": {"exit": 1}}}},
        ]
        job = self.make_job(events, model="opencode/deepseek-v4.1-flash-free", runtime="opencode")
        lines = self.watch(job)
        self.assertNotIn("Let me", "\n".join(lines))
        self.assertEqual(self.block(lines), [
            "| DeepSeek took 1 step since the last update (1 so far).",
            "| DeepSeek ran the test suite (npm test) (exit 1).",
            "| DeepSeek's tests: 41 passed, 1 failed."])
        self.assertEqual(self.title(lines), "DeepSeek: running tests")

    def test_other_workers_keep_their_messages_under_an_attribution_line(self):
        job = self.make_job([text("Found the date bug in parser.py."), tool("t1", "Bash", command="x")],
                            model="claude-opus-5-5")
        lines = self.watch(job)
        self.assertEqual(self.block(lines), ["| Opus (worker) reports:", "| Found the date bug in parser.py."])
        self.assertEqual(self.title(lines), "Opus: Found the date bug in parser.py.")

    def test_the_setting(self):
        events = refused_job_events(self.project)
        for value, neutral_deepseek, neutral_opus in (("auto", True, False), ("always", False, False),
                                                      ("never", True, True)):
            with self.subTest(value=value):
                self.write_config(extra=f'\n[relay]\nworker_text = "{value}"')
                self.assertEqual(load_config().relay_worker_text, value)
                for model, neutral in (("deepseek/deepseek-v4.1-flash-1017", neutral_deepseek),
                                       ("claude-opus-5-5", neutral_opus)):
                    output = "\n".join(self.watch(self.make_job(events, model=model)))
                    self.assertEqual("classifier" not in output, neutral, (value, model))
                    self.assertEqual("(worker) reports:" not in output, neutral, (value, model))
        self.write_config(extra='\n[relay]\nworker_text = "sometimes"')
        with self.assertRaises(ValueError):
            load_config()

    def test_without_window_the_terminal_view_is_unchanged(self):
        job = self.make_job(refused_job_events(self.project))
        out = io.StringIO()
        follow(job, start=None, max_wait=0, out=out)
        self.assertIn("| says: " + REFUSED[0], out.getvalue().splitlines())


class ModelNameTests(unittest.TestCase):
    def test_friendly_names(self):
        for model, name in (("deepseek/deepseek-v4.1-flash-1017", "DeepSeek"), ("opencode/deepseek-v4.1-flash-free", "DeepSeek"),
                            ("gpt-6.2-sol", "Codex"), ("gpt-6.2-luna", "Codex"), ("gemini-4-neon-xhigh", "Neon"),
                            ("claude-opus-5-5", "Opus"), ("haiku", "Haiku"), ("claude-sonnet-5-5", "Sonnet"),
                            ("fable", "Fable"), ("gemini-4-hydrogen", "gemini-4-hydrogen")):
            self.assertEqual(model_name(model), name)
        self.assertEqual(model_name(None, "codex"), "Codex")
        self.assertEqual(model_name(None, "claude"), "Claude Code")

    def test_test_counts(self):
        self.assertEqual(test_summary("== 1 failed, 4491 passed in 9.1s =="), "4491 passed, 1 failed")
        self.assertEqual(test_summary("Ran 5 tests in 0.1s\n\nOK"), "5 run, OK")
        self.assertEqual(test_summary("Passed!  - Failed:     0, Passed:    12, Skipped:     0"),
                         "12 passed, 0 failed, 0 skipped")
        self.assertIsNone(test_summary("Let me look at 3 files"))


if __name__ == "__main__":
    unittest.main()
