import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

import re

from cli_subagents import accounts, fsutil, jobs, mcp_server, runner, sync, tools
from cli_subagents import messages as worker_messages
from cli_subagents.config import Account, load_config
from cli_subagents.fsutil import is_link, read_json, write_json
from cli_subagents.runtimes.base import AUTH, AttemptResult, clean_environment
from cli_subagents.runtimes.claude import ClaudeParser, ClaudeRuntime, _project_dir_name


class EnvironmentTests(unittest.TestCase):
    def test_host_session_variables_are_removed(self):
        source = {
            "PATH": "x",
            "HOME": "h",
            "ANTHROPIC_BASE_URL": "http://localhost:1",
            "ANTHROPIC_API_KEY": "secret",
            "CLAUDECODE": "1",
            "CLAUDE_CODE_OAUTH_TOKEN": "token",
            "CLAUDE_CODE_PLUGIN_DIRS": "dir",
            "CLAUDE_CONFIG_DIR": "host-account",
            "CLAUDE_CODE_GIT_BASH_PATH": "C:/git/bash.exe",
            "CODEX_COMPANION_SESSION_ID": "s",
            "OPENCODE_API_KEY": "opencode-secret",
            "OPENCODE_CONFIG_CONTENT": "host-config",
            "MCP_CONNECTION_NONBLOCKING": "1",
            "CLI_SUBAGENTS_DEPTH": "0",
            "CLI_SUBAGENTS_HOME": "keep",
        }
        cleaned = clean_environment(source)
        self.assertEqual(
            cleaned,
            {"PATH": "x", "HOME": "h", "CLAUDE_CODE_GIT_BASH_PATH": "C:/git/bash.exe", "CLI_SUBAGENTS_HOME": "keep"},
        )


REPLACE_LOOP = """
import sys, time
from pathlib import Path
from cli_subagents.fsutil import write_json
path, stop_at, count = Path(sys.argv[1]), float(sys.argv[2]), 0
while time.time() < stop_at:
    try:
        write_json(path, {"count": count})
    except OSError:
        pass  # like the runner's heartbeat: a busy file skips one write
    count += 1
"""


class ReplacedFileTests(unittest.TestCase):
    """status.json is read while the runner replaces it, so reads must ride out the swap."""

    def test_reads_while_other_processes_replace_the_file(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            path = Path(temp) / "status.json"
            write_json(path, {"count": -1})
            stop_at = time.time() + 2.0
            src = Path(__file__).resolve().parents[1] / "src"
            writers = [
                subprocess.Popen(
                    [sys.executable, "-c", REPLACE_LOOP, str(path), str(stop_at)],
                    env={**os.environ, "PYTHONPATH": str(src)},
                )
                for _ in range(2)
            ]
            values, errors = [], []

            def keep_reading():
                while time.time() < stop_at:
                    try:
                        values.append(read_json(path))
                    except OSError as exc:
                        errors.append(exc)
                    time.sleep(0.001)  # pollers pause between reads; nonstop readers would starve the writers

            readers = [threading.Thread(target=keep_reading) for _ in range(4)]
            for reader in readers:
                reader.start()
            for reader in readers:
                reader.join()
            self.assertEqual([writer.wait(timeout=60) for writer in writers], [0, 0])
        self.assertEqual(errors, [])
        self.assertTrue(values)
        self.assertTrue(all(isinstance(value, dict) for value in values))


class ParserTests(unittest.TestCase):
    def feed(self, *events):
        parser = ClaudeParser()
        for event in events:
            parser.feed(event)
        return parser

    def test_success(self):
        parser = self.feed(
            {"type": "system", "subtype": "init", "session_id": "s1", "model": "m", "mcp_servers": [], "plugins": []},
            {"type": "result", "subtype": "success", "is_error": False, "result": "OK", "total_cost_usd": 0.1},
        )
        result = parser.finish(0, "")
        self.assertEqual((result.outcome, result.text, result.session_id), ("success", "OK", "s1"))

    def test_usage_limit_from_rejected_event(self):
        parser = self.feed(
            {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 123}},
            {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429, "result": "API Error: 429"},
        )
        result = parser.finish(1, "")
        self.assertEqual((result.outcome, result.resets_at), ("usage_limit", 123.0))

    def test_usage_limit_from_text(self):
        parser = self.feed({"type": "result", "is_error": True, "result": "You've hit your weekly limit · resets Mon"})
        self.assertEqual(parser.finish(1, "").outcome, "usage_limit")

    def test_server_throttle_is_not_a_usage_limit(self):
        parser = self.feed(
            {"type": "result", "is_error": True, "result": "Server is temporarily limiting requests (not your usage limit)"}
        )
        self.assertEqual(parser.finish(1, "").outcome, "error")

    def test_auth_error(self):
        parser = self.feed({"type": "result", "is_error": True, "result": "Not logged in · Please run /login"})
        self.assertEqual(parser.finish(1, "").outcome, "auth")

    def test_no_result_is_an_error(self):
        self.assertEqual(ClaudeParser().finish(3, "boom").outcome, "error")

    def test_terminal_auth_beats_retry_rate_limit(self):
        # RT-25: a recoverable rate-limit retry must not mask a terminal 401.
        parser = self.feed(
            {"type": "system", "subtype": "api_retry", "error": "You've hit your usage limit"},
            {"type": "result", "is_error": True, "api_error_status": 401, "result": "401 Unauthorized: Invalid bearer token"},
        )
        self.assertEqual(parser.finish(1, "").outcome, "auth")

    def test_quota_only_in_errors_array_is_usage_limit(self):
        # RT-25: the terminal errors[] array counts for quota (and auth) classification.
        parser = self.feed({"type": "result", "is_error": True, "errors": ["You've hit your weekly limit"]})
        self.assertEqual(parser.finish(1, "").outcome, "usage_limit")

    def test_terminal_401_text_beats_retry_rate_limit(self):
        # RT-25 residual: terminal result text "401 Unauthorized" (no api_error_status)
        # is an auth diagnosis, ahead of the api_retry quota fallback.
        parser = self.feed(
            {"type": "system", "subtype": "api_retry", "error": "You've hit your usage limit"},
            {"type": "result", "is_error": True, "result": "401 Unauthorized"},
        )
        self.assertEqual(parser.finish(1, "").outcome, "auth")

    def test_terminal_unauthorized_in_errors_beats_retry_rate_limit(self):
        # RT-25 residual: same, with the 401 wording only in the terminal errors[] array.
        parser = self.feed(
            {"type": "system", "subtype": "api_retry", "error": "You've hit your usage limit"},
            {"type": "result", "is_error": True, "errors": ["401 Unauthorized"]},
        )
        self.assertEqual(parser.finish(1, "").outcome, "auth")

    def test_retry_quota_is_fallback_when_terminal_has_no_diagnosis(self):
        # RT-25: with no terminal diagnosis, retry diagnostics still classify.
        parser = self.feed(
            {"type": "system", "subtype": "api_retry", "error": "You've hit your usage limit"},
            {"type": "result", "is_error": True, "api_error_status": 400, "result": "unrelated failure"},
        )
        self.assertEqual(parser.finish(1, "").outcome, "usage_limit")


class AuthStatusTests(unittest.TestCase):
    def status(self, streams):
        runtime = ClaudeRuntime()
        account = Account("a1", Path("unused"))
        with patch.object(runtime, "_run_quiet_streams", return_value=streams), \
                patch.object(runtime, "account_env", return_value={}):
            return runtime.auth_status(None, account)

    def test_valid_json_on_stdout_with_warning_on_stderr_is_logged_in(self):
        # RT-32: stderr warnings must not corrupt the stdout JSON parse.
        payload = json.dumps({"loggedIn": True, "authMethod": "oauth", "subscriptionType": "max"})
        self.assertTrue(self.status((0, payload, "warning: update available"))["loggedIn"])

    def test_logged_out_json_stays_logged_out(self):
        payload = json.dumps({"loggedIn": False, "authMethod": None})
        self.assertFalse(self.status((0, payload, "warning: update available"))["loggedIn"])
        self.assertFalse(self.status((1, "not json", "boom"))["loggedIn"])


class SharedSetupTests(TempHome):
    def make_primary(self):
        (self.primary / "skills" / "alpha").mkdir(parents=True)
        (self.primary / "skills" / "alpha" / "SKILL.md").write_text("alpha", encoding="utf-8")
        (self.primary / "skills" / "synced").mkdir()
        (self.primary / "agents").mkdir()
        (self.primary / "agents" / "helper.md").write_text("agent", encoding="utf-8")
        (self.primary / "CLAUDE.md").write_text("rules", encoding="utf-8")
        plugin = self.root / "plugin-cache" / "demo" / "1.0.0"
        plugin.mkdir(parents=True)
        (self.primary / "plugins").mkdir()
        (self.primary / "plugins" / "installed_plugins.json").write_text(
            json.dumps({"version": 2, "plugins": {"demo@market": [{"scope": "user", "installPath": str(plugin)}]}}),
            encoding="utf-8",
        )
        (self.primary / "settings.json").write_text(
            json.dumps(
                {
                    "apiKeyHelper": "get-key",
                    "enabledPlugins": {"demo@market": True, "off@market": False},
                    "env": {"ANTHROPIC_API_KEY": "secret", "MY_FLAG": "1"},
                    "hooks": {"Stop": []},
                }
            ),
            encoding="utf-8",
        )
        (self.primary / ".claude.json").write_text(
            json.dumps(
                {
                    "oauthAccount": {"emailAddress": "someone@example.com"},
                    "mcpServers": {"shared": {"command": "x"}},
                    "projects": {str(self.project).replace("\\", "/"): {"mcpServers": {"local-one": {"command": "y"}}}},
                }
            ),
            encoding="utf-8",
        )
        return plugin

    def require_dir_links(self):
        """Skip when this host/sandbox refuses directory links (fixture probe only, not the CUT)."""
        stamp = time.time_ns()
        source = self.root / f"link-probe-src-{stamp}"
        link = self.root / f"link-probe-link-{stamp}"
        try:
            source.mkdir(parents=True, exist_ok=True)
            kind = fsutil.make_dir_link(source, link)
        except OSError as exc:
            self.skipTest(f"cannot create a directory link here: {exc}")
        if kind == "copy" or not is_link(link):
            self.skipTest("cannot create a directory link here")

    def prepare(self, name="a1"):
        self.require_dir_links()
        config = load_config().runtime("claude")
        account = config.find(name)
        spec = jobs.JobSpec(job_id="t", runtime="claude", prompt="", cwd=str(self.project))
        return account, ClaudeRuntime().prepare(config, account, spec)

    def test_account_gets_primary_setup_without_credentials(self):
        self.write_config()
        plugin = self.make_primary()
        account, report = self.prepare()
        home = account.home
        self.assertTrue(is_link(home / "skills" / "alpha"))
        self.assertEqual((home / "skills" / "alpha" / "SKILL.md").read_text(), "alpha")
        self.assertFalse((home / "skills" / "synced").exists())
        self.assertEqual((home / "agents" / "helper.md").read_text(), "agent")
        self.assertEqual((home / "CLAUDE.md").read_text(), "rules")
        self.assertFalse((home / ".claude.json").exists())
        settings = json.loads(Path(report["settings_path"]).read_text())
        self.assertNotIn("apiKeyHelper", settings)
        self.assertNotIn("enabledPlugins", settings)
        self.assertEqual(settings["env"], {"MY_FLAG": "1"})
        self.assertIn("hooks", settings)
        servers = json.loads(Path(report["mcp_config_path"]).read_text())["mcpServers"]
        self.assertEqual(sorted(servers), ["local-one", "shared"])
        self.assertEqual(report["plugin_dirs"], [str(plugin)])
        self.assertFalse(report["conflicts"])

    def test_project_disabled_mcp_server_is_not_shared(self):
        # RT-20: the primary project's disabledMcpServers must apply to the job config.
        self.write_config()
        self.make_primary()
        state_path = self.primary / ".claude.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["projects"][str(self.project).replace("\\", "/")]["disabledMcpServers"] = ["shared"]
        state_path.write_text(json.dumps(state), encoding="utf-8")
        _account, report = self.prepare()
        servers = json.loads(Path(report["mcp_config_path"]).read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(sorted(servers), ["local-one"])
        self.assertEqual(report["mcp_servers"], ["local-one"])

    def test_session_transfer_merges_sidecars_on_every_transfer(self):
        # RT-23: A -> B, new sidecars appear on B, B -> A must bring them back merged.
        session = "0123456789abcdef"
        name = _project_dir_name(str(self.project))
        a = Account("a1", self.root / "homes" / "a1")
        b = Account("a2", self.root / "homes" / "a2")
        a_project = a.home / "projects" / name
        (a_project / session / "tool-results").mkdir(parents=True)
        (a_project / f"{session}.jsonl").write_text("v1", encoding="utf-8")
        (a_project / session / "tool-results" / "r1.txt").write_text("one", encoding="utf-8")
        runtime = ClaudeRuntime()
        self.assertTrue(runtime.transfer_session(a, b, session, str(self.project)))
        b_project = b.home / "projects" / name
        (b_project / f"{session}.jsonl").write_text("v2", encoding="utf-8")
        (b_project / session / "subagents").mkdir(parents=True)
        (b_project / session / "subagents" / "agent-1.jsonl").write_text("child", encoding="utf-8")
        (b_project / session / "tool-results" / "r2.txt").write_text("two", encoding="utf-8")
        self.assertTrue(runtime.transfer_session(b, a, session, str(self.project)))
        self.assertEqual((a_project / f"{session}.jsonl").read_text(encoding="utf-8"), "v2")
        self.assertEqual((a_project / session / "tool-results" / "r1.txt").read_text(encoding="utf-8"), "one")
        self.assertEqual((a_project / session / "tool-results" / "r2.txt").read_text(encoding="utf-8"), "two")
        self.assertEqual((a_project / session / "subagents" / "agent-1.jsonl").read_text(encoding="utf-8"), "child")

    def test_transfer_ignores_dest_sidecar_link_without_source_sidecar(self):
        # L4(a): a destination sidecar link must not fail a transfer that has
        # no source sidecar to merge (main returned True).
        session = "0123456789abcdef"
        name = _project_dir_name(str(self.project))
        a = Account("a1", self.root / "homes" / "a1")
        b = Account("a2", self.root / "homes" / "a2")
        a_project = a.home / "projects" / name
        a_project.mkdir(parents=True)
        (a_project / f"{session}.jsonl").write_text("v1", encoding="utf-8")
        dest_sidecar = b.home / "projects" / name / session
        real_is_link = fsutil.is_link

        def fake_is_link(path):
            return str(path) == str(dest_sidecar) or real_is_link(path)

        with patch("cli_subagents.runtimes.claude.is_link", side_effect=fake_is_link):
            self.assertTrue(ClaudeRuntime().transfer_session(a, b, session, str(self.project)))
        b_project = b.home / "projects" / name
        self.assertEqual((b_project / f"{session}.jsonl").read_text(encoding="utf-8"), "v1")

    def test_transfer_dest_sidecar_link_fails_before_copying_transcript(self):
        # L4(a): with a source sidecar, a destination sidecar link fails the
        # transfer pre-flight, so the transcript is not copied either.
        session = "0123456789abcdef"
        name = _project_dir_name(str(self.project))
        a = Account("a1", self.root / "homes" / "a1")
        b = Account("a2", self.root / "homes" / "a2")
        a_project = a.home / "projects" / name
        (a_project / session).mkdir(parents=True)
        (a_project / f"{session}.jsonl").write_text("v1", encoding="utf-8")
        (a_project / session / "r1.txt").write_text("one", encoding="utf-8")
        b_project = b.home / "projects" / name
        b_project.mkdir(parents=True)
        (b_project / f"{session}.jsonl").write_text("old", encoding="utf-8")
        dest_sidecar = b_project / session
        real_is_link = fsutil.is_link

        def fake_is_link(path):
            return str(path) == str(dest_sidecar) or real_is_link(path)

        with patch("cli_subagents.runtimes.claude.is_link", side_effect=fake_is_link):
            self.assertFalse(ClaudeRuntime().transfer_session(a, b, session, str(self.project)))
        self.assertEqual((b_project / f"{session}.jsonl").read_text(encoding="utf-8"), "old")

    def test_transfer_refuses_linked_entry_inside_dest_sidecar(self):
        # L4(b): a linked entry inside the destination sidecar would be written
        # through by copytree/copy2; refuse before copying anything.
        session = "0123456789abcdef"
        name = _project_dir_name(str(self.project))
        a = Account("a1", self.root / "homes" / "a1")
        b = Account("a2", self.root / "homes" / "a2")
        a_project = a.home / "projects" / name
        (a_project / session).mkdir(parents=True)
        (a_project / f"{session}.jsonl").write_text("v1", encoding="utf-8")
        (a_project / session / "r1.txt").write_text("one", encoding="utf-8")
        b_project = b.home / "projects" / name
        (b_project / session).mkdir(parents=True)
        (b_project / f"{session}.jsonl").write_text("old", encoding="utf-8")
        victim = self.root / "victim.txt"
        victim.write_text("secret-target", encoding="utf-8")
        linked_entry = b_project / session / "r1.txt"
        linked_entry.write_text("secret-target", encoding="utf-8")
        real_is_link = fsutil.is_link

        def fake_is_link(path):
            return str(path) == str(linked_entry) or real_is_link(path)

        with patch("cli_subagents.runtimes.claude.is_link", side_effect=fake_is_link):
            self.assertFalse(ClaudeRuntime().transfer_session(a, b, session, str(self.project)))
        self.assertEqual((b_project / f"{session}.jsonl").read_text(encoding="utf-8"), "old")
        self.assertEqual(linked_entry.read_text(encoding="utf-8"), "secret-target")
        self.assertEqual(victim.read_text(encoding="utf-8"), "secret-target")

    def test_one_shared_pool_not_copies(self):
        self.write_config()
        self.make_primary()
        account, _ = self.prepare()
        home = account.home
        self.assertTrue(is_link(home / "agents"))
        self.assertTrue(os.path.samefile(home / "CLAUDE.md", self.primary / "CLAUDE.md"))
        # An edit through the account changes the one shared file.
        (home / "agents" / "new.md").write_text("added by a worker", encoding="utf-8")
        self.assertTrue((self.primary / "agents" / "new.md").exists())

    def test_project_memory_is_shared(self):
        self.write_config()
        self.make_primary()
        account, _ = self.prepare()
        name = re.sub(r"[^A-Za-z0-9]", "-", os.path.normpath(str(self.project)))
        (account.home / "projects" / name / "memory" / "note.md").write_text("remember", encoding="utf-8")
        self.assertEqual((self.primary / "projects" / name / "memory" / "note.md").read_text(), "remember")

    def test_old_per_file_copies_become_one_link(self):
        self.write_config()
        self.make_primary()
        home = self.root / "homes" / "a1"
        (home / "agents").mkdir(parents=True)
        (home / "agents" / "helper.md").write_text("agent", encoding="utf-8")
        from cli_subagents.fsutil import sha256_file
        (home / sync.MANIFEST).write_text(json.dumps({"items": {"agents/helper.md": {
            "kind": "copy", "sha256": sha256_file(home / "agents" / "helper.md")}}}), encoding="utf-8")
        self.prepare()
        self.assertTrue(is_link(home / "agents"))

    def test_removed_skill_is_unlinked_but_source_kept(self):
        self.write_config()
        self.make_primary()
        account, _ = self.prepare()
        # Remove the skill from the primary by moving it away, then sync again.
        moved = self.root / "moved-alpha"
        (self.primary / "skills" / "alpha").rename(moved)
        _, report = self.prepare()
        self.assertIn("skills/alpha", report["removed"])
        self.assertFalse((account.home / "skills" / "alpha").exists())
        self.assertEqual((moved / "SKILL.md").read_text(), "alpha")

    def test_account_owned_files_are_not_overwritten(self):
        self.write_config()
        self.make_primary()
        own = self.root / "homes" / "a1" / "skills" / "alpha"
        own.mkdir(parents=True)
        (own / "SKILL.md").write_text("mine", encoding="utf-8")
        (self.root / "homes" / "a1" / "CLAUDE.md").write_text("my rules", encoding="utf-8")
        _, report = self.prepare()
        self.assertEqual((own / "SKILL.md").read_text(), "mine")
        self.assertEqual((self.root / "homes" / "a1" / "CLAUDE.md").read_text(), "my rules")
        self.assertEqual(len(report["conflicts"]), 2)

    def test_updated_copy_follows_primary(self):
        self.write_config()
        self.make_primary()
        account, _ = self.prepare()
        (self.primary / "CLAUDE.md").write_text("new rules", encoding="utf-8")
        self.prepare()
        self.assertEqual((account.home / "CLAUDE.md").read_text(), "new rules")


class JobTests(TempHome):
    def wait(self, job_id, seconds=60):
        status = jobs.wait_for(job_id, seconds)
        self.assertEqual(status["state"], "done", status)
        return status

    def test_failover_moves_job_to_next_account(self):
        self.write_config(failover="on-limit")
        os.environ["FAKE_CLAUDE_LIMITED"] = "a1"
        status = jobs.create_job(runtime="claude", prompt="do it", cwd=str(self.project))
        status = self.wait(status["job_id"])
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["a1", "a2"])
        result = jobs.read_result(status["job_id"])
        self.assertEqual(result["result"], "done on a2")
        usage = accounts.load_usage("claude")
        self.assertGreater(usage["a1"]["cooldown_until"], time.time())
        self.assertEqual(usage["a2"]["windows"]["seven_day"]["utilization"], 0.5)
        # The second account continues the same conversation from a copied transcript.
        first_argv, second = self.records()[0]["argv"], self.records()[1]
        session = first_argv[first_argv.index("--session-id") + 1]
        self.assertEqual(second["argv"][second["argv"].index("--resume") + 1], session)
        self.assertEqual(second["stdin"].strip(), "Continue where you stopped.")
        self.assertEqual(status["session_id"], session)
        self.assertTrue(list((self.root / "homes" / "a2" / "projects").glob(f"*/{session}.jsonl")))
        self.assertTrue(list((self.root / "homes" / "a1" / "projects").glob(f"*/{session}.jsonl")))

    def test_explicit_only_resume_fails_over_on_limit(self):
        self.write_config(failover="on-limit")
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        (self.home / "config.toml").write_text(
            text.replace('name = "a1"', 'name = "a1"\nexplicit_only = true', 1), encoding="utf-8")
        first = self.wait(jobs.create_job(runtime="claude", prompt="do it", cwd=str(self.project),
                                          account="a1")["job_id"])
        self.assertEqual((first["outcome"], first["account"]), ("success", "a1"), first)
        session = first["session_id"]
        os.environ["FAKE_CLAUDE_LIMITED"] = "a1"
        second_id = jobs.create_job(runtime="claude", prompt="more", cwd=str(self.project),
                                    resume_job=first["job_id"])["job_id"]
        spec = jobs.read_spec(second_id)
        self.assertEqual((spec.account, spec.resume_session, spec.resume_account), ("a1", session, "a1"))
        status = self.wait(second_id)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["a1", "a2"])
        second = self.records()[-1]
        self.assertEqual(second["argv"][second["argv"].index("--resume") + 1], session)
        self.assertEqual(second["stdin"].strip(), "Continue where you stopped.")
        self.assertEqual(status["session_id"], session)
        # The transcript is copied to the target home, and kept on the origin.
        self.assertTrue(list((self.root / "homes" / "a2" / "projects").glob(f"*/{session}.jsonl")))
        self.assertTrue(list((self.root / "homes" / "a1" / "projects").glob(f"*/{session}.jsonl")))

    def test_fresh_explicit_only_pin_does_not_fail_over_on_limit(self):
        self.write_config(failover="on-limit")
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        (self.home / "config.toml").write_text(
            text.replace('name = "a1"', 'name = "a1"\nexplicit_only = true', 1), encoding="utf-8")
        os.environ["FAKE_CLAUDE_LIMITED"] = "a1"
        status = self.wait(jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project),
                                           account="a1")["job_id"])
        self.assertEqual(status["outcome"], "usage_limit", status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["a1"])

    def test_explicit_only_resume_rotates_before_start_auth_to_worker(self):
        self.write_config(failover="on-limit")
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        (self.home / "config.toml").write_text(
            text.replace('name = "a1"', 'name = "a1"\nexplicit_only = true', 1), encoding="utf-8")
        first = self.wait(jobs.create_job(runtime="claude", prompt="do it", cwd=str(self.project),
                                          account="a1")["job_id"])
        self.assertEqual((first["outcome"], first["account"]), ("success", "a1"), first)
        session = first["session_id"]
        second_id = jobs.create_job(runtime="claude", prompt="more", cwd=str(self.project),
                                    resume_job=first["job_id"], start=False)["job_id"]
        spec = jobs.read_spec(second_id)
        self.assertEqual((spec.account, spec.resume_session, spec.resume_account), ("a1", session, "a1"))

        def preflight(config, account):
            if account.name == "a1":
                return AttemptResult(AUTH, message="not signed in", before_start=True)
            return None

        job_runner = runner.Runner(second_id)
        with patch.object(job_runner.runtime, "preflight", create=True, side_effect=preflight):
            self.assertEqual(job_runner.run(), 0)
        status = jobs.read_status(second_id)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["a1", "a2"])
        self.assertEqual(status["attempts"][0]["outcome"], "auth")
        self.assertTrue(status["attempts"][0]["before_start"])
        second = self.records()[-1]
        self.assertEqual(second["argv"][second["argv"].index("--resume") + 1], session)
        # Nothing ran on a1, so the same prompt goes to a2 (no continue note yet).
        self.assertEqual(second["stdin"].strip(), "more")
        self.assertEqual(status["session_id"], session)
        self.assertTrue(list((self.root / "homes" / "a2" / "projects").glob(f"*/{session}.jsonl")))
        self.assertTrue(list((self.root / "homes" / "a1" / "projects").glob(f"*/{session}.jsonl")))

    def test_one_account_limit_message_names_continuation_command(self):
        self.write_config(accounts=("a1",), failover="on-limit")
        os.environ["FAKE_CLAUDE_LIMITED"] = "a1"
        job_id = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project))["job_id"]
        status = self.wait(job_id)
        self.assertEqual(status["outcome"], "usage_limit", status)
        self.assertIn(f"csa message {job_id} --account <name>", status["message"])

    def test_without_failover_the_limit_is_reported(self):
        self.write_config(failover="off")
        os.environ["FAKE_CLAUDE_LIMITED"] = "a1"
        status = self.wait(jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project))["job_id"])
        self.assertEqual(status["outcome"], "usage_limit")
        # The next job skips a1 while it cools down.
        status = self.wait(jobs.create_job(runtime="claude", prompt="y", cwd=str(self.project))["job_id"])
        self.assertEqual((status["outcome"], status["account"]), ("success", "a2"))

    def test_with_max_depth_2_a_claude_worker_keeps_csas_tools(self):
        self.write_config(accounts=("a1",))
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        (self.home / "config.toml").write_text("max_depth = 2\n" + text, encoding="utf-8")
        job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), access="edit")
        self.wait(job["job_id"])
        argv = self.records()[0]["argv"]
        self.assertNotIn("--disallowedTools", argv)
        allowed = argv[argv.index("--allowedTools") + 1].split(",")
        self.assertIn("mcp__plugin_cli-subagents_cli-subagents", allowed)
        self.assertIn("subagent_start", argv[argv.index("--append-system-prompt") + 1])
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))
        self.assertIn("Bash(csa:*)", settings["permissions"]["allow"])
        # claude.cmd on Windows: cmd.exe must get these arguments unchanged.
        self.assertIsNone(fsutil.batch_argument_problem(["claude.cmd", *argv[1:]]))

    def test_a_helpers_helper_loses_the_native_agent_tool_too(self):
        self.write_config(accounts=("a1",))
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        (self.home / "config.toml").write_text("max_depth = 2\n" + text, encoding="utf-8")
        parent = jobs.create_job(runtime="claude", prompt="parent", cwd=str(self.project), access="read", start=False)
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent["job_id"]}):
            job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), access="read")
        self.wait(job["job_id"])
        argv = self.records()[0]["argv"]
        denied = argv[argv.index("--disallowedTools") + 1].split(",")
        self.assertIn("mcp__plugin_cli-subagents_cli-subagents", denied)
        self.assertTrue({"Agent", "Task"} <= set(denied))
        allowed = argv[argv.index("--allowedTools") + 1].split(",")
        self.assertNotIn("Agent", allowed)
        self.assertNotIn("Task", allowed)
        self.assertIsNone(fsutil.batch_argument_problem(["claude.cmd", *argv[1:]]))

    def test_worker_environment_and_arguments(self):
        self.write_config(accounts=("a1",))
        with patch.dict(os.environ, {"ANTHROPIC_BASE_URL": "http://host-proxy", "CLAUDECODE": "1"}):
            job = jobs.create_job(runtime="claude", prompt="task text", cwd=str(self.project), access="read", model="haiku")
        self.wait(job["job_id"])
        record = self.records()[0]
        self.assertEqual(record["stdin"], "task text")
        self.assertNotIn("ANTHROPIC_BASE_URL", record["env"])
        self.assertNotIn("CLAUDECODE", record["env"])
        self.assertEqual(Path(record["env"]["CLAUDE_CONFIG_DIR"]), self.root / "homes" / "a1")
        self.assertEqual(record["env"]["CLI_SUBAGENTS_DEPTH"], "1")
        argv = record["argv"]
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertIn("--disallowedTools", argv)
        disallowed = argv[argv.index("--disallowedTools") + 1].split(",")
        self.assertNotIn("Bash", disallowed)
        self.assertNotIn("PowerShell", disallowed)
        allowed = argv[argv.index("--allowedTools") + 1].split(",")
        self.assertIn("Read", allowed)
        self.assertIn("Grep", allowed)
        for prefix in ("git status", "git diff", "git log", "git show", "git blame", "ls", "wc", "cat", "head", "tail", "grep", "rg"):
            self.assertIn(f"Bash({prefix}:*)", allowed)
        for prefix in ("Get-ChildItem", "Get-Content", "Measure-Object"):
            self.assertIn(f"PowerShell({prefix}:*)", allowed)
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))
        guard = settings["hooks"]["PreToolUse"][-1]
        self.assertEqual(guard["matcher"], "Edit|Write|MultiEdit|NotebookEdit|Bash|PowerShell|Monitor")
        self.assertIn("claude_read_hook.py", guard["hooks"][0]["command"])
        self.assertEqual(guard["hooks"][0]["onFailure"], "block")

    def test_edit_and_full_workers_keep_their_permissions_and_hooks(self):
        self.write_config(accounts=("a1",))
        for access, mode in (("edit", "auto"), ("full", "bypassPermissions")):
            with self.subTest(access=access):
                job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), access=access)
                self.assertEqual(self.wait(job["job_id"])["outcome"], "success")
                argv = self.records()[-1]["argv"]
                self.assertEqual(argv[argv.index("--permission-mode") + 1], mode)
                self.assertFalse(any(tool.startswith(("Bash", "PowerShell")) for tool in
                                     argv[argv.index("--allowedTools") + 1].split(",")))
                self.assertFalse(any(tool in ("Bash", "PowerShell") for tool in
                                     argv[argv.index("--disallowedTools") + 1].split(",")))
                settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))
                self.assertNotIn("PreToolUse", settings["hooks"])
                self.assertNotIn("disableAllHooks", settings)

    def test_auth_error_does_not_fail_over(self):
        self.write_config(failover="on-limit")
        os.environ["FAKE_CLAUDE_SCENARIO"] = "auth"
        status = self.wait(jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project))["job_id"])
        self.assertEqual((status["outcome"], len(status["attempts"])), ("auth", 1))

    def test_cancel_stops_the_worker(self):
        self.write_config(accounts=("a1",))
        os.environ["FAKE_CLAUDE_SCENARIO"] = "slow"
        job = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project))
        deadline = time.time() + 30
        while jobs.read_status(job["job_id"]).get("state") != "running" and time.time() < deadline:
            time.sleep(0.2)
        status = jobs.cancel(job["job_id"])
        self.assertEqual((status["state"], status["outcome"]), ("done", "cancelled"))

    def test_timeout(self):
        self.write_config(accounts=("a1",))
        os.environ["FAKE_CLAUDE_SCENARIO"] = "slow"
        job = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), start=False)
        spec_path = jobs.job_dir(job["job_id"]) / "spec.json"
        spec = json.loads(spec_path.read_text())
        spec["timeout_seconds"] = 2
        spec_path.write_text(json.dumps(spec))
        runner.main(job["job_id"])
        self.assertEqual(jobs.read_status(job["job_id"])["outcome"], "timeout")

    def test_nested_delegation_is_refused(self):
        self.write_config()
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1"}):
            with self.assertRaises(ValueError):
                jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project))

    def test_resume_moves_to_another_account_when_the_first_is_cooling_down(self):
        self.write_config(failover="off")
        first = self.wait(jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), account="a1")["job_id"])
        accounts.set_cooldown("claude", "a1", time.time() + 3600, "test")
        second = self.wait(jobs.create_job(runtime="claude", prompt="more", cwd=str(self.project), resume_job=first["job_id"])["job_id"])
        self.assertEqual((second["outcome"], second["account"]), ("success", "a2"), second)
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], first["session_id"])

    def test_failover_is_on_by_default(self):
        (self.home / "config.toml").write_text("", encoding="utf-8")
        self.assertEqual(load_config().runtime("claude").failover, "on-limit")
        self.assertEqual(load_config().runtime("antigravity").failover, "on-limit")

    def test_resume_stays_on_the_same_account(self):
        self.write_config(failover="off")
        first = self.wait(jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), account="a2")["job_id"])
        second = jobs.create_job(runtime="claude", prompt="more", cwd=str(self.project), resume_job=first["job_id"])
        second = self.wait(second["job_id"])
        self.assertEqual(second["account"], "a2")
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], first["session_id"])


class McpTests(TempHome):
    def exchange(self, *messages):
        stdin = io.BytesIO(b"".join((json.dumps(message) + "\n").encode() for message in messages))
        stdout = io.BytesIO()
        mcp_server.serve(stdin, stdout)
        replies = [json.loads(line) for line in stdout.getvalue().decode().splitlines()]
        return {reply["id"]: reply for reply in replies}

    def test_handshake_list_and_call(self):
        self.write_config()
        replies = self.exchange(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "subagent_list", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "subagent_status", "arguments": {"job_id": "nope"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "unknown/method"},
        )
        self.assertEqual(replies[1]["result"]["protocolVersion"], "2025-06-18")
        names = [tool["name"] for tool in replies[2]["result"]["tools"]]
        self.assertIn("subagent_start", names)
        self.assertFalse(replies[3]["result"]["isError"])
        self.assertTrue(replies[4]["result"]["isError"])
        self.assertEqual(replies[5]["error"]["code"], -32601)

    def test_invalid_utf8_frame_is_a_parse_error_and_serve_survives(self):
        self.write_config()
        ping = (json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}) + "\n").encode()
        stdin = io.BytesIO(b"\x80\x81 not utf-8\n" + ping)
        stdout = io.BytesIO()
        mcp_server.serve(stdin, stdout)
        replies = [json.loads(line) for line in stdout.getvalue().decode().splitlines()]
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertIsNone(replies[0]["id"])
        self.assertEqual(replies[1]["id"], 9)
        self.assertEqual(replies[1]["result"], {})

    def test_cancelled_wait_never_claims_delivery_and_next_request_works(self):
        self.write_config()
        os.environ["FAKE_CLAUDE_DELAY"] = "6"
        job = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), account="a1")["job_id"]
        messages = [
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {"name": "subagent_wait", "arguments": {"job_ids": [job], "timeout_seconds": 30}}},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}},
            {"jsonrpc": "2.0", "id": 8, "method": "ping"},
        ]
        stdin = io.BytesIO(b"".join((json.dumps(m) + "\n").encode() for m in messages))
        stdout = io.BytesIO()
        with patch.object(mcp_server, "SHUTDOWN_JOIN_SECONDS", 30):
            mcp_server.serve(stdin, stdout)
        replies = [json.loads(line) for line in stdout.getvalue().decode().splitlines()]
        ids = [reply.get("id") for reply in replies]
        self.assertNotIn(7, ids)
        self.assertIn(8, ids)
        self.assertFalse((jobs.job_dir(job) / jobs.NOTIFY_CLAIMED).exists())

    # L1: a cancelled id is evicted when its dispatch completes, so the set
    # stays bounded by in-flight requests and a reused id is answered normally.
    # A dispatch start discards any stale entry for its id (new request = new
    # intent): a cancel recorded before dispatch, or a late cancel landing
    # after _forget_cancelled evicted the completed request, must not drop
    # the first reuse. Cancels arriving while in flight are still honored
    # (see test_cancelled_wait_never_claims_delivery_and_next_request_works).
    def test_cancelled_request_id_is_evicted_and_reusable(self):
        writes = []
        server = mcp_server.Server(writes.append)
        server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"})  # stale entry discarded: answered
        self.assertEqual(writes, [{"jsonrpc": "2.0", "id": 7, "result": {}}])
        self.assertEqual(server._cancelled, set())
        writes.clear()
        # Late cancel: recorded after the completed dispatch evicted id 7,
        # simulating a cancel processed after _forget_cancelled re-added it.
        server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})
        self.assertEqual(server._cancelled, {7})
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"})  # first reuse: answered, not dropped
        self.assertEqual(writes, [{"jsonrpc": "2.0", "id": 7, "result": {}}])
        self.assertEqual(server._cancelled, set())

    # Ordering race: serve() spawns one thread per line, so a request thread
    # can start long after its line arrived. The cancel state must be captured
    # at spawn (arrival order), not when the delayed thread runs: a cancel
    # recorded before a reuse is spawned must drop the first incarnation and
    # answer the reuse, whichever thread runs first. Cancels arriving after
    # spawn are still honored (seq grows past the captured value).
    def test_delayed_dispatch_honors_spawn_capture_not_thread_start_state(self):
        writes = []
        server = mcp_server.Server(writes.append)
        first_capture = server._capture_cancel_seq(7)  # first id-7 request spawned
        server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})
        reuse_capture = server._capture_cancel_seq(7)  # id 7 reused after the cancel
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"}, cancel_after_seq=reuse_capture)
        self.assertEqual(writes, [{"jsonrpc": "2.0", "id": 7, "result": {}}])  # reuse answered
        writes.clear()
        # The delayed first dispatch runs only now: the pre-spawn cancel drops it.
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"}, cancel_after_seq=first_capture)
        self.assertEqual(writes, [])
        # The stale cancel entry survives until a reuse that captured it completes.
        self.assertEqual(server._cancelled, {7})
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"})
        self.assertEqual(writes, [{"jsonrpc": "2.0", "id": 7, "result": {}}])
        self.assertEqual(server._cancelled, set())
        self.assertEqual(server._cancel_seq, {})

    # Overlapping same-id captures: the first completing must not evict the
    # seq entry while the second is still in flight with the same capture.
    # The next cancel then increments from the preserved seq, so the
    # in-flight second request sees seq > its capture and is dropped.
    def test_cancel_during_second_of_two_overlapping_same_id_requests(self):
        writes = []
        server = mcp_server.Server(writes.append)
        server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})
        first_capture = server._capture_cancel_seq(7)
        second_capture = server._capture_cancel_seq(7)
        self.assertEqual((first_capture, second_capture), (1, 1))
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"}, cancel_after_seq=first_capture)
        self.assertEqual(writes, [{"jsonrpc": "2.0", "id": 7, "result": {}}])  # first answered
        # Second still pending at seq 1: the entry must survive the first release.
        self.assertEqual(server._cancel_seq, {7: 1})
        self.assertEqual(server._cancelled, {7})
        writes.clear()
        # Cancel aimed at the in-flight second request.
        server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}})
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"}, cancel_after_seq=second_capture)
        self.assertEqual(writes, [])  # second honors its cancel: never delivered

    # L6: a method-less frame carrying an id (a response to something we never
    # send) must not leak its spawn capture: serve() registers one for every
    # dict item, and handle()'s early return used to skip the release, so the
    # pending capture blocked eviction of that id's cancel entry forever.
    def test_methodless_frame_with_id_does_not_leak_pending_capture(self):
        writes = []
        server = mcp_server.Server(writes.append)
        captured = server._capture_cancel_seq(7)  # what serve() does at spawn
        server.handle({"jsonrpc": "2.0", "id": 7}, cancel_after_seq=captured)
        self.assertEqual(writes, [])
        self.assertEqual(server._pending_captures, {})
        self.assertEqual(server._cancel_seq, {})
        self.assertEqual(server._cancelled, set())
        # The id stays fully reusable: a ping is answered and evicts cleanly.
        server.handle({"jsonrpc": "2.0", "id": 7, "method": "ping"})
        self.assertEqual(writes, [{"jsonrpc": "2.0", "id": 7, "result": {}}])
        self.assertEqual(server._pending_captures, {})

    def test_serve_cancel_between_reused_ids_answers_only_the_reuse(self):
        # The first incarnation is a tools/call so it dispatches on a pool
        # worker (ping/initialize are answered inline by the reader); the
        # reuse stays a ping, answered inline after the cancel was recorded.
        messages = [
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {"name": "subagent_list", "arguments": {}}},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}},
            {"jsonrpc": "2.0", "id": 7, "method": "ping"},
        ]
        stdin = io.BytesIO(b"".join((json.dumps(m) + "\n").encode() for m in messages))
        stdout = io.BytesIO()
        # Hold the first id-7 dispatch at handle() entry on its worker (its
        # spawn capture is already taken) until the cancel line has been read,
        # so the delayed dispatch runs after the cancel and after the reuse
        # was spawned.
        dispatched = threading.Event()
        recorded = threading.Event()
        release = threading.Event()
        original_handle = mcp_server.Server.handle
        original_record = mcp_server.Server._record_cancelled
        held = []

        def gating_handle(self, message, *, cancel_after_seq=None):
            if message.get("id") == 7 and not held:
                held.append(True)
                dispatched.set()
                release.wait(10)
            return original_handle(self, message, cancel_after_seq=cancel_after_seq)

        def recording(self, request_id):
            original_record(self, request_id)
            recorded.set()

        with patch.object(mcp_server.Server, "handle", gating_handle), \
                patch.object(mcp_server.Server, "_record_cancelled", recording):
            serve_thread = threading.Thread(target=mcp_server.serve, args=(stdin, stdout), daemon=True)
            serve_thread.start()
            try:
                self.assertTrue(dispatched.wait(5))
                self.assertTrue(recorded.wait(5))
            finally:
                release.set()
            serve_thread.join(15)
        self.assertFalse(serve_thread.is_alive())
        replies = [json.loads(line) for line in stdout.getvalue().decode().splitlines()]
        self.assertEqual(replies, [{"jsonrpc": "2.0", "id": 7, "result": {}}])

    # G3/CLI-20: cancelling during ask_parent stops the wait promptly instead
    # of blocking to the timeout; a non-cancelled ask still gets its answer.
    def test_cancelled_ask_parent_returns_promptly(self):
        self.write_config()
        job = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), start=False)["job_id"]
        cancelled = threading.Event()
        timer = threading.Timer(0.3, cancelled.set)
        started = time.monotonic()
        timer.start()
        try:
            result = tools.call("ask_parent", {"question": "which branch?", "timeout_seconds": 10},
                                worker_job=job, cancelled=cancelled.is_set)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 8)  # nowhere near the 10s ask timeout
        self.assertIsNone(result["answer"])
        self.assertIn("cancelled", result["note"])

    def test_uncancelled_ask_parent_still_returns_the_answer(self):
        self.write_config()
        job = jobs.create_job(runtime="claude", prompt="x", cwd=str(self.project), start=False)["job_id"]

        def answer_when_asked():
            for _ in range(100):
                questions = [r for r in worker_messages.outbox(job) if r.get("kind") == "question"]
                if questions:
                    worker_messages.post_to_worker(job, "branch x", reply_to=questions[-1]["id"])
                    return
                time.sleep(0.05)

        threading.Thread(target=answer_when_asked, daemon=True).start()
        result = tools.call("ask_parent", {"question": "which branch?", "timeout_seconds": 30},
                            worker_job=job, cancelled=lambda: False)
        self.assertEqual(result, {"answer": "branch x"})

    def test_cancel_of_unknown_id_is_harmless(self):
        self.write_config()
        replies = self.exchange(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 999}},
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        )
        self.assertEqual(replies[1]["result"], {})


if __name__ == "__main__":
    unittest.main()
