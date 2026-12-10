import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, cli, jobs, mcp_translate, setup, tools
from cli_subagents.config import Account, load_config
from cli_subagents.fsutil import file_lock, find_program, is_link
from cli_subagents.runner import Runner
from cli_subagents.runtimes import antigravity as antigravity_runtime
from cli_subagents.runtimes.antigravity import AUTH_RE, AntigravityParser, AntigravityRuntime, _write_git_config
from cli_subagents.runtimes.base import WORKER_TOOLS_NOTE, JobSpec

FAKE_AGY = Path(__file__).with_name("fake_agy.py")
TOKEN = Path(".gemini") / "antigravity-cli" / "antigravity-oauth-token"
SSH_KEYS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")


class ParserTests(unittest.TestCase):
    def test_text_deltas_and_quota(self):
        parser = AntigravityParser()
        parser.feed({"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response", "text_delta": "O"}})
        parser.feed({"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response", "text_delta": "K"}})
        self.assertEqual(parser.last_text, "OK")
        parser.feed({"event": "result", "result": {"status": "ERROR", "error": "Resource exhausted"}})
        self.assertEqual(parser.finish(1, "").outcome, "usage_limit")

    def test_login_phrases_count_as_auth(self):
        for text in (
            "You are not logged into Antigravity.",
            "Authentication expired. Please log back in.",
            "Authentication required. Please visit the URL to log in:",
        ):
            self.assertTrue(AUTH_RE.search(text), text)
            self.assertEqual(AntigravityParser().finish(1, text).outcome, "auth")

    def test_terminal_opus_quota_beats_capacity_noise_and_parses_relative_reset(self):
        message = "Third-party quota reached. Resets in 147h42m"
        parser = AntigravityParser()
        parser.feed({"event": "result", "result": {"status": "ERROR", "error": message}})
        with patch("time.time", return_value=1_795_900_000):
            result = parser.finish(1, "503 UNAVAILABLE while requesting model")
        self.assertEqual(result.outcome, "usage_limit")
        self.assertEqual(result.resets_at, 1_795_900_000 + 147 * 3600 + 42 * 60)

    def test_relative_reset_wordings(self):
        # X-2 residual: "will reset in 5h" and word units.
        for message, delta in (("Resource exhausted. Will reset in 5h", 5 * 3600),
                               ("Resource exhausted. Resets in 4 hours 12 minutes", 4 * 3600 + 12 * 60)):
            with self.subTest(message=message):
                parser = AntigravityParser()
                parser.feed({"event": "result", "result": {"status": "ERROR", "error": message}})
                with patch("time.time", return_value=1_795_900_000):
                    self.assertEqual(parser.finish(1, "").resets_at, 1_795_900_000 + delta)

    def test_partial_model_output_about_quota_is_not_a_quota_signal(self):
        parser = AntigravityParser()
        parser.feed({"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response",
                     "text_delta": "Third-party quota reached. Resets in 147h42m"}})
        parser.feed({"event": "result", "result": {"status": "ERROR", "error": "unrelated failure"}})
        self.assertEqual(parser.finish(1, "").outcome, "error")

    def test_denied_action_with_progress_and_empty_response_is_error_not_success(self):
        # RT-24: progress text must not defeat the denied_actions check.
        parser = AntigravityParser()
        parser.feed({"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response",
                     "text_delta": "I will check files."}})
        parser.feed({"event": "result", "result": {"status": "SUCCESS", "response": "",
                     "denied_actions": [{"action": "run_command", "display_name": "RunCommand"}]}})
        result = parser.finish(0, "")
        self.assertEqual(result.outcome, "error")
        self.assertIn("I will check files.", result.text)

    def test_success_with_real_response_and_no_denied_actions(self):
        parser = AntigravityParser()
        parser.feed({"event": "step_update", "step_update": {"step_index": 1, "step_type": "agent_response",
                     "text_delta": "I will check files."}})
        parser.feed({"event": "result", "result": {"status": "SUCCESS", "response": "real answer"}})
        result = parser.finish(0, "")
        self.assertEqual((result.outcome, result.text), ("success", "real answer"))

    def test_disk_quota_is_not_a_provider_usage_limit(self):
        # RT-26: OS storage errors must not classify as usage_limit.
        self.assertNotEqual(AntigravityParser().finish(1, "could not write session: disk quota exceeded").outcome,
                            "usage_limit")
        self.assertEqual(AntigravityParser().finish(1, "provider quota exceeded").outcome, "usage_limit")

    def test_windows_cmdline_guard_counts_utf16_units(self):
        # RT-34: 17,000 emoji pass the 24,000-char guard but exceed 32,000 UTF-16 units quoted.
        from cli_subagents.runtimes import antigravity as agy

        emoji = "\U0001f600" * 17_000
        argv = ["agy", f"--print={emoji}"]
        with patch.object(agy, "_on_windows", return_value=True):
            self.assertTrue(agy.windows_cmdline_too_long(argv))
            self.assertFalse(agy.windows_cmdline_too_long(["agy", "--print=hi"]))
        with patch.object(agy, "_on_windows", return_value=False):
            self.assertFalse(agy.windows_cmdline_too_long(argv))

    def test_check_stderr_stops_on_login_prompt(self):
        runtime = AntigravityRuntime()
        extra = Account(name="g2", home=Path("unused"))
        self.assertIsNone(runtime.check_stderr("loading models\n", extra))
        result = runtime.check_stderr("x\nAuthentication required. Please visit the URL to log in:\nhttps://...", extra)
        self.assertEqual(result.outcome, "auth")
        self.assertIn("Authentication required", result.message)
        self.assertIn("csa accounts login g2 --runtime antigravity", result.message)


class AgyHome(TempHome):
    """TempHome plus the fake agy, a primary ~/.gemini and Antigravity accounts."""

    def setUp(self):
        super().setUp()
        os.environ["CLI_SUBAGENTS_AGY_COMMAND"] = json.dumps([sys.executable, str(FAKE_AGY)])
        for key in (*SSH_KEYS, "FAKE_AGY_SCENARIO", "FAKE_AGY_LIMITED"):
            os.environ.pop(key, None)
        self.gemini = self.root / "gemini"
        (self.gemini / "antigravity-cli").mkdir(parents=True)
        self.homes = self.root / "agy-homes"

    def tearDown(self):
        for key in ("CLI_SUBAGENTS_AGY_COMMAND", "FAKE_AGY_SCENARIO", "FAKE_AGY_LIMITED"):
            os.environ.pop(key, None)
        super().tearDown()

    def write_agy_config(self, accounts=("a1",), failover="off", extra=""):
        lines = [
            "[antigravity]",
            f"primary = {json.dumps(str(self.gemini / 'antigravity-cli'))}",
            f'failover = "{failover}"',
            extra,
        ]
        for name in accounts:
            lines += ["[[antigravity.accounts]]", f'name = "{name}"', f"home = {json.dumps(str(self.homes / name))}"]
        (self.home / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def log_in(self, name):
        token = self.homes / name / TOKEN
        token.parent.mkdir(parents=True, exist_ok=True)
        token.write_text("fake", encoding="utf-8")

    def runtime_config(self):
        return load_config().runtime("antigravity")

    def run_job(self, **kwargs):
        status = jobs.create_job(runtime="antigravity", prompt=kwargs.pop("prompt", "task"), cwd=str(self.project), **kwargs)
        return jobs.wait_for(status["job_id"], 90)


class ConfigAndEnvTests(AgyHome):
    def test_rotation_is_on_by_default(self):
        lines = ["[antigravity]", f"primary = {json.dumps(str(self.gemini / 'antigravity-cli'))}"]
        for name in ("a1", "a2"):
            lines += ["[[antigravity.accounts]]", f'name = "{name}"', f"home = {json.dumps(str(self.homes / name))}"]
        (self.home / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
        config = self.runtime_config()
        self.assertEqual((config.failover, config.include_primary), ("on-limit", True))
        self.assertEqual([account.name for account in config.worker_accounts()], ["primary", "a1", "a2"])

    def test_failover_off_keeps_unpinned_jobs_on_the_primary(self):
        self.write_agy_config(accounts=("a1", "a2"))
        config = self.runtime_config()
        self.assertEqual((config.failover, config.include_primary), ("off", True))
        self.assertEqual([account.name for account in config.worker_accounts()], ["primary"])
        self.assertEqual([account.name for account in config.pool_accounts()], ["primary", "a1", "a2"])
        self.write_agy_config(accounts=("a1", "a2"), failover="on-limit")
        self.assertEqual([account.name for account in self.runtime_config().worker_accounts()], ["primary", "a1", "a2"])

    def test_primary_env_is_unchanged_and_extra_env_uses_a_file_login(self):
        self.write_agy_config()
        config = self.runtime_config()
        runtime = AntigravityRuntime()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "k", "GOOGLE_APPLICATION_CREDENTIALS": "c"}):
            primary = runtime.account_env(config, config.primary_account())
            extra = runtime.account_env(config, config.find("a1"))
        self.assertEqual(primary.get("HOME"), os.environ.get("HOME"))
        self.assertEqual(primary.get("USERPROFILE"), os.environ.get("USERPROFILE"))
        self.assertEqual(primary.get("GEMINI_API_KEY"), "k")
        self.assertFalse(any(key in primary for key in SSH_KEYS))
        folder = str(self.homes / "a1")
        self.assertEqual((extra["HOME"], extra["USERPROFILE"]), (folder, folder))
        self.assertTrue(all(extra.get(key) for key in SSH_KEYS))
        self.assertNotIn("GEMINI_API_KEY", extra)
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", extra)
        if os.name != "nt":
            self.assertTrue(extra["XDG_CONFIG_HOME"].startswith(folder))

    def test_extra_account_env_drops_the_adc_selector(self):
        # RT-19: AGY_ADC_AUTH selects Application Default Credentials; an extra
        # account with a file login must not inherit it. Reviewers unset the same list.
        self.write_agy_config()
        config = self.runtime_config()
        runtime = AntigravityRuntime()
        with patch.dict(os.environ, {"AGY_ADC_AUTH": "true"}):
            primary = runtime.account_env(config, config.primary_account())
            extra = runtime.account_env(config, config.find("a1"))
        self.assertEqual(primary.get("AGY_ADC_AUTH"), "true")
        self.assertNotIn("AGY_ADC_AUTH", extra)
        from cli_subagents.agy_review.reviewer import reviewer_env
        from cli_subagents.runtimes.antigravity import GOOGLE_LOGIN_ENV

        env = reviewer_env({"unset_env": [*GOOGLE_LOGIN_ENV]}, base={"AGY_ADC_AUTH": "true", "PATH": "p"})
        self.assertNotIn("AGY_ADC_AUTH", env)

    def test_launch_rejects_oversized_windows_command_line_before_start(self):
        # RT-34, launch level: an emoji-heavy prompt is refused on the win32 branch, a normal one launches.
        self.write_agy_config()
        config = self.runtime_config()
        account = config.primary_account()
        spec = JobSpec("test-job", "antigravity", "task", str(self.project), access="full")
        runtime = AntigravityRuntime()
        with patch("cli_subagents.runtimes.antigravity._on_windows", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Windows command line"):
                runtime.launch(config, account, spec, "\U0001f600" * 17_000, {})
            launch = runtime.launch(config, account, spec, "task", {})
        self.assertTrue(launch.argv[-1].endswith("task"))

    def test_logged_in_check_by_file_name(self):
        self.write_agy_config()
        runtime = AntigravityRuntime()
        account = self.runtime_config().find("a1")
        self.assertFalse(runtime.logged_in(account))
        self.assertFalse(runtime.auth_status(self.runtime_config(), account)["loggedIn"])
        other = self.homes / "a1" / ".gemini" / "antigravity-cli" / "auth" / "antigravity-oauth-token.json"
        other.parent.mkdir(parents=True)
        other.write_text("x", encoding="utf-8")
        self.assertTrue(runtime.logged_in(account))
        other.unlink()
        self.log_in("a1")
        self.assertTrue(runtime.auth_status(self.runtime_config(), account)["loggedIn"])


class SharedSetupTests(AgyHome):
    def setUp(self):
        super().setUp()
        g = self.gemini
        (g / "GEMINI.md").write_text("rules", encoding="utf-8")
        (g / "config" / "rules").mkdir(parents=True)
        (g / "config" / "rules" / "r.md").write_text("r", encoding="utf-8")
        (g / "config" / "skills" / "s1").mkdir(parents=True)
        (g / "config" / "skills" / "s1" / "SKILL.md").write_text("s", encoding="utf-8")
        (g / "config" / "hooks.json").write_text("{}", encoding="utf-8")
        (g / "config" / "config.json").write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
        (g / "antigravity-cli" / "settings.json").write_text(json.dumps({"modelProvider": "vertex"}), encoding="utf-8")
        for plugin in ("p1", "cli-subagents"):
            (g / "antigravity-cli" / "plugins" / plugin).mkdir(parents=True)
        servers = {
            "tool": {"command": "node", "args": ["tool.js"]},
            "cli-subagents": {"command": str(self.root / "csa.exe"), "args": ["mcp", "--host", "antigravity", "--neutral"]},
        }
        (g / "config" / "mcp_config.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
        self.write_agy_config()

    def prepare(self, config=None):
        config = config or self.runtime_config()
        spec = JobSpec(job_id="probe", runtime="antigravity", prompt="", cwd=str(self.project))
        return AntigravityRuntime().prepare(config, config.find("a1"), spec)

    def test_links_shared_setup_and_skips_identity_settings(self):
        report = self.prepare()
        account = self.homes / "a1" / ".gemini"
        self.assertTrue(os.path.samefile(account / "GEMINI.md", self.gemini / "GEMINI.md"))
        # hooks.json and settings.json are written for the folder: the user's content plus the review gate.
        hooks = json.loads((account / "config" / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("cli-subagents-review", hooks)
        self.assertTrue(report["review_gate"])
        self.assertTrue((account / "config" / "config.json").is_file())
        self.assertTrue((account / "config" / "rules" / "r.md").is_file())
        self.assertTrue((account / "config" / "skills" / "s1" / "SKILL.md").is_file())
        self.assertTrue((account / "antigravity-cli" / "plugins" / "p1").is_dir())
        self.assertFalse((account / "antigravity-cli" / "plugins" / "cli-subagents").exists())
        settings = json.loads((account / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings, {"toolPermission": "request-review"})  # modelProvider is not shared
        self.assertTrue(any("modelProvider" in item for item in report["warnings"]), report)
        self.assertIn("config/rules", report["linked"])
        # The primary setup itself is never changed.
        self.assertFalse(is_link(self.gemini / "config" / "rules"))
        # A later sync removes what it no longer shares, and only that.
        (self.gemini / "config" / "skills" / "s1" / "SKILL.md").unlink()
        (self.gemini / "config" / "skills" / "s1").rmdir()
        report = self.prepare()
        self.assertIn("config/skills/s1", report["removed"])
        self.assertTrue((account / "config" / "rules" / "r.md").is_file())

    def test_account_sync_writes_only_the_users_mcp_servers(self):
        self.assertFalse(self.prepare()["parent_channel"])
        path = self.homes / "a1" / ".gemini" / "config" / "mcp_config.json"
        servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(sorted(servers), ["tool"])
        # The primary file stays as the user wrote it.
        primary = json.loads((self.gemini / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertNotIn("csa-parent", primary["mcpServers"])
        self.assertEqual(primary["mcpServers"]["cli-subagents"]["args"], ["mcp", "--host", "antigravity", "--neutral"])

    def test_existing_mcp_config_is_kept_once(self):
        path = self.homes / "a1" / ".gemini" / "config" / "mcp_config.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"mcpServers": {"mine": {"command": "x"}}}), encoding="utf-8")
        self.prepare()
        backup = path.with_name("mcp_config.json.before-cli-subagents")
        self.assertIn("mine", backup.read_text(encoding="utf-8"))

class AntigravityJobTests(AgyHome):
    def check_overlapping_workers(self, cap, override=None, delegate=False):
        self.write_agy_config(extra=f"primary_max_jobs = {cap}")
        if delegate:
            path = self.home / "config.toml"
            path.write_text("max_depth = 2\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        second_project = self.root / "second-project"
        second_project.mkdir()
        first = jobs.create_job(runtime="antigravity", prompt="read MCP after the other job", cwd=str(self.project),
                                host="claude", start=False)
        second = jobs.create_job(runtime="antigravity", prompt="read MCP now", cwd=str(second_project),
                                 host="claude", start=False, override=override)
        runner = Runner(first["job_id"])
        config = self.runtime_config()
        probe = JobSpec("probe", "antigravity", "", str(self.project))
        pump = runner._pump
        barrier = self.root / "load-mcp"

        def collect(_primary, cwd):
            return mcp_translate.Collected(servers={f"server-{Path(cwd).name}": {"command": "fake-server"}})

        def run_second_and_sync(*args):
            try:
                self.assertIsNone(args[0].poll())
                self.assertEqual(Runner(second["job_id"]).run(), 0, jobs.read_status(second["job_id"]))
                self.assertFalse(AntigravityRuntime().prepare(config, config.primary_account(), probe)["parent_channel"])
                self.assertIsNone(args[0].poll())
            finally:
                barrier.touch()
            return pump(*args)

        with (
            patch.dict(os.environ, FAKE_AGY_MCP_BARRIER=str(barrier)),
            patch.object(mcp_translate, "collect_servers", side_effect=collect),
            patch.object(runner, "_pump", side_effect=run_second_and_sync),
            patch("cli_subagents.runtimes.antigravity.file_lock", side_effect=lambda path, timeout: file_lock(path, timeout=0)),
        ):
            self.assertEqual(runner.run(), 0, jobs.read_status(first["job_id"]))
        for job, project in ((first, self.project), (second, second_project)):
            job_id = job["job_id"]
            self.assertEqual(jobs.read_status(job_id)["account"], "primary")
            servers = json.loads(jobs.read_result(job_id)["result"])
            self.assertEqual(sorted(servers), ["csa-parent", f"server-{project.name}", *(["subagents"] if delegate else [])])
            self.assertEqual(servers["csa-parent"]["args"][-2:], ["--worker", job_id])
            if delegate:
                # Each worker's helper tools act for its own job: helpers check that job's access and folders.
                self.assertEqual(servers["subagents"]["env"]["CLI_SUBAGENTS_JOB_ID"], job_id)

    def test_two_workers_run_concurrently_with_two_account_slots(self):
        self.check_overlapping_workers(cap=2)

    def test_two_delegating_workers_on_one_account_each_get_their_own_helper_tools(self):
        self.check_overlapping_workers(cap=2, delegate=True)

    def test_override_and_account_sync_cannot_change_a_workers_mcp_config(self):
        self.check_overlapping_workers(cap=1, override="Allow a second Antigravity job for this test")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git_in_a_worker_home_uses_your_git_identity(self):
        # Jobs 20261129-143510-d3fcec and seven more: `git commit` in a worker failed with
        # "Author identity unknown", because HOME is the worker's own folder.
        self.write_agy_config()
        own = self.user_home / ".gitconfig"
        own.write_text(
            "[user]\n\tname = Someone\n\temail = someone@example.com\n\tsigningkey = SOMEKEY\n"
            "[credential]\n\thelper = secret-helper\n"
            '[url "https://rewritten.invalid/"]\n\tinsteadOf = gh:\n'
            "[alias]\n\tco = secret-alias\n",
            encoding="utf-8",
        )
        config = self.runtime_config()
        spec = JobSpec("20261201-000000-abcdef", "antigravity", "task", str(self.project))
        with patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1"}), \
                AntigravityRuntime().prepare_attempt(config, config.primary_account(), spec) as prepared:
            worker = Path(prepared["worker_home"])
            worker_config = (worker / ".gitconfig").read_text(encoding="utf-8")
            # Only the identity keys are copied in: no include.path out of the sandbox, and
            # nothing that could run a helper, rewrite a URL or alias a command in the worker.
            self.assertNotIn("include", worker_config)
            self.assertNotIn(str(self.user_home), worker_config)
            for leaked in ("secret-helper", "rewritten.invalid", "secret-alias", "credential", "insteadOf", "alias"):
                self.assertNotIn(leaked, worker_config)
            env = {**os.environ, "HOME": str(worker), "USERPROFILE": str(worker)}
            for key in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME"):
                env.pop(key, None)

            def git(*args):
                return subprocess.run(["git", *args], cwd=self.project, env=env, capture_output=True, text=True,
                                      check=True).stdout.strip()

            self.assertEqual((git("config", "user.name"), git("config", "user.email"), git("config", "user.signingkey")),
                             ("Someone", "someone@example.com", "SOMEKEY"))
            unset = subprocess.run(["git", "config", "credential.helper"], cwd=self.project, env=env,
                                   capture_output=True, text=True)
            self.assertNotEqual(unset.returncode, 0)
            git("config", "--global", "user.email", "changed@example.com")
            self.assertEqual(git("config", "user.email"), "changed@example.com")
        self.assertNotIn("changed", own.read_text(encoding="utf-8"))

    def write_worker_gitconfig(self, xdg=None):
        worker = self.root / "worker-gitconfig"
        worker.mkdir(exist_ok=True)
        with patch.dict(os.environ, {"USERPROFILE": str(self.user_home)}):
            if xdg is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = str(xdg)
            _write_git_config(worker)
        target = worker / ".gitconfig"
        return target.read_text(encoding="utf-8") if target.is_file() else ""

    def git_file_value(self, path, key):
        done = subprocess.run(["git", "config", "--no-includes", "--file", str(path), "-z", "--get", key],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        return done.returncode, done.stdout[:-1] if done.stdout.endswith("\0") else done.stdout

    def test_worker_git_config_copies_only_identity_keys(self):
        included = self.user_home / "included.ini"
        included.write_text("[user]\n\tname = Included Name\n", encoding="utf-8")
        (self.user_home / ".gitconfig").write_text(
            "[user]\n\tname = Synth Name\n\temail = synth@example.com\n\tsigningkey = SYNTHKEY123\n"
            "\tsigningprogram = nope\n[credential]\n\thelper = secret-helper\n"
            '[url "https://rewritten.invalid/"]\n\tinsteadOf = gh:\n[alias]\n\tco = secret-alias\n'
            f'[include]\n\tpath = {included.as_posix()}\n'
            '[includeIf "gitdir:/synth/"]\n\tpath = /synth/conditional\n'
            "[gpg]\n\tprogram = /synth/signing-program\n[commit]\n\tgpgsign = true\n",
            encoding="utf-8",
        )
        content = self.write_worker_gitconfig()
        for kept in ("Synth Name", "synth@example.com", "SYNTHKEY123"):
            self.assertIn(kept, content)
        for dropped in ("secret-helper", "credential", "rewritten.invalid", "insteadOf", "secret-alias",
                        "alias", "include", "path =", "/synth", "signing-program", "gpgsign", "signingprogram",
                        "Included Name", str(self.user_home)):
            self.assertNotIn(dropped, content)

    def test_worker_git_config_reads_xdg_and_user_file_wins(self):
        xdg = self.root / "xdg"
        (xdg / "git").mkdir(parents=True)
        (xdg / "git" / "config").write_text(
            "[user]\n\tname = Xdg Name\n\temail = xdg@example.com\n\tsigningkey = XDGKEY\n[credential]\n\thelper = xdg-helper\n",
            encoding="utf-8",
        )
        (self.user_home / ".gitconfig").write_text("[user]\n\tname = User Name\n", encoding="utf-8")
        content = self.write_worker_gitconfig(xdg=xdg)
        self.assertIn("User Name", content)
        self.assertNotIn("Xdg Name", content)  # ~/.gitconfig is read after the XDG file, so it wins
        self.assertIn("xdg@example.com", content)
        self.assertIn("XDGKEY", content)
        self.assertNotIn("xdg-helper", content)

    def test_worker_git_config_missing_files_is_ok(self):
        content = self.write_worker_gitconfig(xdg=self.root / "no-such-xdg")
        self.assertEqual(content.strip(), "")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_worker_git_config_quoted_and_escaped_values_match_git(self):
        source = self.user_home / ".gitconfig"
        source.write_text(
            '[user]\n\tname = "  A\\tB \\"Q\\"  "\n\temail = plain@example.com ; a comment\n\tsigningkey = KEY\\\\1\n',
            encoding="utf-8",
        )
        self.write_worker_gitconfig()
        worker = self.root / "worker-gitconfig" / ".gitconfig"
        for key in ("user.name", "user.email", "user.signingkey"):
            self.assertEqual(self.git_file_value(worker, key), self.git_file_value(source, key), key)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_worker_git_config_empty_value_in_later_file_clears_xdg(self):
        xdg = self.root / "xdg"
        (xdg / "git").mkdir(parents=True)
        (xdg / "git" / "config").write_text(
            "[user]\n\tname = Xdg Name\n\temail = xdg@example.com\n\tsigningkey = XDGKEY\n", encoding="utf-8")
        (self.user_home / ".gitconfig").write_text("[user]\n\tname =\n\temail = user@example.com\n", encoding="utf-8")
        self.write_worker_gitconfig(xdg=xdg)
        worker = self.root / "worker-gitconfig" / ".gitconfig"
        # An empty value in ~/.gitconfig is present-and-empty: it clears the XDG name, as in git.
        self.assertEqual(self.git_file_value(worker, "user.name"), (0, ""))
        self.assertEqual(self.git_file_value(worker, "user.email"), (0, "user@example.com"))
        self.assertEqual(self.git_file_value(worker, "user.signingkey"), (0, "XDGKEY"))

    def test_worker_git_config_malformed_file_yields_no_identity(self):
        (self.user_home / ".gitconfig").write_text("[user\n\tname = Broken\n", encoding="utf-8")
        self.assertEqual(self.write_worker_gitconfig().strip(), "")

    def test_worker_git_config_without_resolved_git_writes_nothing_and_runs_no_subprocess(self):
        # X-1: git is resolved once via find_program; unresolved means fail-safe
        # (no identity, and not even a probe subprocess against a bare "git").
        (self.user_home / ".gitconfig").write_text("[user]\n\tname = Synth Name\n", encoding="utf-8")
        worker = self.root / "worker-nogit-resolved"
        worker.mkdir()
        with patch.dict(os.environ, {"USERPROFILE": str(self.user_home)}), \
                patch.object(antigravity_runtime, "find_program", return_value=None) as find_git, \
                patch.object(antigravity_runtime.subprocess, "run") as run:
            os.environ.pop("XDG_CONFIG_HOME", None)
            _write_git_config(worker)
        find_git.assert_called_once_with("git")
        run.assert_not_called()
        self.assertFalse((worker / ".gitconfig").exists())

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_worker_git_config_resolves_git_once_to_an_absolute_path(self):
        (self.user_home / ".gitconfig").write_text(
            "[user]\n\tname = Synth Name\n\temail = synth@example.com\n", encoding="utf-8")
        worker = self.root / "worker-git-resolved"
        worker.mkdir()
        calls = []

        def fake_find(name):
            calls.append(name)
            return find_program(name)

        with patch.dict(os.environ, {"USERPROFILE": str(self.user_home)}), \
                patch.object(antigravity_runtime, "find_program", side_effect=fake_find), \
                patch.object(antigravity_runtime.subprocess, "run", wraps=subprocess.run) as run:
            os.environ.pop("XDG_CONFIG_HOME", None)
            _write_git_config(worker)
        self.assertEqual(calls, ["git"])
        self.assertIn("Synth Name", (worker / ".gitconfig").read_text(encoding="utf-8"))
        argv0s = [call.args[0][0] for call in run.call_args_list]
        self.assertTrue(argv0s)
        for argv0 in argv0s:  # never a bare name the current folder could plant
            self.assertTrue(os.path.isabs(argv0), argv0)

    def test_worker_git_config_without_git_writes_nothing(self):
        (self.user_home / ".gitconfig").write_text("[user]\n\tname = Synth Name\n", encoding="utf-8")
        worker = self.root / "worker-nogit"
        worker.mkdir()
        with patch.dict(os.environ, {"USERPROFILE": str(self.user_home)}), \
                patch("cli_subagents.runtimes.antigravity.subprocess.run", side_effect=FileNotFoundError):
            os.environ.pop("XDG_CONFIG_HOME", None)
            _write_git_config(worker)
        self.assertFalse((worker / ".gitconfig").exists())

    def test_job_runs_on_the_signed_in_account(self):
        status = self.run_job(model="gemini-test")
        self.assertEqual((status["outcome"], status["account"]), ("success", "primary"), status)
        self.assertEqual(jobs.read_result(status["job_id"])["result"], "gemini done")
        record = self.records()[-1]
        argv = record["argv"]
        self.assertEqual(argv[argv.index("--mode") + 1], "accept-edits")
        self.assertTrue(argv[-1].startswith("--print=") and argv[-1].endswith("task"))
        # The primary uses its keyring login and a private config folder for the parent channel.
        self.assertIn(WORKER_TOOLS_NOTE.strip(), argv[-1])
        worker = Path(record["env"]["HOME"])
        self.assertEqual(worker.parent, jobs.job_dir(status["job_id"]))
        self.assertFalse(worker.exists())
        self.assertNotIn("SSH_CONNECTION", record["env"])
        self.assertFalse((self.gemini / "config" / "hooks.json").exists())  # the user's own ~/.gemini is left alone

    def test_read_access_uses_plan_mode_and_resume(self):
        first = self.run_job(prompt="a", access="read")
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("--mode") + 1], "plan")
        self.run_job(prompt="b", resume_job=first["job_id"])
        argv = self.records()[-1]["argv"]
        self.assertEqual(argv[argv.index("--conversation") + 1], "conv-1")

    def test_failover_off_runs_unpinned_jobs_on_the_primary(self):
        self.write_agy_config(accounts=("a1",))
        self.log_in("a1")
        self.assertEqual(self.run_job()["account"], "primary")

    def test_pinned_extra_account_runs_in_its_own_home_with_a_channel(self):
        self.write_agy_config(accounts=("a1",))
        self.log_in("a1")
        status = self.run_job(account="a1")
        self.assertEqual((status["outcome"], status["account"]), ("success", "a1"), status)
        record = self.records()[-1]
        folder = record["env"]["HOME"]
        self.assertEqual(Path(folder).parent, jobs.job_dir(status["job_id"]))
        self.assertEqual((record["env"]["HOME"], record["env"]["USERPROFILE"]), (folder, folder))
        self.assertTrue(all(record["env"].get(key) for key in SSH_KEYS))
        self.assertIn(WORKER_TOOLS_NOTE.strip(), record["argv"][-1])
        self.assertTrue((self.homes / "a1" / TOKEN).is_file())

    def test_extra_account_without_login_ends_at_once(self):
        self.write_agy_config(accounts=("a1",))
        started = time.monotonic()
        status = self.run_job(account="a1")
        self.assertEqual(status["outcome"], "auth", status)
        self.assertIn("csa accounts login a1 --runtime antigravity", status["message"])
        self.assertEqual(self.records(), [])  # agy never started
        self.assertLess(time.monotonic() - started, 30)

    def test_login_prompt_on_stderr_stops_the_run_early(self):
        os.environ["FAKE_AGY_SCENARIO"] = "login_prompt"  # the fake then waits 60 s like agy
        started = time.monotonic()
        status = self.run_job()
        self.assertEqual(status["outcome"], "auth", status)
        self.assertIn("Authentication required", status["message"])
        self.assertLess(time.monotonic() - started, 40)

    def test_login_prompt_for_an_extra_account_names_the_login_command(self):
        self.write_agy_config(accounts=("a1",))
        # A tolerant check passes on a fallback name, but agy still wants a login.
        (self.homes / "a1" / ".gemini").mkdir(parents=True)
        (self.homes / "a1" / ".gemini" / "google_accounts.json").write_text("{}", encoding="utf-8")
        status = self.run_job(account="a1")
        self.assertEqual(status["outcome"], "auth", status)
        self.assertIn("csa accounts login a1 --runtime antigravity", status["message"])

    def test_on_limit_fails_over_with_the_partial_output(self):
        self.write_agy_config(accounts=("a1", "a2"), failover="on-limit", extra="include_primary = false")
        self.log_in("a1")
        self.log_in("a2")
        os.environ["FAKE_AGY_LIMITED"] = "a1"
        status = self.run_job()
        self.assertEqual((status["outcome"], status["account"]), ("success", "a2"), status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["a1", "a2"])
        self.assertIn("half done on a1", self.records()[-1]["argv"][-1])
        self.assertIn("cooldown_until", accounts.load_usage("antigravity")["a1"])
        # The next unpinned job skips the cooling account.
        os.environ.pop("FAKE_AGY_LIMITED")
        self.assertEqual(self.run_job()["account"], "a2")

    def test_on_limit_skips_an_account_without_login(self):
        self.write_agy_config(accounts=("a1", "a2"), failover="on-limit", extra="include_primary = false")
        self.log_in("a2")
        status = self.run_job()
        self.assertEqual((status["outcome"], status["account"]), ("success", "a2"), status)
        self.assertTrue(any("a1" in warning for warning in status["warnings"]), status)

    def test_quota_on_primary_without_failover_sets_no_cooldown(self):
        self.write_agy_config(accounts=(), failover="off")
        os.environ["FAKE_AGY_SCENARIO"] = "quota"
        self.assertEqual(self.run_job()["outcome"], "usage_limit")
        self.assertNotIn("cooldown_until", accounts.load_usage("antigravity").get("primary", {}))


class AccountCommandTests(AgyHome):
    def csa(self, *argv):
        output = io.StringIO()
        with patch("cli_subagents.cli.subprocess.call", return_value=0) as call, contextlib.redirect_stdout(output):
            code = cli.main(list(argv))
        return code, output.getvalue(), call

    def test_add_prints_the_risk_note_and_opens_the_login_in_the_account_env(self):
        self.write_agy_config(accounts=())
        code, out, call = self.csa("accounts", "add", "g2", "--runtime", "antigravity")
        self.assertEqual(code, 0, out)
        self.assertIn("own risk", out)
        self.assertIn("antigravity.google/docs/faq", out)
        folder = Path(self.home / "homes" / "antigravity" / "g2")
        self.assertEqual([account.name for account in self.runtime_config().accounts], ["g2"])
        argv, kwargs = call.call_args[0][0], call.call_args[1]
        self.assertEqual(argv, json.loads(os.environ["CLI_SUBAGENTS_AGY_COMMAND"]))
        self.assertEqual(Path(kwargs["env"]["HOME"]), folder)
        self.assertEqual(Path(kwargs["env"]["USERPROFILE"]), folder)
        self.assertTrue(kwargs["env"].get("SSH_CONNECTION"))
        self.assertEqual(Path(kwargs["cwd"]), folder)
        self.assertIn("paste the code", out)

    def test_login_disable_reset_and_no_login(self):
        self.write_agy_config(accounts=())
        code, out, call = self.csa("accounts", "add", "g3", "--runtime", "antigravity", "--no-login")
        self.assertEqual(code, 0, out)
        call.assert_not_called()
        self.assertIn("csa accounts login g3 --runtime antigravity", out)
        code, out, call = self.csa("accounts", "login", "g3", "--runtime", "antigravity")
        self.assertEqual(code, 0, out)
        self.assertTrue(call.call_args[1]["env"].get("SSH_TTY"))
        self.assertEqual(self.csa("accounts", "disable", "g3", "--runtime", "antigravity")[0], 0)
        self.assertFalse(self.runtime_config().find("g3").enabled)
        accounts.set_cooldown("antigravity", "g3", time.time() + 600, "limit")
        code, out, _call = self.csa("accounts", "reset", "g3", "--runtime", "antigravity")
        self.assertIn("cooldown cleared", out)

    def test_account_report_lists_every_account(self):
        self.write_agy_config(accounts=("a1", "a2"))
        self.log_in("a1")
        (self.home / "config.toml").write_text(
            (self.home / "config.toml").read_text(encoding="utf-8") + "enabled = false\n", encoding="utf-8"
        )
        report = tools.account_report("antigravity")
        entries = {entry["name"]: entry for entry in report["accounts"]}
        self.assertEqual(list(entries), ["primary", "a1", "a2"])
        self.assertTrue(entries["a1"]["auth"]["loggedIn"])
        self.assertFalse(entries["a2"]["auth"]["loggedIn"])
        self.assertFalse(entries["a2"]["enabled"])
        self.assertEqual(entries["a1"]["home"], str(self.homes / "a1"))

    def test_setup_registers_an_antigravity_folder(self):
        self.write_agy_config(accounts=())
        runtime, name, folder = setup.parse_account(f"antigravity:g4={self.root / 'g4'}")
        self.assertEqual((runtime, name), ("antigravity", "g4"))
        config = load_config()
        with self.assertRaises(ValueError):
            setup.register_account(config, "antigravity", "me", Path.home())
        self.assertEqual(setup.register_account(config, "antigravity", "g4", folder)[0], "added")


if __name__ == "__main__":
    unittest.main()
