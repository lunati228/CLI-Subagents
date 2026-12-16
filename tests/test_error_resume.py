"""OpenCode jobs that lose the connection resume; other errors still end the job."""

import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

from cli_subagents import jobs
from cli_subagents.config import load_config, save_config
from cli_subagents.runner import Runner
from cli_subagents.runtimes.opencode import OpenCodeParser
from test_opencode import OpenCodeHome

CANCELLED = "Cancelled a request for input this run cannot answer: Web Search"


class ClassificationTests(unittest.TestCase):
    def finish(self, *events, stderr=""):
        parser = OpenCodeParser()
        for event in events:
            parser.feed(event)
        return parser.finish(1, stderr)

    def error(self, kind, message, stderr=""):
        return self.finish({"type": "error", "error": {"type": kind, "message": message}}, stderr=stderr)

    def test_connection_and_server_errors_are_interruptions(self):
        for kind, message, reason in (
            ("provider.transport", "ECONNREFUSED: Unable to connect. Is the computer able to access the url?", "connection lost"),
            ("unknown", "Transport: EACCES: Unable to connect. Is the computer able to access the url?", "connection lost"),
            ("unknown", "Transport: ECONNRESET: The socket connection was closed unexpectedly.", "connection lost"),
            ("provider.timeout", "The provider did not answer", "provider timed out"),
            ("provider.internal", "Internal server error", "provider server error"),
        ):
            with self.subTest(message=message):
                result = self.error(kind, message)
                self.assertEqual((result.outcome, result.interruption), ("error", reason))

    def test_other_errors_are_not(self):
        for kind, message in (
            ("provider.auth", "Invalid API key"),
            ("provider.no-route", "Model unavailable: opencode/gone"),
            ("provider.invalid-request", "Bad tool schema"),
            ("unknown", "Failed to execute statement"),
            ("unknown", "The test printed ECONNREFUSED: Unable to connect"),
        ):
            with self.subTest(message=message):
                self.assertEqual(self.error(kind, message).interruption, "")
        self.assertEqual(self.finish(stderr="ECONNRESET: socket closed").interruption, "")

    def test_finished_answer_survives_a_cancelled_form(self):
        text = {"type": "text", "part": {"id": "t", "text": "the answer"}}
        stop = {"type": "step_finish", "part": {"id": "f", "reason": "stop"}}
        form = {"type": "error", "error": {"type": "unknown", "message": CANCELLED}}
        done = self.finish({"type": "step_start"}, text, stop, form)
        self.assertEqual((done.outcome, done.text), ("success", "the answer"))
        self.assertIn("Web Search", done.message)
        # Text reconciled after the step's end counts too.
        self.assertEqual(self.finish({"type": "step_start"}, stop, text, form).outcome, "success")
        # Cut off before the answer, or with a second error: still a failure.
        calls = {"type": "step_finish", "part": {"id": "f", "reason": "tool-calls"}}
        self.assertEqual(self.finish({"type": "step_start"}, text, calls, form).outcome, "error")
        self.assertEqual(self.finish({"type": "step_start"}, text, stop, {"type": "step_start"}, form).outcome, "error")
        other = {"type": "error", "error": {"type": "unknown", "message": "Failed to execute statement"}}
        self.assertEqual(self.finish({"type": "step_start"}, text, stop, other, form).outcome, "error")

    def test_error_hidden_behind_a_cancelled_form_is_judged(self):
        form = {"type": "error", "error": {"type": "unknown", "message": CANCELLED}}
        calls = {"type": "step_finish", "part": {"id": "f", "reason": "tool-calls"}}
        start = {"type": "step_start"}

        def retry(kind, message):
            return {"type": "retry", "attempt": 1, "error": {"type": kind, "message": message}}

        refused = retry("provider.transport", "ECONNREFUSED: Unable to connect. Is the computer able to access the url?")
        result = self.finish(start, calls, start, refused, refused, form)
        self.assertEqual((result.outcome, result.interruption), ("error", "connection lost"))
        self.assertIn("ECONNREFUSED", result.message)
        self.assertNotIn("Web Search", result.message)
        limit = self.finish(start, calls, start, retry("provider.free-limit", "Free usage limit reached"), form)
        self.assertEqual(limit.outcome, "usage_limit")
        auth = self.finish(start, retry("provider.auth", "Invalid API key"), form)
        self.assertEqual((auth.outcome, auth.interruption), ("auth", ""))
        # A retry that got through says nothing about the end; the real error is unknown then.
        text = {"type": "text", "part": {"id": "t", "text": "working on it"}}
        for events in ((start, refused, text, calls, start, form), (start, calls, form)):
            result = self.finish(*events)
            self.assertEqual((result.outcome, result.interruption),
                             ("error", "stopped by an error OpenCode did not report"))
        # A finished answer stays a success whatever was retried before it.
        stop = {"type": "step_finish", "part": {"id": "s", "reason": "stop"}}
        self.assertEqual(self.finish(start, refused, text, stop, form).outcome, "success")


class ResumeTests(OpenCodeHome):
    def setUp(self):
        super().setUp()
        self.marker = self.root / "exit-switched"
        self.calls = self.root / "hook-calls.jsonl"
        os.environ.update(FAKE_OPENCODE_SCENARIO="transport", FAKE_OPENCODE_FAIL_UNTIL=str(self.marker))

    def configure(self, *, for_errors=True, exit_code=0, switch=True, hook=True):
        script = self.root / "hook.py"
        script.write_text(
            "import json, os, sys\nfrom pathlib import Path\n"
            f"Path({str(self.calls)!r}).open('a').write(json.dumps(os.environ.get('CSA_LIMIT_KIND')) + '\\n')\n"
            + (f"Path({str(self.marker)!r}).write_text('ok')\n" if switch else "")
            + f"print('new exit')\nsys.exit({exit_code})\n", encoding="utf-8")
        config = load_config()
        runtime = config.runtime("opencode")
        runtime.on_limit = f'"{sys.executable}" "{script}"' if hook else None
        runtime.on_limit_for_errors = for_errors
        save_config(config)
        self.assertEqual(load_config().runtime("opencode").on_limit_for_errors, for_errors)

    def run_job(self):
        record = jobs.create_job(runtime="opencode", prompt="task", cwd=str(self.project), access="read", start=False)
        runner = Runner(record["job_id"])
        self.waits = []
        with patch.object(runner, "_wait_for_capacity", side_effect=lambda until: self.waits.append(round(until - time.time()))):
            runner.run()
        return jobs.read_status(runner.job_id)

    def hook_calls(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def test_connection_error_switches_and_resumes_the_same_conversation(self):
        self.configure()
        status = self.run_job()
        self.assertEqual(status["outcome"], "success", status.get("message"))
        self.assertEqual((len(status["attempts"]), self.hook_calls(), self.waits), (2, ["error"], []))
        self.assertIn("-s", self.records()[1]["argv"])
        [warning] = [w for w in status["warnings"] if "on_limit succeeded" in w]
        self.assertIn("connection lost; on_limit succeeded, resuming (exit 0: new exit)", warning)
        self.assertIn("ECONNREFUSED", warning)

    def test_failed_hook_falls_back_to_timed_retries(self):
        self.configure(exit_code=3, switch=False)
        status = self.run_job()
        self.assertEqual((status["outcome"], self.waits), ("error", [30, 60, 120]))
        self.assertIn("connection lost after 3 retries", status["message"])
        self.assertTrue(any("exit code 3" in w for w in status["warnings"]), status["warnings"])

    def test_without_the_setting_only_timed_retries_run(self):
        self.configure(for_errors=False)
        status = self.run_job()
        self.assertEqual((status["outcome"], self.hook_calls(), self.waits), ("error", [], [30, 60, 120]))

    def test_hook_resumes_are_capped(self):
        self.configure(switch=False)
        status = self.run_job()
        self.assertEqual((status["outcome"], len(self.hook_calls()), self.waits), ("error", 3, [30, 60, 120]))

    def test_other_errors_end_at_once(self):
        self.configure()
        for scenario in ("auth", "plugin_missing", "bad_variant"):
            with self.subTest(scenario=scenario):
                os.environ["FAKE_OPENCODE_SCENARIO"] = scenario
                status = self.run_job()
                self.assertEqual((len(status["attempts"]), self.hook_calls(), self.waits), (1, [], []))
                self.assertNotEqual(status["outcome"], "success")

    def test_hidden_error_switches_and_resumes(self):
        os.environ["FAKE_OPENCODE_SCENARIO"] = "hidden_transport"
        for shown, reason in (("1", "connection lost"), ("0", "stopped by an error OpenCode did not report")):
            with self.subTest(reason=reason):
                self.marker.unlink(missing_ok=True)
                self.calls.unlink(missing_ok=True)
                os.environ["FAKE_OPENCODE_SHOW_RETRY"] = shown
                self.configure()
                status = self.run_job()
                self.assertEqual((status["outcome"], len(status["attempts"]), self.hook_calls()), ("success", 2, ["error"]))
                self.assertTrue(any(f"{reason}; on_limit succeeded" in w for w in status["warnings"]), status["warnings"])

    def test_cancelled_form_after_the_answer_is_a_success(self):
        os.environ["FAKE_OPENCODE_SCENARIO"] = "cancelled_input"
        self.configure()
        status = self.run_job()
        self.assertEqual((status["outcome"], len(status["attempts"]), self.hook_calls()), ("success", 1, []))


if __name__ == "__main__":
    unittest.main()
