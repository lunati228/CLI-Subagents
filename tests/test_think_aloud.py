"""DeepSeek workers think out loud in their messages and get a status note at launch.

Claude and Codex workers are unchanged.
"""

import json
import os
from pathlib import Path
import sys
import unittest

from helpers import TempHome
from cli_subagents import jobs
from cli_subagents.follow import STATUS_MESSAGE_CHARS, status_text
from cli_subagents.runtimes.base import STATUS_NOTE, JobSpec, thinks_aloud
from cli_subagents.runtimes.opencode import OpenCodeRuntime
from cli_subagents.config import RuntimeConfig

DEEPSEEK = "deepseek/deepseek-v4.1-flash-1017"


class ThinksAloudTests(unittest.TestCase):
    def test_deepseek_models_paid_and_free_think_aloud(self):
        for model in (DEEPSEEK, "opencode/deepseek-v4.1-flash-free", "DeepSeek-V4"):
            self.assertTrue(thinks_aloud(model), model)
        for model in (None, "", "claude-opus-5-5", "gpt-6.2-sol", "gemini-4-hydrogen-high"):
            self.assertFalse(thinks_aloud(model), model)

    def test_status_text_collapses_a_repetition_loop(self):
        loop = "Round 4. Waiting for the run.\n\n" + "Let me check.\n\nI'll check.\n\nLet me check the run status.\n\n" * 500
        self.assertEqual(status_text(loop), "Round 4. Waiting for the run.\n\nLet me check the run status.")

    def test_status_text_drops_bare_filler_and_repeats_but_keeps_real_status(self):
        self.assertEqual(status_text("Let me check."), "")
        self.assertEqual(status_text("Hmm, wait."), "")
        text = "Found the bug in parser.py.\nFound the bug in parser.py.\nNow running the date tests to confirm the fix."
        self.assertEqual(status_text(text), "Found the bug in parser.py.\nNow running the date tests to confirm the fix.")

    def test_status_text_is_capped(self):
        text = status_text("word " * 1000)
        self.assertEqual(len(text), STATUS_MESSAGE_CHARS)
        self.assertTrue(text.endswith("..."))


class ClaudeLaunchTests(TempHome):
    def run_job(self, model):
        self.write_config(accounts=("a1",))
        job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), model=model)
        status = jobs.wait_for(job["job_id"], 60)
        self.assertEqual(status["state"], "done", status)
        argv = self.records()[-1]["argv"]
        note = argv[argv.index("--append-system-prompt") + 1]
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))
        return note, settings

    def test_a_deepseek_worker_gets_the_status_note_and_no_output_style(self):
        (self.primary / "settings.json").write_text(json.dumps({"outputStyle": "Explanatory"}), encoding="utf-8")
        note, settings = self.run_job(DEEPSEEK)
        self.assertIn(STATUS_NOTE, note)
        self.assertEqual(settings["outputStyle"], "default")

    def test_a_claude_worker_keeps_the_users_output_style_and_no_status_note(self):
        (self.primary / "settings.json").write_text(json.dumps({"outputStyle": "Explanatory"}), encoding="utf-8")
        note, settings = self.run_job("claude-opus-5-5")
        self.assertNotIn(STATUS_NOTE, note)
        self.assertEqual(settings.get("outputStyle"), "Explanatory")


class OpenCodeLaunchTests(TempHome):
    def setUp(self):
        super().setUp()
        for name in list(os.environ):
            if name.startswith(("OPENCODE_", "FAKE_OPENCODE_")):
                os.environ.pop(name)
        os.environ["CLI_SUBAGENTS_OPENCODE_COMMAND"] = json.dumps(
            [sys.executable, str(Path(__file__).with_name("fake_opencode.py"))])
        for name in ("DATA", "CONFIG", "STATE", "CACHE"):
            os.environ[f"XDG_{name}_HOME"] = str(self.root / name.lower())
        self.config = RuntimeConfig(runtime="opencode", primary=self.root / "config" / "opencode")

    def note(self, model):
        spec = JobSpec(job_id="test-think-aloud", runtime="opencode", prompt="task", cwd=str(self.project), model=model)
        launch = OpenCodeRuntime().launch(self.config, self.config.primary_account(), spec, "task", {})
        return launch.stdin.split("]\n\n", 1)[0]

    def test_only_a_deepseek_worker_gets_the_status_note(self):
        self.assertIn(STATUS_NOTE, self.note("opencode/deepseek-v4.1-flash-free"))
        self.assertNotIn(STATUS_NOTE, self.note("opencode/some-other-model"))


if __name__ == "__main__":
    unittest.main()
