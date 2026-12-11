"""Antigravity workers that start helpers: the job tools in their own home, the depth and access
rules for their helpers, the gate letting those tools through, and nothing that names the product.

Fake agy runs the review hooks like agy does and, with FAKE_AGY_MCP_ENV, really starts the MCP
server from the worker's own mcp_config.json, without passing CLI_SUBAGENTS_* on: what the helper
tools need has to travel in the entry itself.
"""

import json
import os
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

from helpers import FAKE_CLAUDE
from test_antigravity import AgyHome

from cli_subagents import jobs
from cli_subagents.runtimes.antigravity import DELEGATE_SERVER, AntigravityRuntime
from cli_subagents.runtimes.base import JobSpec

PRODUCT = re.compile(r"cli[ _-]?subagents|\bcsa\b", re.IGNORECASE)
NOTE_END = "]\n\n"


class AgyHelperTests(AgyHome):
    def setUp(self):
        super().setUp()
        for key in ("FAKE_AGY_TOOLS", "FAKE_AGY_REVIEW", "FAKE_AGY_MCP_ENV", "FAKE_AGY_MCP_BARRIER"):
            os.environ.pop(key, None)

    def tearDown(self):
        for key in ("FAKE_AGY_TOOLS", "FAKE_AGY_REVIEW", "FAKE_AGY_MCP_ENV", "FAKE_AGY_MCP_BARRIER"):
            os.environ.pop(key, None)
        super().tearDown()

    def configure(self, max_depth=2, claude=""):
        # The agy reviewer (fake agy) answers reviews, so a reviewed call shows up as a reviewer record.
        self.write_agy_config(extra='reviewer = "agy"\nreviewer_model = "gemini-4-argon-medium"')
        path = self.home / "config.toml"
        text = path.read_text(encoding="utf-8")
        text = f"max_depth = {max_depth}\n" + text + f"[claude]\nprimary = {json.dumps(str(self.primary))}\n{claude}\n"
        path.write_text(text, encoding="utf-8")

    def tools(self, *calls):
        os.environ["FAKE_AGY_TOOLS"] = json.dumps(list(calls))

    def run_mcp(self, *calls, **env):
        """Let the fake really call the worker's MCP servers; nested runners use the fake Claude."""

        self.tools(*calls)
        os.environ["FAKE_AGY_MCP_ENV"] = json.dumps(
            {"CLI_SUBAGENTS_CLAUDE_COMMAND": json.dumps([sys.executable, str(FAKE_CLAUDE)]), **env})

    def worker_records(self):
        return [record for record in self.records() if record.get("reviewer") is False]

    def reviewer_records(self):
        return [record for record in self.records() if record.get("reviewer")]

    def answer(self, status):
        return jobs.read_result(status["job_id"])["result"].splitlines()[1:]

    def mcp_results(self, status):
        found = []
        for line in self.answer(status):
            if line.startswith("mcp "):
                name, value = line[4:].split(": ", 1)
                found.append((name, json.loads(value)))
        return found

    def servers_of(self, **kwargs):
        """The MCP servers a job's worker found in its own home (the fake answers with them)."""

        with patch.dict(os.environ, {"FAKE_AGY_MCP_BARRIER": str(self.root / "unused-barrier")}):
            status = self.run_job(**kwargs)
        self.assertEqual(status["outcome"], "success", status)
        return status, json.loads(jobs.read_result(status["job_id"])["result"])

    def note(self):
        text = self.worker_records()[-1]["argv"][-1]
        self.assertTrue(text.startswith("--print=["), text[:80])
        return text[len("--print="):text.index(NOTE_END) + len(NOTE_END)]

    def context(self, status):
        return json.loads((jobs.job_dir(status["job_id"]) / "review-context.json").read_text(encoding="utf-8"))

    def product_name(self, value):
        """The product name anywhere in `value`, test folders (which have csa in their path) left out."""

        text = json.dumps(value)
        for folder in (self.home, self.root):
            text = text.replace(json.dumps(str(folder))[1:-1], "")
        return PRODUCT.search(text)

    def call(self, tool, arguments, server=DELEGATE_SERVER):
        return {"name": "call_mcp_tool", "args": {"ServerName": server, "ToolName": tool, "Arguments": arguments}}

    # Setup ----------------------------------------------------------------

    def test_without_room_for_helpers_the_worker_gets_no_helper_tools(self):
        self.configure(max_depth=1)
        status, servers = self.servers_of(access="edit")
        self.assertFalse(jobs.read_spec(status["job_id"]).can_delegate)
        self.assertEqual(sorted(servers), ["csa-parent"])
        self.assertNotIn("subagent_start", self.note())
        self.assertEqual(self.context(status)["trusted_mcp_servers"], ["csa-parent"])

    def test_a_worker_that_may_delegate_gets_the_helper_tools_in_its_own_home(self):
        self.configure()
        status, servers = self.servers_of(access="edit")
        job = status["job_id"]
        self.assertTrue(jobs.read_spec(job).can_delegate)
        self.assertEqual(sorted(servers), ["csa-parent", DELEGATE_SERVER])
        entry = servers[DELEGATE_SERVER]
        self.assertEqual(entry["args"][-4:], ["mcp", "--host", "antigravity", "--neutral"])
        self.assertEqual(entry["env"]["CLI_SUBAGENTS_DEPTH"], "1")
        self.assertEqual(entry["env"]["CLI_SUBAGENTS_JOB_ID"], job)
        self.assertEqual(entry["env"]["CLI_SUBAGENTS_HOME"], str(self.home))
        self.assertEqual(self.context(status)["trusted_mcp_servers"], ["csa-parent", DELEGATE_SERVER])
        # The worker's temporary home was under its own job folder; the account folder never has the entry.
        self.assertEqual(Path(self.worker_records()[-1]["env"]["HOME"]).parent, jobs.job_dir(job))
        for config in (self.home / "homes").rglob("mcp_config.json"):
            self.assertNotIn(DELEGATE_SERVER, json.loads(config.read_text(encoding="utf-8")).get("mcpServers", {}), config)
        note = self.note()
        for tool in ("subagent_start", "subagent_wait", "subagent_peek", "subagent_message", "subagent_result"):
            self.assertIn(tool, note)
        self.assertIn(f"the {DELEGATE_SERVER} server", note)
        self.assertIsNone(PRODUCT.search(note), note)

    def test_a_helper_at_the_last_level_gets_nothing(self):
        self.configure()
        parent = jobs.create_job(runtime="antigravity", prompt="parent", cwd=str(self.project), access="edit", start=False)
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent["job_id"]}):
            status, servers = self.servers_of(access="read")
        spec = jobs.read_spec(status["job_id"])
        self.assertEqual((spec.depth, spec.can_delegate), (2, False))
        self.assertEqual(sorted(servers), ["csa-parent"])
        self.assertNotIn("subagent_start", self.note())
        self.assertEqual(self.context(status)["trusted_mcp_servers"], ["csa-parent"])
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "2", "CLI_SUBAGENTS_JOB_ID": status["job_id"]}):
            with self.assertRaisesRegex(ValueError, "nested delegation is disabled"):
                jobs.create_job(runtime="antigravity", prompt="x", cwd=str(self.project), start=False)

    def test_a_user_server_with_the_same_name_is_replaced_and_never_trusted_otherwise(self):
        (self.gemini / "config").mkdir(exist_ok=True)
        (self.gemini / "config" / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {DELEGATE_SERVER: {"command": "mine"}}}), encoding="utf-8")
        self.configure()
        status, servers = self.servers_of(access="edit")
        self.assertNotEqual(servers[DELEGATE_SERVER].get("command"), "mine")
        self.assertTrue(any(DELEGATE_SERVER in item for item in status["warnings"]), status["warnings"])
        self.configure(max_depth=1)
        status, servers = self.servers_of(access="edit")
        self.assertEqual(servers[DELEGATE_SERVER], {"command": "mine"})
        self.assertNotIn(DELEGATE_SERVER, self.context(status)["trusted_mcp_servers"])

    def test_prepare_reports_delegation_only_for_a_worker_home(self):
        self.configure()
        config = self.runtime_config()
        spec = JobSpec("20261201-000000-abcdef", "antigravity", "task", str(self.project), can_delegate=True)
        report = AntigravityRuntime().prepare(config, config.primary_account(), spec)  # the account folder
        self.assertFalse(report.get("can_delegate"))
        with AntigravityRuntime().prepare_attempt(config, config.primary_account(), spec) as report:
            self.assertTrue(report["can_delegate"])

    # Real calls through the gate -------------------------------------------

    def test_helper_tools_pass_the_gate_without_a_reviewer_and_run_one_level_down(self):
        self.configure()
        self.run_mcp(
            self.call("subagent_start", {"prompt": "count the files", "cwd": str(self.project), "access": "read",
                                         "runtime": "claude"}),
            self.call("subagent_wait", {"job_ids": ["$JOB"], "timeout_seconds": 60}),
            self.call("subagent_peek", {"job_id": "$JOB"}),
            self.call("subagent_result", {"job_id": "$JOB"}),
        )
        status = self.run_job(access="edit", prompt="delegate")
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual(self.answer(status)[:4], ["call_mcp_tool: auto_approve"] * 4)
        self.assertEqual(self.reviewer_records(), [])
        results = dict(self.mcp_results(status))
        helper = results[f"{DELEGATE_SERVER}/subagent_start"]["job_id"]
        spec = jobs.read_spec(helper)
        self.assertEqual((spec.runtime, spec.depth, spec.can_delegate, spec.access), ("claude", 2, False, "read"))
        self.assertEqual(spec.parent["host"], "antigravity")  # from --host: agy's client name says nothing
        finished = results[f"{DELEGATE_SERVER}/subagent_wait"]["finished"]
        self.assertEqual([(item["job_id"], item["outcome"]) for item in finished], [(helper, "success")])
        self.assertEqual(results[f"{DELEGATE_SERVER}/subagent_result"]["outcome"], "success")
        claude = [record for record in self.records() if "reviewer" not in record][-1]
        self.assertEqual(claude["env"]["CLI_SUBAGENTS_DEPTH"], "2")
        self.assertIsNone(self.product_name(results), results)

    def test_helpers_of_an_extra_account_worker_get_the_real_home_and_no_file_login_markers(self):
        # The load test found it: agy hands its servers the worker's own HOME and, on an extra account,
        # the SSH variables; an Antigravity helper on the primary then asked for a login.
        self.configure()
        self.log_in("a1")
        status, servers = self.servers_of(account="a1", access="edit")
        env = servers[DELEGATE_SERVER]["env"]
        self.assertEqual((env["HOME"], env["USERPROFILE"]), (str(self.user_home), str(self.user_home)))
        self.assertTrue({"SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"} <= set(env["CLI_SUBAGENTS_UNSET_ENV"].split(",")))
        self.assertTrue(self.worker_records()[-1]["env"].get("SSH_CONNECTION"))
        self.run_mcp(
            self.call("subagent_start", {"prompt": "x", "cwd": str(self.project), "access": "read", "runtime": "claude",
                                         "wait_seconds": 60}),
            self.call("subagent_start", {"prompt": "x", "cwd": str(self.project), "access": "read",
                                         "runtime": "antigravity", "account": "primary", "wait_seconds": 60}),
            CLI_SUBAGENTS_AGY_COMMAND=os.environ["CLI_SUBAGENTS_AGY_COMMAND"],
        )
        status = self.run_job(account="a1", access="edit", prompt="delegate")
        self.assertEqual(status["outcome"], "success", status)
        results = [value for _name, value in self.mcp_results(status)]
        self.assertEqual([value.get("outcome") for value in results], ["success", "success"], results)
        claude = [record for record in self.records() if "reviewer" not in record][-1]
        self.assertNotIn("SSH_CONNECTION", claude["env"])
        agy_helper = self.worker_records()[-1]
        self.assertEqual(agy_helper["env"]["CLI_SUBAGENTS_DEPTH"], "2")
        self.assertNotIn("SSH_CONNECTION", agy_helper["env"])  # without the fix: auth, a login prompt
        self.assertEqual(jobs.read_status(results[1]["job_id"])["account"], "primary")

    def test_helpers_of_an_agy_parent_stay_within_its_access_and_folders(self):
        self.configure()
        outside = self.root / "outside"
        outside.mkdir()
        subfolder = self.project / "sub"
        subfolder.mkdir()
        self.run_mcp(
            self.call("subagent_start", {"prompt": "x", "cwd": str(self.project), "access": "edit", "runtime": "claude"}),
            self.call("subagent_start", {"prompt": "x", "cwd": str(outside), "access": "read", "runtime": "claude"}),
            self.call("subagent_start", {"prompt": "x", "cwd": str(self.project), "access": "read", "runtime": "claude",
                                         "add_dirs": [str(outside)]}),
            self.call("subagent_start", {"prompt": "x", "cwd": str(subfolder), "access": "read", "runtime": "claude",
                                         "wait_seconds": 60}),
        )
        status = self.run_job(access="read", prompt="delegate")
        self.assertEqual(status["outcome"], "success", status)
        results = [value for _name, value in self.mcp_results(status)]
        self.assertIn("access=read can't start a helper with access=edit", results[0]["error"])
        self.assertIn("outside the parent job's authorized folders", results[1]["error"])
        self.assertIn("outside the parent job's authorized folders", results[2]["error"])
        self.assertEqual(results[3]["outcome"], "success", results[3])
        self.assertIsNone(self.product_name(results[:3]), results[:3])

    def test_caps_and_spend_caps_hold_for_helpers_of_an_agy_parent(self):
        self.configure(claude=(
            'max_jobs = 1\nwhen_full = "refuse"\n'
            f'[[claude.accounts]]\nname = "pinned"\nhome = {json.dumps(str(self.root / "homes" / "pinned"))}\n'
            'explicit_only = true\nspend_caps = [{ amount_usd = 1.0, window = "7d" }]\n'
        ))
        helper = {"prompt": "x", "cwd": str(self.project), "access": "read", "runtime": "claude"}
        self.run_mcp(
            self.call("subagent_start", helper),
            self.call("subagent_start", helper),  # Claude's cap of 1 is taken by the first helper
            self.call("subagent_cancel", {"job_id": "$JOB"}),
            self.call("subagent_start", {**helper, "account": "pinned", "wait_seconds": 60}),
            # $0.50 left, and an attempt reserves $1.00: refused.
            self.call("subagent_start", {**helper, "account": "pinned"}),
            FAKE_CLAUDE_DELAY="6", FAKE_CLAUDE_COST="0.5",
        )
        status = self.run_job(access="read", prompt="delegate")
        self.assertEqual(status["outcome"], "success", status)
        results = [value for _name, value in self.mcp_results(status)]
        self.assertIn(results[0]["state"], ("queued", "starting", "running"), results[0])
        self.assertIn("error", results[1], results[1])
        self.assertIn("1 of 1", results[1]["error"])
        self.assertEqual(results[2]["state"], "done", results[2])
        self.assertEqual(results[2]["resume"].split(":")[1].strip()[:16], "subagent_resume,")
        self.assertEqual((results[3]["outcome"], results[3]["cost_usd"]), ("success", 0.5), results[3])
        self.assertIn("error", results[4], results[4])
        self.assertIn("spend cap", results[4]["error"])
        self.assertIsNone(self.product_name(results), results)

    def test_a_last_level_agy_helper_cannot_reach_the_helper_tools(self):
        self.configure()
        parent = jobs.create_job(runtime="antigravity", prompt="parent", cwd=str(self.project), access="edit", start=False)
        self.run_mcp(self.call("subagent_start", {"prompt": "x", "cwd": str(self.project), "access": "read"}))
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent["job_id"]}):
            status = self.run_job(access="read", prompt="helper")
        self.assertEqual(status["outcome"], "success", status)
        # Not trusted at this level: the call goes to a reviewer, and there is no such server anyway.
        self.assertEqual(len(self.reviewer_records()), 1)
        self.assertEqual(self.mcp_results(status), [(f"{DELEGATE_SERVER}/subagent_start",
                                                     {"error": f"no MCP server named {DELEGATE_SERVER}"})])


if __name__ == "__main__":
    unittest.main()
