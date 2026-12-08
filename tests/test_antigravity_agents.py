"""Antigravity companion plugin: the shared skill, and removal of the retired viewer agents.

Uses temporary homes and fake CLIs. The viewer agents (relays) were retired for the live feed
(`csa peek --since`) and the Agents pane; the plugin folder keeps its name and now carries the skill.
"""

from importlib.resources import files
import json
from pathlib import Path
import tomllib
import unittest
from unittest.mock import patch

from cli_subagents import setup
from cli_subagents.config import load_config
from test_setup import SetupBase


ROOT = Path(__file__).resolve().parent.parent
RUNTIMES = ("claude", "codex", "antigravity", "opencode")
TEMPLATES = files("cli_subagents").joinpath("templates", "antigravity-plugin")
# The first lines earlier csa versions wrote into the Antigravity viewer agents.
EARLIER = b"---\n# Installed by csa setup/update: Antigravity native viewer relay.\nname: cli-subagents-{runtime}\n---\nbody\n"


class AntigravityPluginDefinitionTests(unittest.TestCase):
    def test_the_companion_plugin_ships_no_agents(self):
        manifest = json.loads(TEMPLATES.joinpath("plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "cli-subagents-relays")  # the folder name earlier installs used
        self.assertEqual(set(manifest), {"name", "description"})
        self.assertFalse(TEMPLATES.joinpath("agents").is_dir())

    def test_wheel_package_data_includes_the_manifest(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = project["tool"]["setuptools"]["package-data"]["cli_subagents"]
        self.assertTrue(any(Path("templates/antigravity-plugin/plugin.json").match(p) for p in patterns))
        self.assertFalse(any("agents" in pattern for pattern in patterns))


class AntigravityPluginInstallTests(SetupBase):
    def plugin(self):
        return self.agy_dir / "config" / "plugins" / "cli-subagents-relays"

    def roles(self):
        return self.plugin() / "agents"

    def install_earlier(self):
        self.roles().mkdir(parents=True, exist_ok=True)
        for runtime in RUNTIMES:
            (self.roles() / f"cli-subagents-{runtime}.md").write_bytes(EARLIER.replace(b"{runtime}", runtime.encode()))

    def test_setup_installs_the_plugin_with_the_shared_skill(self):
        code, out = self.run_cli("--host", "antigravity")
        self.assertEqual(code, 0, out)
        self.assertEqual((self.plugin() / "plugin.json").read_bytes(), TEMPLATES.joinpath("plugin.json").read_bytes())
        for name in ("SKILL.md", "hosts/antigravity.md", "hosts/claude-code.md", "hosts/codex.md"):
            self.assertEqual((self.plugin() / "skills" / "cli-subagents" / name).read_bytes(),
                             (ROOT / "skills" / "cli-subagents" / name).read_bytes())
        self.assertFalse(self.roles().exists())
        self.assertEqual(self.calls(), [])
        self.assertIn("Start a new Antigravity session", out)

    def test_default_primary_cli_directory_uses_its_gemini_parent(self):
        config = load_config()
        config.runtime("antigravity").primary = self.agy_dir / "antigravity-cli"
        report = setup.Report()
        setup._install_antigravity_plugin(config, report)
        self.assertFalse(report.failed, report)
        self.assertTrue((self.plugin() / "plugin.json").is_file())
        self.assertFalse((self.agy_dir / "antigravity-cli" / "config").exists())

    def test_setup_removes_the_earlier_viewers_and_updates_the_old_manifest(self):
        self.install_earlier()
        (self.plugin() / "plugin.json").write_bytes(
            b'{"name": "cli-subagents-relays",\n "description": "Native Antigravity relay agents."\n}\n')
        owner = self.roles() / "owner-agent.md"
        owner.write_bytes(b"---\nname: owner\n---\n")
        code, out = self.run_cli("--host", "antigravity")
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(path.name for path in self.roles().iterdir()), ["owner-agent.md"])
        self.assertEqual((self.plugin() / "plugin.json").read_bytes(), TEMPLATES.joinpath("plugin.json").read_bytes())
        self.assertEqual(list(self.plugin().glob("*.csa-backup-*")), [])
        self.assertIn("removed the retired viewer agent cli-subagents-claude", out)

    def test_repeat_setup_preserves_mtimes_and_creates_no_backups(self):
        self.run_cli("--host", "antigravity")
        before = {p.relative_to(self.plugin()): p.stat().st_mtime_ns for p in self.plugin().rglob("*") if p.is_file()}
        code, out = self.run_cli("--host", "antigravity")
        self.assertEqual(code, 0, out)
        self.assertEqual(before, {p.relative_to(self.plugin()): p.stat().st_mtime_ns for p in self.plugin().rglob("*") if p.is_file()})
        self.assertNotIn("Start a new Antigravity session", out)

    def test_custom_contents_are_backed_up_without_markdown_extension(self):
        self.roles().mkdir(parents=True)
        target = self.roles() / "cli-subagents-codex.md"
        target.write_bytes(b"---\nname: owner-customization\n---\nkeep this\r\n")
        code, out = self.run_cli("--host", "antigravity")
        self.assertEqual(code, 0, out)
        self.assertFalse(target.exists())
        backup, = self.roles().glob(target.name + ".csa-backup-*")
        self.assertEqual(backup.read_bytes(), b"---\nname: owner-customization\n---\nkeep this\r\n")
        self.assertNotEqual(backup.suffix, ".md")

    def test_dry_run_creates_nothing_and_removes_nothing(self):
        code, out = self.run_cli("--host", "antigravity", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("would install skill file SKILL.md", out)
        self.assertFalse(self.plugin().exists())
        self.install_earlier()
        code, out = self.run_cli("--host", "antigravity", "--dry-run")
        self.assertIn("would remove the retired viewer agent cli-subagents-claude", out)
        self.assertEqual(len(list(self.roles().iterdir())), len(RUNTIMES))

    def test_linked_file_and_plugin_directory_are_left_untouched(self):
        for relative in (Path("skills/cli-subagents/SKILL.md"), Path(".")):
            with self.subTest(relative=relative):
                target = self.plugin() / relative
                report = setup.Report()
                with patch.object(setup, "is_link", side_effect=lambda path: path == target):
                    setup._install_antigravity_plugin(load_config(), report)
                self.assertTrue(report.failed, report)
                self.assertFalse((self.plugin() / "plugin.json").exists())

    def test_write_error_is_reported_without_publishing_manifest(self):
        with patch.object(setup, "write_private", side_effect=PermissionError("plugin folder denied")):
            code, out = self.run_cli("--host", "antigravity")
        self.assertEqual(code, 1, out)
        self.assertIn("couldn't install the local plugin", out)
        self.assertIn("plugin folder denied", out)
        self.assertFalse((self.plugin() / "plugin.json").exists())

    def test_update_removes_viewers_and_its_dry_run_keeps_them(self):
        self.run_cli("--host", "antigravity")
        self.install_earlier()
        code, report = setup.run_update(load_config(), ["antigravity"], package=False, dry_run=True)
        self.assertEqual(code, 0, report)
        self.assertEqual(len(list(self.roles().iterdir())), len(RUNTIMES))
        code, report = setup.run_update(load_config(), ["antigravity"], package=False)
        self.assertEqual(code, 0, report)
        self.assertEqual(list(self.roles().iterdir()), [])

    def test_update_without_an_antigravity_install_does_not_create_config(self):
        with patch.object(setup, "_antigravity_installed", return_value=False):
            code, report = setup.run_update(load_config(), ["antigravity"], package=False)
        self.assertEqual(code, 0, report)
        self.assertFalse(self.plugin().exists())

    def test_other_hosts_do_not_install_the_companion(self):
        code, out = self.run_cli("--host", "claude", "--host", "codex")
        self.assertEqual(code, 0, out)
        self.assertFalse(self.plugin().exists())


if __name__ == "__main__":
    unittest.main()
