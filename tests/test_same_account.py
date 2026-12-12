"""Use fake homes to check account selection at the CLI, MCP server and runner."""

import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import accounts, cli, jobs, mcp_server, tools
from cli_subagents.config import Account, load_config, save_config
from cli_subagents.fsutil import write_json
from cli_subagents.runner import Runner
from cli_subagents.runtimes.base import AttemptResult, SUCCESS, USAGE_LIMIT


NATIVE = {
    "claude": "Agent tool",
    "codex": "spawn_agent",
    "antigravity": "invoke_subagent",
}


class SameAccountTests(TempHome):
    def setUp(self):
        super().setUp()
        self.config = load_config()
        self.config.max_depth = 2
        self.caller = self.root / "claude-config"
        self.caller.mkdir()
        self.claude_home = self.root / "cli-seat"
        self.claude_home.mkdir()
        self.claude_metadata(self.caller, "fake-shared")
        self.claude_metadata(self.claude_home, "fake-shared")
        Path(os.environ["CODEX_HOME"]).mkdir()
        (self.user_home / ".gemini" / "antigravity-cli").mkdir(parents=True)

    @staticmethod
    def claude_metadata(home, uuid):
        write_json(home / ".claude.json", {"oauthAccount": {"accountUuid": uuid}})

    def configure(self, runtime, *, other=True):
        config = self.config.runtime(runtime)
        config.failover = "on-limit"
        config.include_primary = runtime != "claude"
        config.accounts = [Account("cli-seat", self.claude_home)] if runtime == "claude" else []
        if other:
            config.accounts.append(Account("other", self.root / "other"))
        save_config(self.config)
        return "cli-seat" if runtime == "claude" else "primary"

    def start(self, runtime, *, account=None, host=None, **options):
        # Admission and the job spec are real. This fixture leaves execution to the runner test.
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            status = jobs.create_job(runtime=runtime, host=host or runtime, account=account,
                                     cwd=str(self.project), prompt="fake task", **options)
        jobs.update_status(status["job_id"], state="done")
        return status

    def test_auto_selection_skips_caller(self):
        for runtime in NATIVE:
            with self.subTest(runtime=runtime):
                self.configure(runtime)
                self.assertEqual(self.start(runtime)["assigned_account"], "other")

    def test_explicit_caller_refused_before_runner_spawn(self):
        for runtime, native in NATIVE.items():
            with self.subTest(runtime=runtime):
                own = self.configure(runtime)
                with patch.object(jobs, "spawn_detached") as spawn:
                    with self.assertRaisesRegex(ValueError, native):
                        jobs.create_job(runtime=runtime, host=runtime, account=own, cwd=str(self.project), prompt="fake task")
                    spawn.assert_not_called()

    def test_only_caller_refused_even_when_full_policy_is_queue(self):
        for runtime, native in NATIVE.items():
            with self.subTest(runtime=runtime):
                self.config.runtime(runtime).when_full = "queue"
                self.configure(runtime, other=False)
                with self.assertRaisesRegex(ValueError, native):
                    self.start(runtime)

    def test_explicit_other_and_different_runtime_are_allowed(self):
        for runtime in NATIVE:
            with self.subTest(runtime=runtime):
                own = self.configure(runtime)
                other_host = "codex" if runtime == "claude" else "claude"
                self.assertEqual(self.start(runtime, account="other")["assigned_account"], "other")
                self.assertEqual(self.start(runtime, account=own, host=other_host)["assigned_account"], own)

    def test_api_key_accounts_are_allowed(self):
        self.configure("claude")
        config = self.config.runtime("claude")
        config.accounts += [
            Account("router", self.claude_home, kind="openrouter"),
            Account("api-key", self.claude_home, explicit_only=True, kind="api"),
        ]
        save_config(self.config)
        for account in ("router", "api-key"):
            self.assertEqual(self.start("claude", account=account)["assigned_account"], account)

    def test_opencode_profile_is_allowed(self):
        fake = [sys.executable, str(Path(__file__).with_name("fake_opencode.py"))]
        with patch.dict(os.environ, {"CLI_SUBAGENTS_OPENCODE_COMMAND": json.dumps(fake)}):
            self.assertEqual(self.start("opencode")["assigned_account"], "primary")

    def test_claude_default_home_uses_current_login_metadata(self):
        own = self.configure("claude")
        # A session using the default location gets a different login after switching.
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": ""}):
            self.claude_metadata(self.user_home, "fake-shared")
            with self.assertRaisesRegex(ValueError, "Agent tool"):
                self.start("claude", account=own)
            self.claude_metadata(self.user_home, "fake-different")
            self.assertEqual(self.start("claude", account=own)["assigned_account"], own)

    def test_antigravity_extra_account_uses_redirected_user_home(self):
        self.configure("antigravity")
        extra_home = self.config.runtime("antigravity").find("other").home
        (extra_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        with patch.dict(os.environ, {"HOME": str(extra_home), "USERPROFILE": str(extra_home)}):
            with self.assertRaisesRegex(ValueError, "invoke_subagent"):
                self.start("antigravity", account="other")
            self.assertEqual(self.start("antigravity")["assigned_account"], "primary")

    def test_same_account_cannot_be_overridden(self):
        own = self.configure("claude")
        with self.assertRaisesRegex(ValueError, "Agent tool"):
            self.start("claude", account=own, override="user asked for more parallel jobs")
        with self.assertRaisesRegex(ValueError, "non-empty"):
            self.start("claude", account=own, allow_same_account=" ")
        with self.assertRaisesRegex(ValueError, "same account as this session.*--allow-same-account cannot"):
            self.start("claude", account=own, allow_same_account="user asked to use csa")

    def test_app_session_account_comes_from_its_variables(self):
        # The desktop app passes its own sign-in in variables; ~/.claude.json is the CLI seat's login.
        own = self.configure("claude", other=False)
        write_json(self.claude_home / ".claude.json", {"oauthAccount": {
            "accountUuid": "fake-seat", "organizationUuid": "fake-team", "emailAddress": "seat@example.test"}})
        app = {"CLAUDE_CODE_ACCOUNT_UUID": "fake-app", "CLAUDE_CODE_ORGANIZATION_UUID": "fake-team"}
        with patch.dict(os.environ, app):
            self.assertEqual(self.start("claude", account=own)["assigned_account"], own)
        same = {"CLAUDE_CODE_ACCOUNT_UUID": "FAKE-SEAT", "CLAUDE_CODE_ORGANIZATION_UUID": "fake-team"}
        with patch.dict(os.environ, same):
            with self.assertRaisesRegex(ValueError, "seat@example.test"):
                self.start("claude", account=own)

    def test_one_account_in_two_organizations_is_two_seats(self):
        # A person's Team seat and personal Pro plan share the account but not the quota.
        own = self.configure("claude", other=False)
        write_json(self.claude_home / ".claude.json", {"oauthAccount": {
            "accountUuid": "fake-person", "organizationUuid": "fake-pro"}})
        with patch.dict(os.environ, {"CLAUDE_CODE_ACCOUNT_UUID": "fake-person",
                                     "CLAUDE_CODE_ORGANIZATION_UUID": "fake-team"}):
            self.assertEqual(self.start("claude", account=own)["assigned_account"], own)

    def test_worker_may_start_a_helper_on_its_account(self):
        for runtime in NATIVE:
            with self.subTest(runtime=runtime):
                own = self.configure(runtime)
                other_host = "codex" if runtime == "claude" else "claude"
                parent = self.start(runtime, account=own, host=other_host)
                with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent["job_id"]}):
                    helper = self.start(runtime, account=own)
                self.assertEqual(helper["assigned_account"], own)
                self.assertEqual(jobs.read_spec(helper["job_id"]).depth, 2)

    def test_escape_hatch_no_longer_starts_any_runtime_on_the_same_account(self):
        for runtime in NATIVE:
            with self.subTest(runtime=runtime):
                self.configure(runtime, other=False)
                with self.assertRaisesRegex(ValueError, NATIVE[runtime]):
                    self.start(runtime, allow_same_account="user asked to use csa")

    def test_cli_shell_detection_and_escape_hatch(self):
        own = self.configure("claude")
        args = ["start", "--cwd", str(self.project), "--account", own, "fake task"]
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "fake-session"}):
            with patch.object(jobs, "spawn_detached", return_value=os.getpid()) as spawn:
                with self.assertRaisesRegex(ValueError, "Agent tool"):
                    cli._start(cli.parse_args(args))
                spawn.assert_not_called()
                with self.assertRaisesRegex(ValueError, "cannot change this"):
                    cli._start(cli.parse_args([*args, "--allow-same-account", "user asked to use csa"]))
                spawn.assert_not_called()

    def test_mcp_host_and_escape_hatch(self):
        own = self.configure("antigravity")
        messages = []
        server = mcp_server.Server(messages.append, host="antigravity")
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "subagent_start",
            "arguments": {"cwd": str(self.project), "prompt": "fake task", "runtime": "antigravity", "account": own},
        }}
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()) as spawn:
            server.handle(request)
            self.assertTrue(messages[-1]["result"]["isError"])
            self.assertIn("invoke_subagent", messages[-1]["result"]["content"][0]["text"])
            spawn.assert_not_called()
            request["params"]["arguments"]["allow_same_account"] = "user asked to use csa"
            server.handle(request)
            self.assertTrue(messages[-1]["result"]["isError"])
            self.assertIn("cannot change this", messages[-1]["result"]["content"][0]["text"])
            spawn.assert_not_called()

    def test_fresh_start_refusal_mentions_continuing_an_earlier_job_here(self):
        own = self.configure("claude")
        with patch.object(jobs, "spawn_detached") as spawn:
            with self.assertRaises(ValueError) as caught:
                jobs.create_job(runtime="claude", host="claude", account=own,
                                cwd=str(self.project), prompt="fake task")
            spawn.assert_not_called()
        self.assertIn("To continue an earlier csa job here, `csa message <job> --account <name>` "
                      "keeps its conversation.", str(caught.exception))
        with patch.object(jobs, "spawn_detached") as spawn:
            with self.assertRaises(ValueError) as overridden:
                jobs.create_job(runtime="claude", host="claude", account=own, allow_same_account="user asked for more jobs",
                                cwd=str(self.project), prompt="fake task")
            spawn.assert_not_called()
        self.assertIn("To continue an earlier csa job here, `csa message <job> --account <name>` "
                      "keeps its conversation.", str(overridden.exception))
        self.assertIn("--allow-same-account cannot change this", str(overridden.exception))

    def test_continuation_onto_the_callers_own_account_is_not_excluded(self):
        own = self.configure("claude")
        origin = jobs.create_job(runtime="claude", prompt="fake task", cwd=str(self.project),
                                 account="other", start=False)["job_id"]
        jobs.update_status(origin, state="done", outcome="success", session_id="sess-1",
                           account="other", finished_at=time.time())
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            status = jobs.create_job(runtime="claude", host="claude", prompt="carry on",
                                     cwd=str(self.project), account=own, resume_job=origin)
        spec = jobs.read_spec(status["job_id"])
        self.assertEqual(spec.account, own)
        self.assertEqual(spec.resume_account, "other")
        self.assertEqual(spec.excluded_accounts, [])

    def test_continue_job_onto_the_callers_own_account_is_not_excluded(self):
        own = self.configure("claude")
        origin = jobs.create_job(runtime="claude", prompt="fake task", cwd=str(self.project),
                                 account="other", start=False)["job_id"]
        jobs.update_status(origin, state="done", outcome="success", session_id="sess-1",
                           account="other", finished_at=time.time())
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            reply = tools.continue_job(origin, "carry on", host="claude", account=own)
        spec = jobs.read_spec(reply["new_job"]["job_id"])
        self.assertEqual(spec.account, own)
        self.assertEqual(spec.resume_account, "other")
        self.assertEqual(spec.excluded_accounts, [])
        self.assertEqual(reply["changed"], {"account": own})
        self.assertIn(f"account {own}", reply["delivered"])
        self.assertIn(f"Your account is now {own}", spec.prompt)

    def test_runner_failover_never_leases_caller_even_with_empty_spec_exclusions(self):
        own = self.configure("claude")
        config = self.config.runtime("claude")
        config.accounts.append(Account("third", self.root / "third"))
        save_config(self.config)
        # Rank: other first, then the caller account, then third. Creation records
        # the caller in excluded_accounts; clear it so only the runner's own fresh
        # caller check can keep the caller account out of the failover targets.
        now = time.time()
        accounts.update_usage("claude", "other", last_used=now - 300)
        accounts.update_usage("claude", own, last_used=now - 200)
        accounts.update_usage("claude", "third", last_used=now - 100)
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            job = jobs.create_job(runtime="claude", host="claude", cwd=str(self.project), prompt="fake task")
        spec_path = jobs.job_dir(job["job_id"]) / "spec.json"
        write_json(spec_path, {**jobs.read_spec(job["job_id"]).to_dict(), "excluded_accounts": []})
        runner = Runner(job["job_id"])
        with patch.object(runner, "_attempt_with_capacity_retries",
                          side_effect=[AttemptResult(USAGE_LIMIT), AttemptResult(SUCCESS)]) as attempt:
            runner.run()
        self.assertEqual([call.args[0].account.name for call in attempt.call_args_list], ["other", "third"])

    def test_runner_pinned_onto_caller_leases_it_first_then_fails_over(self):
        own = self.configure("claude")
        origin = jobs.create_job(runtime="claude", prompt="fake task", cwd=str(self.project),
                                 account="other", start=False)["job_id"]
        jobs.update_status(origin, state="done", outcome="success", session_id="sess-1",
                           account="other", finished_at=time.time())
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            job = jobs.create_job(runtime="claude", host="claude", prompt="carry on",
                                  cwd=str(self.project), account=own, resume_job=origin)
        self.assertEqual(jobs.read_spec(job["job_id"]).excluded_accounts, [])
        runner = Runner(job["job_id"])
        with patch.object(runner, "_attempt_with_capacity_retries",
                          side_effect=[AttemptResult(USAGE_LIMIT), AttemptResult(SUCCESS)]) as attempt:
            runner.run()
        # The pinned caller account is leased first (U1), fails, and is then
        # excluded like any failed account: the failover target is the worker.
        self.assertEqual([call.args[0].account.name for call in attempt.call_args_list], [own, "other"])

    def test_runner_does_not_fall_back_to_caller(self):
        self.configure("claude")
        # Put the alternate first even on the baseline, so a failed attempt
        # exercises the runner's failover selection.
        accounts.update_usage("claude", "cli-seat", last_used=time.time())
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            job = jobs.create_job(runtime="claude", host="claude", cwd=str(self.project), prompt="fake task")
        runner = Runner(job["job_id"])
        with patch.object(runner, "_attempt_with_capacity_retries",
                          side_effect=[AttemptResult(USAGE_LIMIT), AttemptResult(SUCCESS)]) as attempt:
            runner.run()
        self.assertEqual([call.args[0].account.name for call in attempt.call_args_list], ["other"])
