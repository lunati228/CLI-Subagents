import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from cli_subagents import cli, setup, tools
from cli_subagents.config import default_primary, load_config, save_config
from cli_subagents.runtimes.claude import ClaudeRuntime

FAKE_HOST = Path(__file__).with_name("fake_host.py")


class SetupBase(unittest.TestCase):
    """Throwaway CLI Subagents home and host config folders, with fake claude, codex and agy."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name).resolve()
        self.claude_dir = self.root / "claude-main"
        self.codex_dir = self.root / "codex-main"
        self.agy_dir = self.root / "agy-main"
        for folder in (self.claude_dir, self.codex_dir, self.agy_dir):
            folder.mkdir()
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.csa = bin_dir / ("csa.exe" if os.name == "nt" else "csa")
        self.csa.touch()
        # The installed Windows console entry point removes the .exe suffix from argv[0].
        self.enterContext(patch.object(sys, "argv", [str(self.csa.with_suffix(""))]))
        self.log = self.root / "host-log.jsonl"
        fake = lambda kind: json.dumps([sys.executable, str(FAKE_HOST), kind])
        self._env = patch.dict(os.environ, {
            "CLI_SUBAGENTS_HOME": str(self.root / "csa"),
            "CLAUDE_CONFIG_DIR": str(self.claude_dir),
            "CODEX_HOME": str(self.codex_dir),
            "FAKE_AGY_HOME": str(self.agy_dir),
            "FAKE_HOST_LOG": str(self.log),
            "LOCALAPPDATA": str(self.root / "local-appdata"),
            "ProgramFiles": str(self.root / "program-files"),
            "CLI_SUBAGENTS_CLAUDE_COMMAND": fake("claude"),
            "CLI_SUBAGENTS_CODEX_COMMAND": fake("codex"),
            "CLI_SUBAGENTS_AGY_COMMAND": fake("agy"),
        })
        self._env.start()
        # Antigravity has no CODEX_HOME-style override; keep setup's file writes temporary too.
        self._primary = patch("cli_subagents.config.default_primary", side_effect=lambda runtime:
                              self.agy_dir if runtime == "antigravity" else default_primary(runtime))
        self._primary.start()
        # The real sandbox install downloads about 540 MB; tests/test_sandbox_install.py covers it with a fake release.
        self._sandbox = patch("cli_subagents.sandbox.install.state", return_value=("off", "turned off in these tests"))
        self._sandbox.start()
        # The temp folder may sit under the real home; a separate home keeps the relay inbox rule out by default.
        (self.root / "home").mkdir()
        self._home = patch.object(Path, "home", return_value=self.root / "home")
        self._home.start()
        os.environ.pop("FAKE_HOST_FAIL", None)

    def tearDown(self):
        self._home.stop()
        self._sandbox.stop()
        self._primary.stop()
        self._env.stop()
        self._temp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["setup", *args])
        return code, out.getvalue()

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def plugins(self, folder):
        path = folder / "fake_plugins.json"
        return json.loads(path.read_text(encoding="utf-8"))["plugins"] if path.exists() else {}


class PluginInstallTests(SetupBase):
    def test_antigravity_registers_mcp_even_when_the_remote_install_would_fail(self):
        os.environ["FAKE_HOST_FAIL"] = "install"
        target = self.agy_dir / "config" / "mcp_config.json"
        target.parent.mkdir()
        other = {"command": "node", "args": ["other.js"]}
        original = {"mcpServers": {"other": other}, "elsewhere": 42}
        target.write_text(json.dumps(original), encoding="utf-8")
        before = target.read_bytes()

        code, out = self.run_cli("--host", "antigravity")
        self.assertEqual(code, 0, out)
        expected = {"command": str(self.csa), "args": ["mcp", "--host", "antigravity", "--neutral"]}
        self.assertEqual(json.loads(target.read_bytes()), {
            "mcpServers": {"other": other, "cli-subagents": expected}, "elsewhere": 42,
        })
        backup, = target.parent.glob(target.name + ".csa-backup-*")
        self.assertEqual(backup.read_bytes(), before)
        self.assertFalse(any(call["kind"] == "agy" for call in self.calls()))

        original_mtime = target.stat().st_mtime_ns
        code, out = self.run_cli("--host", "antigravity")
        self.assertEqual(code, 0, out)
        self.assertEqual(target.stat().st_mtime_ns, original_mtime)
        self.assertEqual(list(target.parent.glob(target.name + ".csa-backup-*")), [backup])

    def test_antigravity_leaves_malformed_mcp_config_alone(self):
        target = self.agy_dir / "config" / "mcp_config.json"
        target.parent.mkdir()
        for invalid in (b'{', b'{"mcpServers": []}'):
            with self.subTest(invalid=invalid):
                target.write_bytes(invalid)
                code, out = self.run_cli("--host", "antigravity")
                self.assertEqual(code, 1, out)
                self.assertIn("mcp_config.json", out)
                self.assertEqual(target.read_bytes(), invalid)

    def test_claude_installs_through_its_terminal_commands_into_the_config_dir(self):
        code, out = self.run_cli("--host", "claude")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.plugins(self.claude_dir), {"cli-subagents@cli-subagents": True})
        changing = [c["argv"] for c in self.calls() if c["kind"] == "claude" and "list" not in c["argv"] and "auth" not in c["argv"]]
        self.assertEqual(changing, [
            ["plugin", "marketplace", "add", "lunati228/CLI-Subagents"],
            ["plugin", "install", "cli-subagents@cli-subagents"],
        ])
        self.assertTrue(all(c["folder"] == str(self.claude_dir) for c in self.calls()))
        self.assertIn("Restart Claude Code", out)
        self.assertIn("Claude Code reports no login", out)
        self.assertFalse((self.claude_dir / "settings.json").exists())

    def test_second_run_is_a_no_op(self):
        self.run_cli("--host", "claude", "--host", "codex")
        self.log.unlink()
        (self.claude_dir / "logged_in").touch()
        (self.codex_dir / "logged_in").touch()
        code, out = self.run_cli("--host", "claude", "--host", "codex")
        self.assertEqual(code, 0, out)
        self.assertIn("already installed and enabled", out)
        self.assertNotIn("Restart", out)
        self.assertTrue(all("list" in c["argv"] or "status" in c["argv"] for c in self.calls()))

    def test_disabled_claude_plugin_is_enabled(self):
        state = {"marketplaces": ["cli-subagents"], "plugins": {"cli-subagents@cli-subagents": False}}
        (self.claude_dir / "fake_plugins.json").write_text(json.dumps(state), encoding="utf-8")
        code, out = self.run_cli("--host", "claude")
        self.assertEqual(code, 0, out)
        self.assertIn("claude plugin enable cli-subagents@cli-subagents", out)
        self.assertEqual(self.plugins(self.claude_dir), {"cli-subagents@cli-subagents": True})

    def test_codex_skips_marketplace_add_when_it_exists(self):
        state = {"marketplaces": ["cli-subagents"], "plugins": {}}
        (self.codex_dir / "fake_plugins.json").write_text(json.dumps(state), encoding="utf-8")
        code, out = self.run_cli("--host", "codex")
        self.assertEqual(code, 0, out)
        changing = [c["argv"] for c in self.calls() if c["kind"] == "codex" and "list" not in c["argv"] and "status" not in c["argv"]]
        self.assertEqual(changing, [["plugin", "add", "cli-subagents@cli-subagents"]])
        self.assertIn("Start a new Codex session", out)

    @unittest.skipUnless(os.name == "nt", "Windows Antigravity app install path")
    def test_auto_setup_detects_a_fresh_windows_desktop_install_without_agy(self):
        app = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "antigravity" / "Antigravity.exe"
        app.parent.mkdir(parents=True)
        app.touch()
        with patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.find_binary", return_value=None):
            code, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertTrue((self.agy_dir / "config" / "mcp_config.json").is_file())
        self.assertTrue((self.agy_dir / "config" / "plugins" / "cli-subagents-relays" / "plugin.json").is_file())
        self.assertFalse(any(call["kind"] == "agy" for call in self.calls()))

    def test_dry_run_changes_nothing(self):
        (self.root / "acct").mkdir()
        code, out = self.run_cli("--dry-run", "--account", f"max-2={self.root / 'acct'}")
        self.assertEqual(code, 0, out)
        self.assertIn("dry run", out)
        for text in ("would run `claude plugin marketplace add lunati228/CLI-Subagents`",
                     "would run `codex plugin add cli-subagents@cli-subagents`",
                     "Antigravity: would register the MCP server",
                     "would register and sync"):
            self.assertIn(text, out)
        for folder in (self.claude_dir, self.codex_dir, self.agy_dir):
            self.assertFalse((folder / "fake_plugins.json").exists())
        self.assertFalse((self.agy_dir / "config").exists())
        self.assertFalse((self.root / "csa" / "config.toml").exists())
        self.assertEqual(list((self.root / "acct").iterdir()), [])

    def test_failed_codex_install_is_reported_with_the_mcp_fallback(self):
        os.environ["FAKE_HOST_FAIL"] = "add"
        code, out = self.run_cli("--host", "codex")
        self.assertEqual(code, 1)
        self.assertIn("failed on purpose", out)
        self.assertIn("codex mcp add cli-subagents -- csa mcp", out)

    def test_auto_uses_only_installed_hosts(self):
        with patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.find_binary", return_value=None), \
             patch("cli_subagents.runtimes.codex.CodexRuntime.find_binary", return_value=None):
            code, out = self.run_cli()
        self.assertEqual(code, 0, out)
        self.assertEqual({c["kind"] for c in self.calls()}, {"claude"})


class SettingsRouteTests(SetupBase):
    def settings(self):
        return json.loads((self.claude_dir / "settings.json").read_text(encoding="utf-8"))

    def test_missing_claude_binary_declares_the_plugin_in_settings(self):
        original = {"model": "opus", "enabledPlugins": {"other@market": True},
                    "extraKnownMarketplaces": {"market": {"source": {"source": "github", "repo": "o/r"}}}, "hooks": {"x": []}}
        (self.claude_dir / "settings.json").write_text(json.dumps(original), encoding="utf-8")
        with patch.object(ClaudeRuntime, "find_binary", return_value=None):
            code, out = self.run_cli("--host", "claude")
        self.assertEqual(code, 0, out)
        data = self.settings()
        self.assertEqual(data["model"], "opus")
        self.assertEqual(data["hooks"], {"x": []})
        self.assertEqual(data["enabledPlugins"], {"other@market": True, "cli-subagents@cli-subagents": True})
        self.assertEqual(data["extraKnownMarketplaces"]["cli-subagents"],
                         {"source": {"source": "github", "repo": "lunati228/CLI-Subagents"}})
        self.assertIn("market", data["extraKnownMarketplaces"])
        backups = list(self.claude_dir.glob("settings.json.csa-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), original)
        self.assertIn("Restart Claude Code so it installs", out)
        self.assertEqual(self.calls(), [])
        with patch.object(ClaudeRuntime, "find_binary", return_value=None):
            code, out = self.run_cli("--host", "claude")
        self.assertIn("already declares", out)
        self.assertEqual(len(list(self.claude_dir.glob("settings.json.csa-backup-*"))), 1)

    def test_settings_route_creates_the_file_when_missing(self):
        code, out = self.run_cli("--host", "claude", "--claude-route", "settings")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.settings()["enabledPlugins"], {"cli-subagents@cli-subagents": True})

    def test_settings_route_rejects_a_different_source_for_the_same_marketplace_name(self):
        original = {"extraKnownMarketplaces": {"cli-subagents": {"source": {"source": "github", "repo": "someone/fork"}}},
                    "enabledPlugins": {}}
        path = self.claude_dir / "settings.json"
        path.write_text(json.dumps(original), encoding="utf-8")
        with patch.object(ClaudeRuntime, "find_binary", return_value=None):
            code, out = self.run_cli("--host", "claude", "--claude-route", "settings")
        self.assertEqual(code, 1, out)
        self.assertIn("different source", out)
        self.assertEqual(path.read_text(encoding="utf-8"), json.dumps(original))
        data = self.settings()
        self.assertEqual(data["extraKnownMarketplaces"]["cli-subagents"],
                         {"source": {"source": "github", "repo": "someone/fork"}})
        self.assertNotIn("cli-subagents@cli-subagents", data.get("enabledPlugins", {}))
        self.assertEqual(list(self.claude_dir.glob("settings.json.csa-backup-*")), [])

    def _settings_route_with_entry(self, entry):
        path = self.claude_dir / "settings.json"
        original = {"extraKnownMarketplaces": {"cli-subagents": entry}, "enabledPlugins": {}}
        path.write_text(json.dumps(original), encoding="utf-8")
        with patch.object(ClaudeRuntime, "find_binary", return_value=None):
            code, out = self.run_cli("--host", "claude", "--claude-route", "settings")
        return code, out, path, original

    def _fake_local_repo(self, name="local-repo", remote_url=None, config_text=None):
        repo = self.root / name
        (repo / ".git").mkdir(parents=True)
        if config_text is not None:
            (repo / ".git" / "config").write_text(config_text, encoding="utf-8")
        elif remote_url is not None:
            (repo / ".git" / "config").write_text(
                f'[remote "origin"]\n\turl = {remote_url}\n', encoding="utf-8")
        return repo

    def test_settings_route_accepts_a_directory_source_for_this_repo(self):
        # L3: a local checkout registered as a directory marketplace worked on main.
        for name, repo in (
            ("by-remote", self._fake_local_repo(
                "by-remote", "https://github.com/lunati228/CLI-Subagents.git")),
            ("this-repo", Path(setup.__file__).resolve().parents[2]),
        ):
            with self.subTest(name=name):
                entry = {"source": {"source": "directory", "path": str(repo)}}
                code, out, _, _ = self._settings_route_with_entry(entry)
                self.assertEqual(code, 0, out)
                data = self.settings()
                self.assertEqual(data["extraKnownMarketplaces"]["cli-subagents"], entry)
                self.assertIs(data["enabledPlugins"]["cli-subagents@cli-subagents"], True)

    def test_settings_route_accepts_a_git_source_for_this_repo(self):
        for url in (
            "https://github.com/lunati228/CLI-Subagents.git",
            "https://github.com/lunati228/CLI-Subagents",
            "git@github.com:lunati228/CLI-Subagents.git",
            "ssh://git@github.com/lunati228/CLI-Subagents.git",
        ):
            with self.subTest(url=url):
                entry = {"source": {"source": "git", "url": url}}
                code, out, _, _ = self._settings_route_with_entry(entry)
                self.assertEqual(code, 0, out)
                data = self.settings()
                self.assertEqual(data["extraKnownMarketplaces"]["cli-subagents"], entry)
                self.assertIs(data["enabledPlugins"]["cli-subagents@cli-subagents"], True)

    def test_checkout_root_for_file_requires_both_checkout_markers(self):
        # An installed layout (parents[2] = the Python dir) must never self-match.
        site_file = self.root / "python" / "site-packages" / "cli_subagents" / "setup.py"
        self.assertIsNone(setup._checkout_root_for_file(site_file))
        for name, markers in (
            ("both", (True, True)), ("pyproject-only", (True, False)), ("git-only", (False, True)),
        ):
            with self.subTest(name=name):
                root = self.root / f"checkout-{name}"
                (root / "src" / "cli_subagents").mkdir(parents=True)
                if markers[0]:
                    (root / "pyproject.toml").write_text("", encoding="utf-8")
                if markers[1]:
                    (root / ".git").mkdir()
                expected = root if markers == (True, True) else None
                self.assertEqual(setup._checkout_root_for_file(root / "src" / "cli_subagents" / "setup.py"), expected)

    def test_corrupt_git_file_fails_closed_without_crashing(self):
        repo = self.root / "corrupt"
        repo.mkdir()
        (repo / ".git").write_bytes(b"gitdir: bad\x00path")
        entry = {"source": {"source": "directory", "path": str(repo)}}
        self.assertFalse(setup._marketplace_entry_matches(entry))

    def test_settings_route_still_rejects_directory_and_git_sources_for_other_repos(self):
        clone = self._fake_local_repo("subdir-clone", "https://github.com/lunati228/CLI-Subagents.git")
        (clone / "sub").mkdir()
        cases = (
            ("no-remote", {"source": {"source": "directory", "path": str(self._fake_local_repo("no-remote"))}}),
            ("wrong-remote", {"source": {"source": "directory", "path": str(self._fake_local_repo(
                "wrong-remote", "https://github.com/someone/fork.git"))}}),
            ("subdir-of-clone", {"source": {"source": "directory", "path": str(clone / "sub")}}),
            ("fork-origin-upstream-repo", {"source": {"source": "directory", "path": str(self._fake_local_repo(
                "fork-upstream",
                config_text='[remote "origin"]\n\turl = https://github.com/someone/fork.git\n'
                            '[remote "upstream"]\n\turl = https://github.com/lunati228/CLI-Subagents.git\n'))}}),
            ("wrong-git-url", {"source": {"source": "git", "url": "https://github.com/someone/fork.git"}}),
        )
        for name, entry in cases:
            with self.subTest(name=name):
                code, out, path, original = self._settings_route_with_entry(entry)
                self.assertEqual(code, 1, out)
                self.assertIn("different source", out)
                self.assertEqual(path.read_text(encoding="utf-8"), json.dumps(original))
                self.assertNotIn("cli-subagents@cli-subagents", self.settings().get("enabledPlugins", {}))
                self.assertEqual(list(self.claude_dir.glob("settings.json.csa-backup-*")), [])

    def test_settings_route_enables_the_plugin_at_the_requested_source(self):
        original = {"extraKnownMarketplaces": {"cli-subagents": {"source": {"source": "github", "repo": "lunati228/CLI-Subagents"}}},
                    "enabledPlugins": {}}
        path = self.claude_dir / "settings.json"
        path.write_text(json.dumps(original), encoding="utf-8")
        with patch.object(ClaudeRuntime, "find_binary", return_value=None):
            code, out = self.run_cli("--host", "claude", "--claude-route", "settings")
        self.assertEqual(code, 0, out)
        data = self.settings()
        self.assertEqual(data["extraKnownMarketplaces"]["cli-subagents"],
                         {"source": {"source": "github", "repo": "lunati228/CLI-Subagents"}})
        self.assertIs(data["enabledPlugins"]["cli-subagents@cli-subagents"], True)

    def test_failed_cli_install_falls_back_to_settings(self):
        os.environ["FAKE_HOST_FAIL"] = "install"
        code, out = self.run_cli("--host", "claude")
        self.assertEqual(code, 0, out)
        self.assertIn("failed on purpose", out)
        self.assertTrue(self.settings()["enabledPlugins"]["cli-subagents@cli-subagents"])

    def test_cli_route_does_not_fall_back(self):
        os.environ["FAKE_HOST_FAIL"] = "install"
        code, out = self.run_cli("--host", "claude", "--claude-route", "cli")
        self.assertEqual(code, 1)
        self.assertFalse((self.claude_dir / "settings.json").exists())

    def test_invalid_settings_are_left_alone(self):
        (self.claude_dir / "settings.json").write_text("{ not json", encoding="utf-8")
        code, out = self.run_cli("--host", "claude", "--claude-route", "settings")
        self.assertEqual(code, 1)
        self.assertEqual((self.claude_dir / "settings.json").read_text(encoding="utf-8"), "{ not json")
        self.assertEqual(list(self.claude_dir.glob("settings.json.csa-backup-*")), [])

    def test_dry_run_leaves_settings_alone(self):
        code, out = self.run_cli("--host", "claude", "--claude-route", "settings", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("would add the cli-subagents marketplace", out)
        self.assertFalse((self.claude_dir / "settings.json").exists())


class SandboxHookSettingsTests(SetupBase):
    def set_mode(self, mode):
        config = load_config()
        config.sandbox.claude.mode = mode
        save_config(config)
        return config

    def settings(self):
        return json.loads((self.claude_dir / "settings.json").read_text(encoding="utf-8"))

    def write_settings(self, data):
        (self.claude_dir / "settings.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_setup_installs_hooks_on_both_routes_and_for_both_enabled_modes(self):
        for mode in ("powershell", "block-bash"):
            for route in ("cli", "settings"):
                with self.subTest(mode=mode, route=route):
                    self.set_mode(mode)
                    self.write_settings({"model": "fixture"})
                    code, out = self.run_cli("--host", "claude", "--claude-route", route)
                    self.assertEqual(code, 0, out)
                    data = self.settings()
                    self.assertEqual(data["model"], "fixture")
                    self.assertEqual(data["hooks"], setup.claude_sandbox_hooks())
                    self.assertIn("Restart Claude Code so the sandbox hook settings take effect", out)
                    for event in ("PreToolUse", "SessionStart"):
                        hook = data["hooks"][event][0]["hooks"][0]
                        self.assertEqual(hook["onFailure"], "block")
                        self.assertNotIn("async", hook)
                    self.assertNotIn("matcher", data["hooks"]["SessionStart"][0])

    def test_off_mode_does_not_create_settings(self):
        self.set_mode("off")
        code, out = self.run_cli("--host", "claude", "--claude-route", "cli")
        self.assertEqual(code, 0, out)
        self.assertFalse((self.claude_dir / "settings.json").exists())
        self.assertIn("not installed; matches mode off", out)

    def test_merge_and_removal_preserve_other_settings_and_shared_hook_groups(self):
        config = self.set_mode("powershell")
        custom = {"type": "command", "command": "csa", "args": ["hook", "pending"]}
        group = {"matcher": "Bash", "hooks": [custom]}
        original = {"model": "éxample", "hooks": {"PreToolUse": [group], "OtherEvent": [{"untouched": True}]}}
        self.write_settings(original)
        report = setup.Report()
        setup.sync_claude_sandbox_hooks(config, report)
        self.assertFalse(report.failed)
        data = self.settings()
        self.assertEqual(data["hooks"]["PreToolUse"][0], group)
        backups = list(self.claude_dir.glob("settings.json.csa-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), original)
        before = (self.claude_dir / "settings.json").read_bytes()
        setup.sync_claude_sandbox_hooks(config, setup.Report())
        self.assertEqual((self.claude_dir / "settings.json").read_bytes(), before)
        self.assertEqual(len(list(self.claude_dir.glob("settings.json.csa-backup-*"))), 1)
        # A user can put another command in the managed group: keep it and its matcher.
        data["hooks"]["SessionStart"][0]["hooks"].append(custom)
        self.write_settings(data)
        config.sandbox.claude.mode = "off"
        setup.sync_claude_sandbox_hooks(config, setup.Report())
        expected = {**original, "hooks": {**original["hooks"], "SessionStart": [{"hooks": [custom]}]}}
        self.assertEqual(self.settings(), expected)
        # Fast consecutive writes must not overwrite the original backup.
        self.assertEqual(len(list(self.claude_dir.glob("settings.json.csa-backup-*"))), 2)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), original)
        setup.sync_claude_sandbox_hooks(config, setup.Report())
        self.assertEqual(len(list(self.claude_dir.glob("settings.json.csa-backup-*"))), 2)

    def test_modified_or_duplicate_managed_hooks_are_repaired(self):
        config = self.set_mode("block-bash")
        hooks = setup.claude_sandbox_hooks()
        hooks["PreToolUse"][0]["hooks"][0]["onFailure"] = "ignore"
        hooks["SessionStart"] *= 2
        self.write_settings({"hooks": hooks})
        status, matches = setup.claude_sandbox_hook_status(config)
        self.assertFalse(matches)
        self.assertIn("partially installed or modified", status)
        setup.sync_claude_sandbox_hooks(config, setup.Report())
        self.assertEqual(self.settings()["hooks"], setup.claude_sandbox_hooks())
        self.assertTrue(setup.claude_sandbox_hook_status(config)[1])

    def test_sandbox_hooks_pin_csa_home_and_migrate_legacy_form(self):
        config = self.set_mode("block-bash")
        # Legacy bare form without --home must be detected as mismatched and replaced.
        legacy = {
            "PreToolUse": [{"matcher": "Bash|PowerShell|Monitor", "hooks": [
                {"type": "command", "command": "csa", "args": ["hook", "claude-sandbox"], "timeout": 60, "onFailure": "block"}
            ]}],
            "SessionStart": [{"hooks": [
                {"type": "command", "command": "csa", "args": ["hook", "claude-sandbox-start"], "timeout": 60, "onFailure": "block"}
            ]}],
            "SessionEnd": [{"hooks": [
                {"type": "command", "command": "csa", "args": ["hook", "claude-sandbox-end"], "timeout": 60}
            ]}],
        }
        self.write_settings({"hooks": legacy})
        self.assertFalse(setup.claude_sandbox_hook_status(config)[1])
        setup.sync_claude_sandbox_hooks(config, setup.Report())
        installed = self.settings()["hooks"]
        pre_args = installed["PreToolUse"][0]["hooks"][0]["args"]
        self.assertEqual(pre_args[:2], ["--home", str(Path(os.environ["CLI_SUBAGENTS_HOME"]).resolve())])
        self.assertTrue(setup.claude_sandbox_hook_status(config)[1])
        # Even when invoked from a process with a different CLI_SUBAGENTS_HOME (mode=off),
        # the pinned --home enforces block-bash.
        other_home = self.root / "other-default-home"
        other_home.mkdir()
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo hi"}, "session_id": "s1"})
        out = io.StringIO()
        with patch.dict(os.environ, {"CLI_SUBAGENTS_HOME": str(other_home), "CLI_SUBAGENTS_DEPTH": "0"}), \
                patch("sys.stdin", io.StringIO(event)), redirect_stdout(out):
            code = cli.main(pre_args)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_disable_all_hooks_fails_setup_and_doctor_when_sandbox_mode_enabled(self):
        config = self.set_mode("block-bash")
        self.write_settings({"disableAllHooks": True, "hooks": setup.claude_sandbox_hooks()})
        report = setup.Report()
        setup.sync_claude_sandbox_hooks(config, report)
        self.assertTrue(any("disableAllHooks" in msg for msg in report.failed), report.failed)
        status, matches = setup.claude_sandbox_hook_status(config)
        self.assertFalse(matches)
        self.assertIn("disableAllHooks", status)
        # When mode is off and no managed hooks are present, disableAllHooks is not a conflict.
        config_off = self.set_mode("off")
        self.write_settings({"disableAllHooks": True})
        self.assertTrue(setup.claude_sandbox_hook_status(config_off)[1])

    def test_concurrent_claude_settings_edit_is_not_erased_by_merge(self):
        config = self.set_mode("off")
        self.write_settings({"permissions": {"allow": ["Read"]}})
        real_allow_rules = setup._allow_rules
        injected = False

        def intercept_allow(data):
            nonlocal injected
            if not injected:
                injected = True
                # Simulate Claude Code saving a new deny rule after setup read settings.json.
                self.write_settings({"permissions": {"allow": ["Read"], "deny": ["Bash(rm -rf:*)"]}})
            return real_allow_rules(data)

        report = setup.Report()
        with patch.object(setup, "relay_inbox_rule", return_value="Edit(~/.cli-subagents/relay-inbox/**)"), \
                patch.object(setup, "_allow_rules", side_effect=intercept_allow):
            setup.sync_relay_inbox_rule(config, report)
        self.assertFalse(report.failed, report.failed)
        final = self.settings()
        self.assertIn("Bash(rm -rf:*)", final["permissions"].get("deny", []))
        self.assertIn("Edit(~/.cli-subagents/relay-inbox/**)", final["permissions"].get("allow", []))

    def test_dry_run_enable_and_disable_leave_files_and_backups_alone(self):
        self.set_mode("powershell")
        code, out = self.run_cli("--host", "claude", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("would install csa's sandbox hooks", out)
        self.assertFalse((self.claude_dir / "settings.json").exists())
        self.write_settings({"hooks": setup.claude_sandbox_hooks()})
        self.set_mode("off")
        before = (self.claude_dir / "settings.json").read_bytes()
        code, out = self.run_cli("--host", "claude", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("would remove csa's sandbox hooks", out)
        self.assertEqual((self.claude_dir / "settings.json").read_bytes(), before)
        self.assertEqual(list(self.claude_dir.glob("settings.json.csa-backup-*")), [])

    def test_update_installs_and_removes_hooks_including_dry_run(self):
        self.run_cli("--host", "claude", "--claude-route", "settings")
        for mode in ("block-bash", "off"):
            config = self.set_mode(mode)
            before = (self.claude_dir / "settings.json").read_bytes()
            code, report = setup.run_update(config, ["claude"], package=False, dry_run=True, sandbox=False)
            self.assertEqual(code, 0, setup.format_report(report))
            self.assertIn("would install" if mode != "off" else "would remove", setup.format_report(report))
            self.assertEqual((self.claude_dir / "settings.json").read_bytes(), before)
            # Cover the update route where Claude has no command and is declared in settings.
            with patch.object(ClaudeRuntime, "find_binary", return_value=None):
                code, report = setup.run_update(config, ["claude"], package=False, sandbox=False)
            self.assertEqual(code, 0, setup.format_report(report))
            self.assertEqual(self.settings().get("hooks", {}), setup.claude_sandbox_hooks() if mode != "off" else {})

    def test_setup_and_update_respect_selected_hosts(self):
        config = self.set_mode("powershell")
        self.run_cli("--host", "codex")
        setup.run_update(config, ["codex"], package=False, sandbox=False)
        self.assertFalse((self.claude_dir / "settings.json").exists())

    def test_invalid_settings_are_reported_without_changes(self):
        config = self.set_mode("powershell")
        path = self.claude_dir / "settings.json"
        for value in ("not json", "[]", '{"hooks": []}', '{"hooks": {"PreToolUse": {}}}',
                      '{"hooks": {"SessionStart": [{}]}}'):
            with self.subTest(value=value):
                path.write_text(value, encoding="utf-8")
                report = setup.Report()
                setup.sync_claude_sandbox_hooks(config, report)
                self.assertTrue(report.failed)
                self.assertEqual(path.read_text(encoding="utf-8"), value)
                self.assertFalse(setup.claude_sandbox_hook_status(config)[1])
        self.assertEqual(list(self.claude_dir.glob("settings.json.csa-backup-*")), [])

    def test_doctor_reports_missing_installed_and_stale_hooks(self):
        for mode, installed, matches in (("off", False, True), ("powershell", False, False),
                                         ("block-bash", True, True), ("off", True, False)):
            with self.subTest(mode=mode, installed=installed):
                self.set_mode(mode)
                self.write_settings({"hooks": setup.claude_sandbox_hooks()} if installed else {})
                accounts = {"runtime": "claude", "binary": "fake", "accounts": [
                    {"name": "primary", "auth": {"loggedIn": True}}]}
                sandbox = {"state": "off", "reason": "fixture", "problems": [], "claude_mode": mode}
                out = io.StringIO()
                before = (self.claude_dir / "settings.json").read_bytes()
                with patch.object(tools, "account_report", return_value=accounts), \
                     patch("cli_subagents.sandbox.install.status", return_value=sandbox), redirect_stdout(out):
                    code = cli.main(["doctor"])
                self.assertEqual(code, 0 if matches else 1, out.getvalue())
                self.assertIn("sandbox hooks: installed" if installed else "sandbox hooks: not installed", out.getvalue())
                self.assertIn(f"{'matches' if matches else 'does not match'} mode {mode}", out.getvalue())
                if not matches:
                    self.assertIn("Run `csa setup` or `csa update`, then restart Claude Code", out.getvalue())
                self.assertEqual((self.claude_dir / "settings.json").read_bytes(), before)


class RelayInboxRuleTests(SetupBase):
    def settings(self):
        return json.loads((self.claude_dir / "settings.json").read_text(encoding="utf-8"))

    def write_settings(self, data):
        (self.claude_dir / "settings.json").write_text(json.dumps(data), encoding="utf-8")

    def home_is_root(self):
        return patch.object(Path, "home", return_value=self.root)

    def test_setup_adds_the_rule_once_and_keeps_other_settings(self):
        self.write_settings({"model": "fixture", "permissions": {"allow": ["Bash(ls:*)"], "deny": ["Read(.env)"]}})
        with self.home_is_root():
            for _ in range(2):
                code, out = self.run_cli("--host", "claude", "--claude-route", "cli")
                self.assertEqual(code, 0, out)
            data = self.settings()
            self.assertEqual(data["model"], "fixture")
            self.assertEqual(data["permissions"]["allow"], ["Bash(ls:*)", "Edit(~/csa/relay-inbox/**)"])
            self.assertEqual(data["permissions"]["deny"], ["Read(.env)"])
            self.assertIn("already allows relay inbox writes", out)
            self.assertEqual(setup.relay_inbox_rule_status(load_config())[1], True)

    def test_dry_run_changes_nothing(self):
        self.write_settings({"model": "fixture"})
        with self.home_is_root():
            code, out = self.run_cli("--host", "claude", "--claude-route", "cli", "--dry-run")
            self.assertEqual(code, 0, out)
            self.assertIn("would add the allow rule Edit(~/csa/relay-inbox/**)", out)
            self.assertEqual(self.settings(), {"model": "fixture"})
            self.assertEqual(setup.relay_inbox_rule_status(load_config())[1], False)

    def test_an_inbox_outside_home_gets_a_todo_instead(self):
        code, out = self.run_cli("--host", "claude", "--claude-route", "cli")
        self.assertEqual(code, 0, out)
        self.assertIn("outside your home folder", out)
        self.assertFalse((self.claude_dir / "settings.json").exists())

    def test_an_unexpected_allow_list_is_left_alone(self):
        self.write_settings({"permissions": {"allow": "Bash(ls:*)"}})
        with self.home_is_root():
            code, out = self.run_cli("--host", "claude", "--claude-route", "cli")
        self.assertEqual(code, 1, out)
        self.assertIn("couldn't add the relay inbox allow rule", out)
        self.assertEqual(self.settings(), {"permissions": {"allow": "Bash(ls:*)"}})


class AccountTests(SetupBase):
    def test_existing_folders_are_registered_synced_and_checked(self):
        claude_acct = self.root / ".claude-2"
        codex_acct = self.root / "work"
        claude_acct.mkdir()
        codex_acct.mkdir()
        (claude_acct / "logged_in").touch()
        (codex_acct / "config.toml").write_text("", encoding="utf-8")
        code, out = self.run_cli("--host", "claude", "--account", f"max-2={claude_acct}", "--account", f"plus-2={codex_acct}")
        self.assertEqual(code, 0, out)
        config = load_config()
        self.assertEqual([(a.name, a.home) for a in config.runtime("claude").accounts], [("max-2", claude_acct)])
        self.assertEqual([(a.name, a.home) for a in config.runtime("codex").accounts], [("plus-2", codex_acct)])
        self.assertIn("csa accounts login plus-2 --runtime codex", out)
        self.assertNotIn("csa accounts login max-2", out)
        self.assertIn("shared setup synced", out)
        # Running again keeps one entry per folder.
        code, out = self.run_cli("--host", "claude", "--account", f"max-2={claude_acct}", "--account", f"codex:other={codex_acct}")
        self.assertEqual(code, 0, out)
        self.assertIn("already registered as 'plus-2'", out)
        self.assertEqual(len(load_config().runtime("codex").accounts), 1)

    def test_bad_accounts_are_reported_not_created(self):
        code, out = self.run_cli("--host", "claude", "--account", f"x={self.root / 'missing'}",
                                 "--account", f"main={self.claude_dir}", "--account", "nonsense")
        self.assertEqual(code, 1)
        self.assertIn("doesn't exist", out)
        self.assertIn("primary claude setup", out)
        self.assertIn("NAME=FOLDER", out)
        self.assertFalse((self.root / "missing").exists())
        self.assertEqual(load_config().runtime("claude").accounts, [])

    def test_parse_account_keeps_windows_drive_paths(self):
        runtime, name, folder = setup.parse_account(r"codex:plus-2=C:\Users\me\.codex-2")
        self.assertEqual((runtime, name), ("codex", "plus-2"))
        self.assertTrue(str(folder).lower().endswith(".codex-2"))
        self.assertEqual(setup.parse_account("max-2=~/x")[0], None)
        with self.assertRaises(ValueError):
            setup.parse_account("gemini:a=b")

    def test_guess_runtime(self):
        folder = self.root / "plain"
        folder.mkdir()
        self.assertEqual(setup.guess_runtime(folder), "claude")
        (folder / "sessions").mkdir()
        self.assertEqual(setup.guess_runtime(folder), "codex")
        named = self.root / ".codex-3"
        named.mkdir()
        self.assertEqual(setup.guess_runtime(named), "codex")

    def test_accounts_add_refuses_a_folder_that_another_account_uses(self):
        folder = self.root / "shared"
        folder.mkdir()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["accounts", "add", "a", "--home", str(folder), "--no-login"]), 0)
            self.assertEqual(cli.main(["accounts", "add", "b", "--home", str(folder), "--no-login"]), 1)
        self.assertIn("already belongs to claude account 'a'", out.getvalue())
        self.assertEqual([a.name for a in load_config().runtime("claude").accounts], ["a"])

    def test_register_account_refuses_a_folder_used_by_another_runtime(self):
        # CLI-17: duplicate-folder protection used to cover only the same runtime.
        folder = self.root / "shared17"
        folder.mkdir()
        config = load_config()
        status, account = setup.register_account(config, "claude", "a", folder)
        self.assertEqual((status, account.name), ("added", "a"))
        with self.assertRaisesRegex(ValueError, "already used by claude account 'a'"):
            setup.register_account(config, "codex", "b", folder)
        # Same-runtime duplicate still folds onto the existing account.
        status, again = setup.register_account(config, "claude", "other", folder)
        self.assertEqual((status, again.name), ("exists", "a"))
        # A distinct folder under the other runtime is fine.
        other_folder = self.root / "codex-acct"
        other_folder.mkdir()
        status, account = setup.register_account(config, "codex", "b", other_folder)
        self.assertEqual((status, account.name), ("added", "b"))
        self.assertEqual([item.name for item in config.runtime("codex").accounts], ["b"])

    def test_register_account_refuses_another_runtimes_primary_folder(self):
        # CLI-17: an extra account on another runtime's primary folder would share that setup.
        config = load_config()
        with self.assertRaisesRegex(ValueError, "primary codex setup"):
            setup.register_account(config, "claude", "x", config.runtime("codex").primary)
        with self.assertRaisesRegex(ValueError, "primary antigravity setup"):
            setup.register_account(config, "codex", "y", config.runtime("antigravity").primary)

    def test_concurrent_account_registration_does_not_reenable_disabled_account(self):
        work_dir = self.root / "work-home"
        work_dir.mkdir()
        extra_dir = self.root / "extra-home"
        extra_dir.mkdir()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["accounts", "add", "work", "--home", str(work_dir), "--no-login"]), 0)
        stale_config = load_config()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["accounts", "disable", "work"]), 0)
        self.assertFalse(load_config().runtime("claude").find("work").enabled)
        # Registering another account starting from a stale snapshot must not re-enable 'work'.
        report = setup.Report()
        setup.setup_accounts(stale_config, [f"claude:extra={extra_dir}"], report)
        final = load_config().runtime("claude")
        self.assertFalse(final.find("work").enabled, "disabled account was re-enabled by stale config save")
        self.assertIsNotNone(final.find("extra"))


if __name__ == "__main__":
    unittest.main()


class UpdateTests(SetupBase):
    def run_update(self, *args, info=("pip-user", None)):
        method, argv = info
        if method.startswith("pip") and argv is None:
            argv = [sys.executable, "-c", "print('reinstalled')"]
        out = io.StringIO()
        with patch.object(setup, "_install_info", return_value=(method, argv)), \
             patch.object(setup, "_replaces_running_program", return_value=False), redirect_stdout(out):
            code = cli.main(["update", *args])
        return code, out.getvalue()

    def test_updates_the_package_and_every_host_that_has_the_plugin(self):
        self.run_cli("--host", "claude", "--host", "codex")
        self.log.unlink()
        code, out = self.run_update()
        self.assertEqual(code, 0, out)
        self.assertIn("csa: reinstalled from GitHub", out)
        changing = [(c["kind"], c["argv"]) for c in self.calls() if "list" not in c["argv"]]
        self.assertEqual(changing, [
            ("claude", ["plugin", "marketplace", "update", "cli-subagents"]),
            ("claude", ["plugin", "update", "cli-subagents@cli-subagents"]),
            ("codex", ["plugin", "marketplace", "upgrade", "cli-subagents"]),
            ("codex", ["plugin", "add", "cli-subagents@cli-subagents"]),
        ])
        self.assertIn("Restart Claude Code", out)
        self.assertIn("Start a new Codex session", out)
        self.assertIn("Antigravity: registered the MCP server", out)

    def test_dry_run_and_no_package(self):
        code, out = self.run_update("--dry-run")
        self.assertIn(sys.executable, out)
        self.assertIn("-c", out)
        if os.name == "nt":
            self.assertIn(f'"{sys.executable}"', out)
        # L7: the exact CLI-27 full-executable rendering as a whole line, next to the substring checks above.
        shown = setup._shown_command([sys.executable, "-c", "print('reinstalled')"])
        would_run = [line for line in out.splitlines() if "csa (pip-user install): would run" in line]
        self.assertEqual(would_run, [f"  - csa (pip-user install): would run `{shown}`"])
        self.assertIn("Antigravity: would register the MCP server", out)
        self.assertTrue(all("list" in c["argv"] for c in self.calls()))
        code, out = self.run_update("--no-package", "--host", "antigravity")
        self.assertEqual(code, 0, out)
        self.assertNotIn("csa:", out)
        self.assertIn("Antigravity: registered the MCP server", out)

    def test_auto_update_detects_desktop_without_agy_and_repairs_its_registration(self):
        config = self.agy_dir / "config"
        config.mkdir()
        target = config / "mcp_config.json"
        target.write_text('{"mcpServers":{"cli-subagents":{"command":"csa","args":["mcp"]}}}', encoding="utf-8")
        original = target.read_bytes()
        with patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.find_binary", return_value=None):
            code, out = self.run_update("--dry-run", "--no-package")
            self.assertEqual(code, 0, out)
            self.assertIn("would register the MCP server", out)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(config.glob("*.csa-backup-*")), [])
            code, out = self.run_update("--no-package")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(target.read_bytes())["mcpServers"]["cli-subagents"],
                         {"command": str(self.csa), "args": ["mcp", "--host", "antigravity", "--neutral"]})
        backup, = config.glob(target.name + ".csa-backup-*")
        self.assertEqual(backup.read_bytes(), original)

    def test_nothing_installed_and_unknown_package(self):
        with patch.object(setup, "_antigravity_installed", return_value=False):
            code, out = self.run_update(info=("unknown", None))
        self.assertEqual(code, 1)
        self.assertIn("couldn't tell how the package was installed", out)
        self.assertIn("pipx install --force git+https://github.com/lunati228/CLI-Subagents", out)
        self.assertIn("Run `csa setup`", out)

    def test_settings_route_needs_a_restart(self):
        self.run_cli("--host", "claude", "--claude-route", "settings")
        with patch.object(ClaudeRuntime, "find_binary", return_value=None):
            code, out = self.run_update("--no-package", "--host", "claude")
        self.assertEqual(code, 0, out)
        self.assertIn("a restart refreshes it", out)
        self.assertIn("Restart Claude Code", out)

    def test_detect_install(self):
        url = "git+https://github.com/lunati228/CLI-Subagents"
        method, argv = setup.detect_install("/home/u/.local/pipx/venvs/cli-subagents", "/x/site-packages", None, None, "py")
        self.assertEqual((method, argv[1:]), ("pipx", ["install", "--force", url]))
        method, argv = setup.detect_install("/home/u/.local/share/uv/tools/cli-subagents", "/x", None, None, "py")
        self.assertEqual((method, argv[1:]), ("uv", ["tool", "install", "--force", url]))
        user_site = str(self.root / "user-site")
        method, argv = setup.detect_install("/usr", str(self.root / "user-site"), None, user_site, "py")
        self.assertEqual(method, "pip-user")
        self.assertIn("--user", argv)
        self.assertEqual(setup.detect_install("/usr", "/usr/lib/site", None, user_site, "py")[0], "pip")
        editable = json.dumps({"url": "file:///src", "dir_info": {"editable": True}})
        self.assertEqual(setup.detect_install("/usr", "/usr/lib/site", editable, None, "py"), ("editable", None))
        self.assertEqual(setup.detect_install("/usr", None, None, None, "py"), ("unknown", None))

    @unittest.skipUnless(os.name == "nt", "Windows shell quoting")
    def test_manual_package_command_shows_the_full_quoted_executable(self):
        venv_python = str(self.root / "venv" / "Scripts" / "python.exe")
        code, out = self.run_update("--dry-run", info=("pip", [venv_python, "-m", "pip", "install", "pkg"]))
        self.assertEqual(code, 0, out)
        self.assertIn(f'`"{venv_python}" -m pip install pkg`', out)

    def test_update_without_claude_creates_no_claude_settings(self):
        config = load_config()
        config.sandbox.claude.mode = "powershell"
        save_config(config)
        with patch.object(ClaudeRuntime, "find_binary", return_value=None):
            code, out = self.run_update("--no-package")
        self.assertEqual(code, 0, out)
        self.assertFalse((self.claude_dir / "settings.json").exists(), out)

    def test_update_without_claude_still_removes_managed_sandbox_hooks(self):
        config = load_config()
        config.sandbox.claude.mode = "off"
        save_config(config)
        (self.claude_dir / "settings.json").write_text(
            json.dumps({"model": "fixture", "hooks": setup.claude_sandbox_hooks()}), encoding="utf-8")
        with patch.object(ClaudeRuntime, "find_binary", return_value=None):
            code, out = self.run_update("--no-package")
        self.assertEqual(code, 0, out)
        data = json.loads((self.claude_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(data["model"], "fixture")
        self.assertEqual(data.get("hooks", {}), {})

    def test_deferred_windows_package_skips_antigravity_plugin_from_the_old_package(self):
        config = load_config()
        with patch.object(setup, "_install_info", return_value=("pip", [sys.executable, "-c", "pass"])), \
             patch.object(setup, "_replaces_running_program", return_value=True):
            code, report = setup.run_update(config, ["antigravity"], package=True, sandbox=False)
        self.assertEqual(code, 0, setup.format_report(report, "update"))
        plugin = self.agy_dir / "config" / "plugins" / setup.ANTIGRAVITY_RELAYS / "plugin.json"
        self.assertFalse(plugin.exists(), setup.format_report(report, "update"))
        self.assertFalse((self.agy_dir / "config" / "mcp_config.json").exists())
        todo = " ".join(report.todo)
        self.assertIn("Windows can't replace csa while it's running", todo)
        self.assertIn("csa update --no-package --host antigravity", todo)

    def test_unknown_plugin_state_is_an_update_failure_not_an_absence(self):
        config = load_config()
        os.environ["FAKE_HOST_FAIL"] = "list"
        report = setup.Report()
        self.assertFalse(setup.update_plugin(config, "codex", report))
        self.assertTrue(report.failed, report.failed)
        self.assertIn("couldn't check", report.failed[0])
        code, report = setup.run_update(config, ["codex"], package=False, sandbox=False)
        self.assertEqual(code, 1, setup.format_report(report, "update"))
        self.assertTrue(any("couldn't check" in line for line in report.failed), report.failed)
        with patch.object(setup, "_antigravity_installed", return_value=False):
            code, report = setup.run_update(config, [], package=False, sandbox=False)
        self.assertEqual(code, 1, setup.format_report(report, "update"))
        self.assertTrue(any("couldn't check" in line for line in report.failed), report.failed)
        self.assertFalse(any("No host has the cli-subagents plugin installed" in line
                             for line in report.unchanged), report.unchanged)

    def test_confirmed_absent_plugin_is_skipped_without_failure(self):
        os.environ.pop("FAKE_HOST_FAIL", None)
        config = load_config()
        report = setup.Report()
        self.assertFalse(setup.update_plugin(config, "codex", report))
        self.assertEqual(report.failed, [])
        code, report = setup.run_update(config, ["codex"], package=False, sandbox=False)
        self.assertEqual(code, 0, setup.format_report(report, "update"))

    def test_a_checkout_is_never_reinstalled(self):
        # The tests run from src/ in this repository, so this must say "checkout" and run nothing.
        self.assertEqual(setup._install_info(), ("checkout", None))
