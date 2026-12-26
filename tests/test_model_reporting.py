"""Model evidence across runner, peek, watcher and MCP. No live CLI calls."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import cli, jobs, messages, ran_model, tools, watch

ASKED = "claude-opus-5-6"
OTHER = "claude-haiku-5-5"
INIT = {"type": "system", "subtype": "init", "model": ASKED}
ANSWER = {"type": "assistant", "message": {"model": OTHER, "content": []}}
PARTIAL = {"type": "stream_event", "event": {"type": "message_start", "message": {"model": OTHER}}}


class ModelReporting(TempHome):
    def test_synchronous_cli_exit_code_and_json(self):
        argv = [sys.executable, "-m", "cli_subagents", "run", "--runtime", "claude",
                "--model", ASKED, "--access", "read", "--cwd", str(self.project), "example"]
        for model, code, check in ((OTHER, 1, "mismatch"), (ASKED, 0, "match")):
            with self.subTest(model=model), patch.dict(os.environ, {"FAKE_CLAUDE_MODEL": model}):
                result = subprocess.run(argv, capture_output=True, encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, code, result.stdout)
                summary = json.loads(result.stderr.split("\n", 1)[1])
                self.assertEqual(summary["model_check"], check)
                self.assertEqual("done on" in result.stdout, code == 0)

    def csa(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(list(args))
        return code, out.getvalue()

    def run_events(self, *events):
        # A short process may have exited before the watcher's first poll.
        end = {"type": "result", "subtype": "success", "is_error": False, "result": "worker output"}
        script = self.root / "fake.py"
        script.write_text("import sys\nsys.stdin.read()\n" +
                          "".join(f"print({json.dumps(event)!r})\n" for event in (*events, end)), encoding="utf-8")
        command = json.dumps([sys.executable, str(script)])
        with patch.dict(os.environ, {"CLI_SUBAGENTS_CLAUDE_COMMAND": command}):
            job = jobs.create_job(runtime="claude", cwd=str(self.project), model=ASKED, prompt="x")["job_id"]
            self.assertEqual(jobs.wait_for(job, 20)["outcome"], "success")
        return job

    def test_answer_disagrees_with_init(self):
        job = self.run_events(INIT, ANSWER)
        for verb in ("status", "result"):
            data = json.loads(self.csa(verb, job)[1])
            self.assertEqual(data["worker"]["model"], OTHER)
            self.assertEqual((data["requested_model"], data["model_check"]), (ASKED, "mismatch"))
        data = json.loads(self.csa("peek", job, "--json")[1])
        self.assertEqual((data["model"], data["worker_model"], data["model_check"]), (ASKED, OTHER, "mismatch"))
        self.assertIn("WRONG MODEL", self.csa("peek", job)[1])
        self.assertNotIn("read the result", data["verdict"])

    def test_partial_mismatch_survives_a_later_match_and_follow_reattachment(self):
        job = self.run_events(INIT, PARTIAL, {"type": "assistant", "message": {"model": ASKED}})
        result = tools.call("subagent_wait", {"job_ids": [job]})["finished"][0]
        self.assertEqual(result["model_check"], "mismatch")
        self.assertIn(OTHER, " ".join(result["warnings"]))
        self.assertIn("WRONG MODEL", self.csa("peek", job)[1])
        offset = (jobs.job_dir(job) / "events.jsonl").stat().st_size
        for args in (("watch", job), ("follow", job, "--from", str(offset))):
            code, text = self.csa(*args)
            self.assertNotEqual(code, 0, text)
            self.assertIn("WRONG MODEL", text)
            self.assertNotIn("DONE · success", text)
            self.assertNotIn("Follow up in the same conversation", text)

    def test_no_model_reported(self):
        fake = [sys.executable, str(Path(__file__).with_name("fake_opencode.py"))]
        self.enterContext(patch.dict(os.environ, {"CLI_SUBAGENTS_OPENCODE_COMMAND": json.dumps(fake)}))
        for runtime, asked in (("codex", "gpt-6.3-astra"), ("opencode", "opencode/example-1")):
            with self.subTest(runtime=runtime):
                job = jobs.create_job(runtime=runtime, prompt="x", cwd=str(self.project), model=asked,
                                      start=False)["job_id"]
                jobs.update_status(job, state="done", outcome="success")
                data = tools.call("subagent_status", {"job_id": job})
                self.assertEqual((data["requested_model"], data["model_check"]), (asked, "unverified"))
                self.assertIsNone(data.get("worker", {}).get("model"))
                text = self.csa("peek", job)[1]
                self.assertIn(f"requested {asked}", text)
                self.assertIn("unverified", text)

    def test_ignore_nested_and_synthetic_messages(self):
        for event in (INIT, ANSWER, PARTIAL):
            self.assertIsNone(ran_model.reported({**event, "parent_tool_use_id": "subtask"}))
        job = self.run_events(INIT, {**PARTIAL, "parent_tool_use_id": "subtask"},
                              {"type": "assistant", "message": {"model": "<synthetic>"}})
        result = tools.call("subagent_result", {"job_id": job})
        self.assertEqual((result["worker"]["model"], result["model_check"]), (ASKED, "match"))
        self.assertEqual(self.csa("watch", job)[0], 0)

    def test_exact_comparison_preserves_known_suffixes_and_an_alias_is_unknown(self):
        for requested, reported, expected in (
            (ASKED, ASKED + "0", "mismatch"),
            (ASKED + "[1m]", ASKED + "-20260101", "match"),
            ("opus[1m]", ASKED, "unverified"),
            ("gemini-4-neon-high", "gemini-4-neon-medium", "match"),
            ("gemini-4-neon-high", "gemini-4-hydrogen-high", "mismatch"),
        ):
            with self.subTest(requested=requested, reported=reported):
                report = ran_model.ModelReport(requested)
                report.observe({"event": "init", "init": {"model": reported}})
                self.assertEqual(report.fields()["model_check"], expected)

    def test_wait_wakes_once_and_watch_prioritizes_mismatch_over_question(self):
        job = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), model=ASKED,
                              start=False)["job_id"]
        jobs.update_status(job, model_check="mismatch", worker_model=OTHER,
                           warnings=[ran_model.problem(ASKED, OTHER)])
        (jobs.job_dir(job) / "events.jsonl").write_text(json.dumps(ANSWER) + "\n", encoding="utf-8")
        try:
            with patch.object(tools.time, "sleep", side_effect=AssertionError("wait missed a wrong model")):
                report = tools.call("subagent_wait", {"job_ids": [job], "timeout_seconds": 1})
            self.assertEqual(report["updates"][0]["model_check"], "mismatch")
            self.assertEqual(tools.wait_any([job], 1)["still_running"], [job])
            messages.post_from_worker(job, "which file?", kind="question")
            out = io.StringIO()
            watch.watch(job, out=out, max_wait=0)
            self.assertIn("WRONG MODEL", out.getvalue())
            self.assertTrue(messages.has_new_for_host(job))
        finally:
            jobs.update_status(job, state="done", outcome="cancelled")
