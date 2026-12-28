import io
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import jobs, peek
from cli_subagents.config import Account, RuntimeConfig, load_config
from cli_subagents.follow import Follower
from cli_subagents.runtimes.codex import CodexParser, CodexRuntime, reasoning_summary_args, self_server_overrides
from cli_subagents.watch import Watcher

FAKE_CODEX = Path(__file__).with_name("fake_codex.py")

CONFIG = """model = "gpt-test"

[mcp_servers.cli-subagents]
command = "csa"
args = ["mcp"]

[mcp_servers.cli-subagents.env]
X = "1"

[mcp_servers.docs]
command = "docs-server"

[features]
web_search = true
"""


class SelfServerTests(unittest.TestCase):
    def overrides(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text(text, encoding="utf-8")
            return self_server_overrides([path])

    def test_own_servers_are_disabled_and_the_rest_kept(self):
        text = CONFIG + '\n[mcp_servers.nested]\ncommand = "python"\nargs = ["-m", "cli_subagents", "mcp"]\n'
        args = self.overrides(text)
        pairs = [args[index + 1] for index in range(0, len(args), 2)]
        self.assertTrue(all(args[index] == "-c" for index in range(0, len(args), 2)))
        self.assertIn("mcp_servers.cli-subagents.enabled=false", pairs)
        self.assertIn("mcp_servers.nested.enabled=false", pairs)
        self.assertFalse(any("docs" in pair for pair in pairs))
        # Both are defined in config.toml, so neither gets a stub command.
        self.assertFalse(any(pair.endswith(".command='csa'") for pair in pairs))

    def test_plugin_name_gets_a_stub_when_not_configured(self):
        # Codex 0.162.1 refuses `enabled=false` alone for an undefined server ("invalid transport").
        args = self.overrides('[mcp_servers.docs]\ncommand = "docs-server"\n')
        self.assertEqual(args, ["-c", "mcp_servers.cli-subagents.command='csa'", "-c", "mcp_servers.cli-subagents.enabled=false"])

    def test_a_worker_that_may_delegate_keeps_the_server_with_its_depth(self):
        env = {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": "job-1"}
        text = CONFIG + '\n[mcp_servers.nested]\ncommand = "python"\nargs = ["-m", "cli_subagents", "mcp"]\n'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text(text, encoding="utf-8")
            args = self_server_overrides([path], env)
        pairs = [args[index + 1] for index in range(0, len(args), 2)]
        self.assertFalse(any(pair.endswith("enabled=false") for pair in pairs))
        for name in ("cli-subagents", "nested"):
            self.assertIn(f'mcp_servers.{name}.env.CLI_SUBAGENTS_DEPTH="1"', pairs)
            self.assertIn(f'mcp_servers.{name}.env.CLI_SUBAGENTS_JOB_ID="job-1"', pairs)
            # Headless workers can't approve tool calls; approve only csa's explicit job tools.
            self.assertNotIn(f'mcp_servers.{name}.default_tools_approval_mode="approve"', pairs)
            self.assertIn(f'mcp_servers.{name}.tools.subagent_start.approval_mode="approve"', pairs)
        # Defined servers keep their own command; nothing is stubbed for them.
        self.assertFalse(any(".command=" in pair or ".args=" in pair for pair in pairs))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text('[mcp_servers.docs]\ncommand = "docs-server"\n', encoding="utf-8")
            args = self_server_overrides([path], env)
        # A plugin-only server needs a full definition, or Codex refuses the config.
        self.assertEqual(args[:4], ["-c", "mcp_servers.cli-subagents.command='csa'", "-c", "mcp_servers.cli-subagents.args=['mcp']"])

    def test_unparseable_config_fails_clearly(self):
        with self.assertRaisesRegex(RuntimeError, "could not read Codex config"):
            self.overrides("[mcp_servers.broken\n")

    def test_dotted_self_server_name_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "rename"):
            self.overrides('[mcp_servers."csa.main"]\ncommand = "csa"\n')

    def test_delegate_env_override_keeps_non_bmp_characters(self):
        # RT-33: json.dumps default escaping writes UTF-16 surrogate pairs, which TOML rejects.
        emoji_path = "C:\\tools\\😀-csa\\state"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text('[mcp_servers.cli-subagents]\ncommand = "csa"\nargs = ["mcp"]\n', encoding="utf-8")
            args = self_server_overrides([path], {"CLI_SUBAGENTS_HOME": emoji_path})
        prefix = "mcp_servers.cli-subagents.env.CLI_SUBAGENTS_HOME="
        value = next(item[len(prefix):] for item in args if item.startswith(prefix))
        self.assertEqual(tomllib.loads(f"value = {value}")["value"], emoji_path)

    def test_reasoning_summary_override_keeps_non_bmp_characters(self):
        # RT-33
        config = RuntimeConfig(runtime="codex", primary=Path("."), reasoning_summary="déjà-😀")
        args = reasoning_summary_args(config, [])
        value = args[1].split("=", 1)[1]
        self.assertEqual(tomllib.loads(f"value = {value}")["value"], "déjà-😀")

    def test_unrelated_server_with_cli_subagents_substring_is_not_disabled_or_approved(self):
        text = (
            CONFIG
            + '\n[mcp_servers.docs_script]\ncommand = "python"\nargs = ["/work/cli_subagents_docs/server.py"]\n'
            + '\n[mcp_servers.docs_mod]\ncommand = "python"\nargs = ["-m", "cli_subagents_docs"]\n'
            + '\n[mcp_servers.node_docs]\ncommand = "node"\nargs = ["server.js", "--root", "/src/cli_subagents"]\n'
        )
        # Non-delegating worker must leave unrelated servers untouched.
        disabled_args = self.overrides(text)
        disabled_pairs = [disabled_args[i + 1] for i in range(0, len(disabled_args), 2)]
        for unrelated in ("docs_script", "docs_mod", "node_docs"):
            self.assertFalse(any(unrelated in pair for pair in disabled_pairs), disabled_pairs)
        # Delegating worker must neither pass delegate env nor approve unrelated servers,
        # and must approve only CSA's explicit JOB_TOOLS (not blanket default_tools_approval_mode).
        env = {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": "job-1"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text(text, encoding="utf-8")
            delegating_args = self_server_overrides([path], env)
        delegating_pairs = [delegating_args[i + 1] for i in range(0, len(delegating_args), 2)]
        for unrelated in ("docs_script", "docs_mod", "node_docs"):
            self.assertFalse(any(unrelated in pair for pair in delegating_pairs), delegating_pairs)
        self.assertFalse(any("default_tools_approval_mode" in pair for pair in delegating_pairs), delegating_pairs)
        self.assertIn('mcp_servers.cli-subagents.tools.subagent_start.approval_mode="approve"', delegating_pairs)


class ParserTests(unittest.TestCase):
    def test_success_and_limit(self):
        parser = CodexParser()
        for event in (
            {"type": "thread.started", "thread_id": "t1"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}},
            {"type": "turn.completed", "usage": {}},
        ):
            parser.feed(event)
        result = parser.finish(0, "")
        self.assertEqual((result.outcome, result.text, result.session_id), ("success", "OK", "t1"))

        parser = CodexParser()
        parser.feed({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}})
        self.assertEqual(parser.finish(1, "").outcome, "usage_limit")

        parser = CodexParser()
        parser.feed({"type": "error", "message": "Not logged in. Run codex login"})
        self.assertEqual(parser.finish(1, "").outcome, "auth")

    def test_completed_turn_wins_over_recovered_errors(self):
        parser = CodexParser()
        for event in (
            {"type": "error", "message": "Reconnecting... 429 Too Many Requests, retrying"},
            {"type": "item.completed", "item": {"type": "error", "message": "rate limit on a tool call"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "all done"}},
            {"type": "turn.completed", "usage": {}},
        ):
            parser.feed(event)
        result = parser.finish(0, "")
        self.assertEqual((result.outcome, result.text), ("success", "all done"))
        self.assertEqual(len(parser.progress()["warnings"]), 2)

    def test_errors_after_a_completed_turn_are_not_a_limit(self):
        parser = CodexParser()
        parser.feed({"type": "error", "message": "You've hit your usage limit."})
        parser.feed({"type": "turn.completed", "usage": {}})
        self.assertEqual(parser.finish(1, "").outcome, "error")
        # A failed turn still counts.
        parser.feed({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}})
        self.assertEqual(parser.finish(1, "").outcome, "usage_limit")

    def test_terminal_auth_beats_retry_rate_limit(self):
        # RT-25: a recoverable rate-limit retry must not mask a terminal 401.
        parser = CodexParser()
        parser.feed({"type": "error", "message": "You've hit your usage limit, retrying"})
        parser.feed({"type": "turn.failed", "error": {"message": "401 Unauthorized"}})
        self.assertEqual(parser.finish(1, "").outcome, "auth")

    def test_terminal_auth_in_stderr_beats_retry_rate_limit(self):
        # RT-25 residual: terminal auth present only in stderr_tail beats the retry quota fallback.
        parser = CodexParser()
        parser.feed({"type": "error", "message": "You've hit your usage limit, retrying"})
        parser.feed({"type": "turn.failed", "error": {"message": "request failed"}})
        self.assertEqual(parser.finish(1, "401 Unauthorized").outcome, "auth")

    def test_terminal_limit_beats_stderr_401(self):
        # L3: a turn.failed usage-limit diagnosis is terminal; a stderr 401
        # must not reclassify it as auth.
        parser = CodexParser()
        parser.feed({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}})
        self.assertEqual(parser.finish(1, "401 Unauthorized").outcome, "usage_limit")

    def test_stderr_401_beats_retry_quota_without_terminal_failure(self):
        # L3 preserved case: a retry quota with no turn.failed at all still
        # loses to a stderr-only 401.
        parser = CodexParser()
        parser.feed({"type": "error", "message": "You've hit your usage limit, retrying"})
        self.assertEqual(parser.finish(1, "401 Unauthorized").outcome, "auth")

    def test_disk_quota_stderr_is_neither_auth_nor_usage_limit(self):
        # RT-25/RT-26 neighbor: disk-quota stderr must classify as neither.
        self.assertEqual(CodexParser().finish(1, "could not write session: disk quota exceeded").outcome, "error")

    def test_retry_quota_is_fallback_when_terminal_has_no_diagnosis(self):
        # RT-25: with no terminal diagnosis, retry diagnostics still classify.
        parser = CodexParser()
        parser.feed({"type": "error", "message": "You've hit your usage limit, retrying"})
        parser.feed({"type": "turn.failed", "error": {"message": "something broke"}})
        self.assertEqual(parser.finish(1, "").outcome, "usage_limit")

    def test_disk_quota_is_not_a_provider_usage_limit(self):
        # RT-26: OS storage errors must not classify as usage_limit.
        self.assertNotEqual(CodexParser().finish(1, "could not write session: disk quota exceeded").outcome,
                            "usage_limit")
        parser = CodexParser()
        parser.feed({"type": "turn.failed", "error": {"message": "provider quota exceeded"}})
        self.assertEqual(parser.finish(1, "").outcome, "usage_limit")


class AuthStatusTests(unittest.TestCase):
    def status(self, streams):
        runtime = CodexRuntime()
        account = Account("a1", Path("unused"))
        with patch.object(runtime, "_run_quiet_streams", return_value=streams), \
                patch.object(runtime, "account_env", return_value={}):
            return runtime.auth_status(None, account)

    def test_warning_line_before_status_line_is_logged_in(self):
        # RT-32: a warning preceding the status line must not hide it.
        result = self.status((0, "warning: update available\nLogged in using ChatGPT\n", ""))
        self.assertTrue(result["loggedIn"])
        self.assertEqual(result["authMethod"], "chatgpt")

    def test_genuinely_logged_out_stays_logged_out(self):
        self.assertFalse(self.status((1, "Not logged in\n", ""))["loggedIn"])
        self.assertFalse(self.status((0, "warning only\n", ""))["loggedIn"])


class CodexJobTests(TempHome):
    def setUp(self):
        super().setUp()
        os.environ["CLI_SUBAGENTS_CODEX_COMMAND"] = json.dumps([sys.executable, str(FAKE_CODEX)])
        (self.primary / "config.toml").write_text(CONFIG, encoding="utf-8")
        (self.primary / "skills" / "beta").mkdir(parents=True)
        (self.primary / "AGENTS.md").write_text("agents", encoding="utf-8")
        lines = ["[codex]", f"primary = {json.dumps(str(self.primary))}", 'failover = "on-limit"']
        for name in ("c1", "c2"):
            lines += ["[[codex.accounts]]", f'name = "{name}"', f"home = {json.dumps(str(self.root / 'codex' / name))}"]
        (self.home / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def tearDown(self):
        os.environ.pop("CLI_SUBAGENTS_CODEX_COMMAND", None)
        os.environ.pop("FAKE_CODEX_LIMITED", None)
        super().tearDown()

    def test_shared_setup_failover_and_environment(self):
        os.environ["FAKE_CODEX_LIMITED"] = "c1"
        status = jobs.wait_for(jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), access="read")["job_id"], 60)
        self.assertEqual((status["state"], status["outcome"]), ("done", "success"), status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["c1", "c2"])
        self.assertEqual(jobs.read_result(status["job_id"])["result"], "codex done on c2")

        home = self.root / "codex" / "c2"
        # The config is copied as is; the worker turns the csa server off with -c instead.
        self.assertEqual((home / "config.toml").read_text(encoding="utf-8"), CONFIG)
        self.assertTrue((home / "skills" / "beta").exists())
        self.assertEqual((home / "AGENTS.md").read_text(), "agents")

        record = self.records()[-1]
        self.assertEqual(Path(record["env"]["CODEX_HOME"]), home)
        argv = record["argv"]
        self.assertIn("mcp_servers.cli-subagents.enabled=false", argv)
        self.assertIn("cli_auth_credentials_store=file", argv)
        self.assertEqual(argv[argv.index("-s") + 1], "read-only")
        self.assertEqual(argv[-1], "-")
        self.assertIn("task", record["stdin"])

    def test_with_max_depth_2_a_codex_worker_may_start_helpers_and_they_may_not(self):
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        (self.home / "config.toml").write_text("max_depth = 2\n" + text, encoding="utf-8")
        job = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), access="edit")
        status = jobs.wait_for(job["job_id"], 60)
        self.assertEqual(status["outcome"], "success", status)
        self.assertTrue(jobs.read_spec(job["job_id"]).can_delegate)
        record = self.records()[-1]
        self.assertNotIn("mcp_servers.cli-subagents.enabled=false", record["argv"])
        self.assertIn('mcp_servers.cli-subagents.env.CLI_SUBAGENTS_DEPTH="1"', record["argv"])
        self.assertIn("subagent_start", record["stdin"])
        # The helper runs at depth 2: it gets csa switched off, and its own starts are refused.
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": job["job_id"]}):
            helper = jobs.create_job(runtime="codex", prompt="helper", cwd=str(self.project), access="read", start=False)
            with self.assertRaisesRegex(ValueError, "can't start a helper with access=full"):
                jobs.create_job(runtime="codex", prompt="x", cwd=str(self.project), access="full", start=False)
        self.assertFalse(jobs.read_spec(helper["job_id"]).can_delegate)
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "2"}):
            with self.assertRaisesRegex(ValueError, "nested delegation is disabled"):
                jobs.create_job(runtime="codex", prompt="x", cwd=str(self.project), start=False)

    def use_primary_only(self):
        (self.home / "config.toml").write_text(f"[codex]\nprimary = {json.dumps(str(self.primary))}\n", encoding="utf-8")

    def test_primary_account_run_also_disables_the_own_server(self):
        self.use_primary_only()
        status = jobs.wait_for(jobs.create_job(runtime="codex", prompt="t", cwd=str(self.project), effort="max")["job_id"], 60)
        self.assertEqual((status["outcome"], status["account"]), ("success", "primary"), status)
        argv = self.records()[-1]["argv"]
        self.assertIn("mcp_servers.cli-subagents.enabled=false", argv)

    def write_models(self, home, **levels):
        """A `models_cache.json` as Codex keeps it: one entry per model with the efforts it offers."""

        home.mkdir(parents=True, exist_ok=True)
        models = [{"slug": slug, "supported_reasoning_levels": [{"effort": level, "description": ""} for level in offered]}
                  for slug, offered in levels.items()]
        (home / "models_cache.json").write_text(json.dumps({"models": models}), encoding="utf-8")

    def run_max(self, **options):
        """Run one job at effort max. Returns its status, the effort Codex got and the two first lines."""

        started = jobs.create_job(runtime="codex", prompt="t", cwd=str(self.project), effort="max", **options)
        job_id = started["job_id"]
        firsts = []
        for viewer in (lambda out: Follower(job_id, None, 1, out), lambda out: Watcher(job_id, out=out)):
            out = io.StringIO()
            follower = viewer(out)
            follower.status = started  # as the start left it, before the runner wrote anything
            follower.header() if isinstance(follower, Follower) else follower.start_line()
            firsts.append(out.getvalue().splitlines()[0])
        status = jobs.wait_for(job_id, 60)
        self.assertEqual(status["outcome"], "success", status)
        sent = [arg.split("=", 1)[1] for arg in self.records()[-1]["argv"] if arg.startswith("model_reasoning_effort=")]
        self.assertEqual(len(sent), 1, sent)
        # Everything csa shows names the effort that ran, before and after the runner settled it.
        self.assertEqual(status["attempts"][-1]["effective_effort"], sent[0])
        shown = peek.snapshot(job_id)
        self.assertEqual(shown["effort"], sent[0])
        self.assertIn(f"(effort {sent[0]})", peek.render(shown))
        for line in firsts:
            self.assertIn(f"· effort {sent[0]} ·", line)
        return status, sent[0], firsts

    def test_max_reaches_codex_as_max_when_the_model_offers_it(self):
        self.use_primary_only()
        self.write_models(self.primary, **{"gpt-test": ["low", "high", "xhigh", "max", "ultra"]})
        for options in ({"model": "gpt-test"}, {}):  # named by the job, or by the user's Codex config
            with self.subTest(options=options):
                status, sent, firsts = self.run_max(**options)
                self.assertEqual(sent, "max")
                self.assertFalse([note for note in status["warnings"] if "effort" in note], status["warnings"])
                self.assertFalse([line for line in firsts if "lowered" in line], firsts)

    def test_max_is_lowered_out_loud_when_the_model_does_not_offer_it(self):
        self.use_primary_only()
        for offered, expected in ((["low", "medium", "high", "xhigh"], "xhigh"), (["low", "medium", "high"], "high")):
            with self.subTest(offered=offered):
                self.write_models(self.primary, **{"gpt-test": offered, "gpt-other": ["max"]})
                status, sent, firsts = self.run_max(model="gpt-test")
                self.assertEqual(sent, expected)
                note = f"effort lowered from max to {expected} (gpt-test offers {', '.join(offered)})"
                self.assertIn(note, status["warnings"])
                self.assertIn(note, peek.render(peek.snapshot(status["job_id"])))
                for line in firsts:
                    self.assertIn(note, line)
                # A continuation asks for max again: the model may offer it by then.
                self.assertEqual(jobs.read_spec(status["job_id"]).effort, "max")

    def test_max_is_lowered_out_loud_on_a_codex_that_does_not_know_it(self):
        self.use_primary_only()
        self.write_models(self.primary, **{"gpt-test": ["low", "high", "xhigh", "max"]})
        for version, expected in (("0.137.0", "xhigh"), ("0.138.0", "max")):
            with self.subTest(version=version), patch.dict(os.environ, {"FAKE_CODEX_VERSION": f"codex-cli {version}"}):
                status, sent, _ = self.run_max(model="gpt-test")
                self.assertEqual(sent, expected)
                self.assertEqual(any("Codex 0.137.0 is too old for max" in note for note in status["warnings"]),
                                 expected == "xhigh", status["warnings"])

    def test_max_runs_as_xhigh_and_says_so_without_a_model_list(self):
        self.use_primary_only()
        for text in (None, "not json", "[]", '{"models": 3}', '{"models": [7, {"slug": "gpt-test"}]}',
                     '{"models": [{"slug": "gpt-test", "supported_reasoning_levels": ["max"]}]}'):
            with self.subTest(text=text):
                if text is not None:
                    (self.primary / "models_cache.json").write_text(text, encoding="utf-8")
                status, sent, _ = self.run_max(model="gpt-test")
                self.assertEqual(sent, "xhigh")
                self.assertIn("effort lowered from max to xhigh (could not read which efforts Codex offers for gpt-test)",
                              status["warnings"])

    def test_max_follows_the_account_that_runs_the_job(self):
        self.write_models(self.primary, **{"gpt-test": ["high", "xhigh", "max"]})
        self.write_models(self.root / "codex" / "c2", **{"gpt-test": ["high", "xhigh"]})
        # c1 has no list of its own yet, so the primary's counts.
        self.assertEqual(self.run_max(account="c1", model="gpt-test")[1], "max")
        self.assertEqual(self.run_max(account="c2", model="gpt-test")[1], "xhigh")
        with patch.dict(os.environ, {"FAKE_CODEX_LIMITED": "c1"}):
            job = jobs.create_job(runtime="codex", prompt="t", cwd=str(self.project), effort="max", model="gpt-test")
            status = jobs.wait_for(job["job_id"], 60)
        self.assertEqual([(item["account"], item["effective_effort"]) for item in status["attempts"]],
                         [("c1", "max"), ("c2", "xhigh")])
        self.assertEqual(peek.snapshot(job["job_id"])["effort"], "xhigh")

    def test_unparseable_config_fails_the_run(self):
        self.use_primary_only()
        (self.primary / "config.toml").write_text("[mcp_servers.broken\n", encoding="utf-8")
        status = jobs.wait_for(jobs.create_job(runtime="codex", prompt="t", cwd=str(self.project))["job_id"], 60)
        self.assertEqual(status["outcome"], "error", status)
        self.assertIn("could not read Codex config", status["message"])
        self.assertEqual(self.records(), [])

    def test_config_backup_never_writes_through_a_link(self):
        home = self.root / "codex" / "c1"
        home.mkdir(parents=True)
        (home / "config.toml").write_text("own = 1\n", encoding="utf-8")
        victim = self.root / "victim.toml"
        try:
            os.symlink(victim, home / "config.toml.before-cli-subagents")
        except OSError:
            self.skipTest("symlinks need extra rights on this system")
        config = load_config().runtime("codex")
        CodexRuntime().prepare(config, config.find("c1"), jobs.JobSpec(job_id="t", runtime="codex", prompt="", cwd=str(self.project)))
        self.assertFalse(victim.exists())
        self.assertEqual((home / "config.toml").read_text(encoding="utf-8"), CONFIG)

    # RT-15/17/21/33: direct launch/config writes against temp homes.

    def launch_direct(self, **values):
        config = load_config().runtime("codex")
        account = config.find("c1")
        values.setdefault("access", "read")
        spec = jobs.JobSpec(job_id="t", runtime="codex", prompt="task", cwd=str(self.project), **values)
        return CodexRuntime().launch(config, account, spec, "task", {})

    def write_config_to(self, primary: Path, home: Path, report: dict) -> None:
        CodexRuntime()._write_config(primary, home, report)

    def test_malformed_primary_config_leaves_account_config_untouched(self):
        # RT-15
        primary = self.root / "src-home"
        primary.mkdir()
        (primary / "config.toml").write_text("[broken\n", encoding="utf-8")
        home = self.root / "dst-home"
        home.mkdir()
        valid = 'model = "keep"\n'
        (home / "config.toml").write_text(valid, encoding="utf-8")
        report: dict = {"warnings": [], "conflicts": [], "copied": []}
        self.write_config_to(primary, home, report)
        self.assertEqual((home / "config.toml").read_text(encoding="utf-8"), valid)
        self.assertTrue(report["conflicts"], report)
        # A new destination stays absent instead of gaining unvalidated TOML.
        fresh = self.root / "dst-fresh"
        fresh.mkdir()
        report2: dict = {"warnings": [], "conflicts": [], "copied": []}
        self.write_config_to(primary, fresh, report2)
        self.assertFalse((fresh / "config.toml").exists())

    def test_valid_primary_config_is_written_with_account_trust_kept(self):
        # RT-15
        primary = self.root / "src-valid"
        primary.mkdir()
        (primary / "config.toml").write_text('model = "new"\n', encoding="utf-8")
        home = self.root / "dst-valid"
        home.mkdir()
        (home / "config.toml").write_text(
            'model = "old"\n[projects."/work/demo"]\ntrust_level = "trusted"\n', encoding="utf-8")
        report: dict = {"warnings": [], "conflicts": [], "copied": []}
        self.write_config_to(primary, home, report)
        data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["model"], "new")
        self.assertEqual(data["projects"]["/work/demo"]["trust_level"], "trusted")

    def test_final_depth_turns_native_multi_agent_off(self):
        # RT-17
        final = self.launch_direct(depth=2, can_delegate=False)
        self.assertIn("features.multi_agent=false", final.argv)
        self.assertIn("features.multi_agent_v2=false", final.argv)
        delegating = self.launch_direct(depth=1, can_delegate=True)
        self.assertNotIn("features.multi_agent=false", delegating.argv)
        self.assertNotIn("features.multi_agent_v2=false", delegating.argv)

    def test_untrusted_malformed_project_config_does_not_block_launch(self):
        # RT-21
        folder = self.project / ".codex"
        folder.mkdir()
        (folder / "config.toml").write_text("[broken\n", encoding="utf-8")
        launch = self.launch_direct()
        self.assertEqual(launch.argv[-1], "-")

    def test_trusted_malformed_project_config_still_fails(self):
        # RT-21
        folder = self.project / ".codex"
        folder.mkdir()
        (folder / "config.toml").write_text("[broken\n", encoding="utf-8")
        home = self.root / "codex" / "c1"
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            f'[projects.{json.dumps(str(self.project))}]\ntrust_level = "trusted"\n', encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "could not read Codex config"):
            self.launch_direct()

    def test_reasoning_summary_args_skip_malformed_files(self):
        # RT-21
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            path.write_text("[broken\n", encoding="utf-8")
            args = reasoning_summary_args(RuntimeConfig(runtime="codex", primary=Path(folder)), [path])
        self.assertEqual(args, ["-c", 'model_reasoning_summary="detailed"'])

    def test_writable_roots_override_keeps_non_bmp_characters(self):
        # RT-33
        emoji_dir = "C:\\work\\😀-demo"
        launch = self.launch_direct(access="edit", resume_session="thread-1", add_dirs=[emoji_dir])
        prefix = "sandbox_workspace_write.writable_roots="
        value = next(item[len(prefix):] for item in launch.argv if item.startswith(prefix))
        self.assertEqual(tomllib.loads(f"value = {value}")["value"], [emoji_dir])

    def test_resume_uses_config_overrides(self):
        first = jobs.wait_for(jobs.create_job(runtime="codex", prompt="a", cwd=str(self.project), account="c2")["job_id"], 60)
        jobs.wait_for(jobs.create_job(runtime="codex", prompt="b", cwd=str(self.project), resume_job=first["job_id"])["job_id"], 60)
        argv = self.records()[-1]["argv"]
        # `-C` is an option of `exec` itself (refused after `resume`); without it a resumed
        # thread keeps its saved folder (codex-cli 0.172.0).
        self.assertEqual(argv[:5], ["exec", "-C", str(self.project.resolve()), "resume", "thread-c2"])
        self.assertIn("approvals_reviewer=auto_review", argv)
        self.assertEqual(argv.count("-C"), 1)


if __name__ == "__main__":
    unittest.main()
