"""An explicitly pinned request survives all continuation paths without lifting a limit."""

import contextlib
import io
import json
import os
import sys
import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from test_antigravity import AgyHome
from cli_subagents import cli, jobs, ran_model, tools
from cli_subagents.runner import Runner


class EffortEvidence(unittest.TestCase):
    @prop(cases=80)
    def test_only_the_workers_report_can_confirm_effort(self, g):
        levels = ["low", "medium", "high"]
        expected = g.choice(levels)
        report = ran_model.ModelReport("gemini-4-neon-" + expected, requested_effort=expected)
        mismatch = False
        for _ in range(g.integer(1, 5)):
            ran = g.choice(levels)
            event = {"event": "init", "init": {"model": "gemini-4-neon-" + ran}}
            report.observe({**event, "parent_tool_use_id": "nested"})
            report.observe(event)
            mismatch |= ran != expected
            fields = report.fields()
            self.assertEqual(fields["model_check"], "match")
            self.assertEqual(fields["worker_effort"], ran)
            self.assertEqual(fields["effort_check"], "mismatch" if mismatch else "match")

    def test_missing_evidence(self):
        report = ran_model.ModelReport("claude-opus-5-6", requested_effort="high")
        report.observe({"type": "system", "subtype": "init", "model": report.requested})
        self.assertEqual(report.fields()["effort_check"], "unverified")


class StrictPins(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        self.request = dict(runtime="claude", cwd=str(self.project), prompt="test",
                            account="a1", model="claude-opus-5-6", effort="high", access="read")

    def test_cli_pin_survives_mcp_resume_limit(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["start", "test", "--account", "a1", "--strict-pins", "--access", "read",
                                       "--cwd", str(self.project), "--model", "claude-opus-5-6", "--effort", "high"]), 0)
        first = json.loads(out.getvalue())["job_id"]
        self.assertEqual(jobs.wait_for(first, 20)["outcome"], "success")
        with patch.dict(os.environ, {"FAKE_CLAUDE_LIMITED": "a1"}):
            second = tools.call("subagent_resume", {"job_id": first})["new_job"]["job_id"]
            status = jobs.wait_for(second, 20)
        self.assertEqual(status["outcome"], "usage_limit", status)
        self.assertEqual([a["account"] for a in status["attempts"]], ["a1"])

    def test_mcp_pin_refuses_switch_before_pausing_or_resuming(self):
        first = tools.call("subagent_start", {**self.request, "strict_pins": True})["job_id"]
        with self.assertRaisesRegex(ValueError, "pinned"):
            tools.continue_job(first, "change", account="a2")
        self.assertEqual(jobs.wait_for(first, 20)["outcome"], "success")
        for changed in ({"account": "a2"}, {"effort": "medium"}, {"model": "another-2"}):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "pinned"):
                jobs.create_job(runtime="claude", cwd=str(self.project), prompt="more", resume_job=first,
                                access="read", **changed)
        second = jobs.create_job(runtime="claude", cwd=str(self.project), prompt="more", resume_job=first,
                                 access="read")["job_id"]
        self.assertEqual(jobs.wait_for(second, 20)["outcome"], "success")
        spec = jobs.read_spec(second)
        self.assertTrue(spec.strict_pins)
        self.assertEqual((spec.account, spec.model, spec.effort), ("a1", "claude-opus-5-6", "high"))

    def test_wrong_report_stops_worker_and_withholds_its_answer(self):
        with patch.dict(os.environ, {"FAKE_CLAUDE_MODEL": "claude-haiku-5-5"}):
            job = jobs.create_job(**self.request, strict_pins=True)["job_id"]
            status = jobs.wait_for(job, 20)
        self.assertEqual((status["model_check"], status["outcome"]), ("mismatch", "error"))
        self.assertFalse(jobs.read_result(job).get("result"))

    def test_account_cap_refuses_a_strict_job_before_launch(self):
        config = self.home / "config.toml"
        config.write_text(config.read_text(encoding="utf-8").replace('name = "a1"', 'name = "a1"\nmax_effort = "low"'),
                          encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "pinned"):
            jobs.create_job(**self.request, strict_pins=True)
        self.assertFalse(self.records())

    def test_nested_request_keeps_strict_behavior_on_its_own_choices(self):
        config = self.home / "config.toml"
        config.write_text("max_depth = 2\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
        parent = jobs.create_job(**self.request, strict_pins=True, start=False)["job_id"]
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent}):
            job = jobs.create_job(**{**self.request, "account": "a2"}, start=False)["job_id"]
        spec = jobs.read_spec(job)
        self.assertTrue(spec.strict_pins)
        self.assertEqual(spec.account, "a2")

    def test_strict_model_without_account_still_rotates(self):
        with patch.dict(os.environ, {"FAKE_CLAUDE_LIMITED": "a1"}):
            job = jobs.create_job(**{**self.request, "account": None}, strict_pins=True)["job_id"]
            status = jobs.wait_for(job, 20)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual([a["account"] for a in status["attempts"]], ["a1", "a2"])
        self.assertEqual([a["effective_effort"] for a in status["attempts"]], ["high", "high"])

    def test_capacity_retry_preserves_codex_request_without_claiming_confirmation(self):
        codex = self.root / "codex"
        codex.mkdir()
        (self.home / "config.toml").write_text(
            '[codex]\nprimary = ' + json.dumps(str(codex)) + '\n[[codex.accounts]]\nname = "a1"\nhome = '
            + json.dumps(str(self.root / "a1")), encoding="utf-8")
        job = jobs.create_job(runtime="codex", account="a1", prompt="retry", cwd=str(self.project),
                              model="gpt-6-luna", effort="high", access="read", strict_pins=True, start=False)
        runner = Runner(job["job_id"])
        with patch.dict(os.environ, {"FAKE_CODEX_SCENARIO": "capacity", "FAKE_CODEX_CAPACITY_FAILURES": "1"}), \
                patch.object(runner, "_wait_for_capacity", return_value=None):
            self.assertEqual(runner.run(), 0)
        status = jobs.read_status(runner.job_id)
        self.assertEqual([(a["account"], a["effective_model"], a["effective_effort"]) for a in status["attempts"]],
                         [("a1", "gpt-6-luna", "high")] * 2)
        self.assertEqual((status["model_check"], status["effort_check"]), ("unverified", "unverified"))


class AntigravityPins(AgyHome):
    def test_conflicting_model_and_effort_never_launch(self):
        self.write_agy_config()
        with self.assertRaisesRegex(ValueError, "pinned effort"):
            jobs.create_job(runtime="antigravity", prompt="test", cwd=str(self.project), strict_pins=True,
                            model="gemini-4-neon-high", effort="medium", access="read", start=False)

    def test_effort_mismatch_is_separate_from_model_match(self):
        self.write_agy_config()
        script = self.root / "report.py"
        events = [{"event": "init", "conversation_id": "test", "init": {"model": "gemini-4-neon-medium"}},
                  {"event": "result", "result": {"status": "SUCCESS", "response": "wrong effort"}}]
        script.write_text("".join(f"print({json.dumps(event)!r})\n" for event in events), encoding="utf-8")
        command = json.dumps([sys.executable, str(script)])
        with patch.dict(os.environ, {"CLI_SUBAGENTS_AGY_COMMAND": command}):
            status = self.run_job(model="gemini-4-neon-high", strict_pins=True, access="read")
        result = tools.call("subagent_result", {"job_id": status["job_id"]})
        self.assertEqual(result["outcome"], "error", result)
        self.assertEqual((result["model_check"], result["effort_check"]), ("match", "mismatch"))
        self.assertEqual((result["requested_effort"], result["worker_effort"]), ("high", "medium"))
        self.assertFalse(result["result"])
