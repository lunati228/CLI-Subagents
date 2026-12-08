"""Codex: setup and update remove the viewer roles earlier versions installed, without running a real CLI.

The viewer agents (relays) were retired for the live feed (`csa peek --since`) and the Agents pane.
"""

from pathlib import Path
import os
import unittest
from unittest.mock import patch

from cli_subagents import setup
from cli_subagents.config import load_config
from test_setup import SetupBase


ROOT = Path(__file__).resolve().parent.parent
RUNTIMES = ("claude", "codex", "antigravity", "opencode")
# The first lines every earlier csa version wrote into its Codex viewer roles.
EARLIER = (b"# Installed by csa setup/update into CODEX_HOME/agents; plugins cannot register agents.\n"
           b"# Managed by csa: csa update replaces this file, so edits here are lost.\n"
           b'name = "cli-subagents-{runtime}"\nmodel = "gpt-6-luna"\n')


class CodexViewerRetiredTests(unittest.TestCase):
    def test_no_viewer_roles_ship_any_more(self):
        self.assertFalse((ROOT / "src" / "cli_subagents" / "templates" / "codex-agents").exists())
        self.assertFalse((ROOT / "agents").exists())

    def test_skill_rules_and_docs_no_longer_start_viewers(self):
        texts = [*(ROOT / "skills" / "cli-subagents").rglob("*.md"), ROOT / "README.md", ROOT / "AGENTS.md",
                 ROOT / "src" / "cli_subagents" / "templates" / "delegation_rules.md", *(ROOT / "docs").glob("*.md"),
                 *(ROOT / "commands").glob("*.md")]
        for path in texts:
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                for gone in ("view=<JOB>", "view=<job>", "--view", "cli-subagents:cli-subagents-", "viewer relay"):
                    self.assertFalse(gone in text, f"{path.name} still names {gone!r}")


class CodexViewerRemovalTests(SetupBase):
    def roles(self):
        return self.codex_dir / "agents"

    def install_earlier(self):
        self.roles().mkdir(parents=True, exist_ok=True)
        for runtime in RUNTIMES:
            (self.roles() / f"cli-subagents-{runtime}.toml").write_bytes(EARLIER.replace(b"{runtime}", runtime.encode()))

    def test_setup_removes_earlier_viewer_roles_and_keeps_the_owners(self):
        self.install_earlier()
        owner = self.roles() / "owner-agent.toml"
        owner.write_bytes(b"owner role\n")
        code, out = self.run_cli("--host", "codex")
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(path.name for path in self.roles().iterdir()), ["owner-agent.toml"])
        self.assertIn("removed the retired viewer agent cli-subagents-codex", out)
        self.assertIn("Start a new Codex session", out)

    def test_setup_without_old_roles_creates_nothing(self):
        code, out = self.run_cli("--host", "codex")
        self.assertEqual(code, 0, out)
        self.assertFalse(self.roles().exists())
        self.assertNotIn("viewer agent", out)

    def test_a_custom_file_under_a_viewer_name_is_backed_up_outside_toml_discovery(self):
        self.roles().mkdir()
        target = self.roles() / "cli-subagents-codex.toml"
        target.write_bytes(b"owner contents\r\n")
        code, out = self.run_cli("--host", "codex")
        self.assertEqual(code, 0, out)
        self.assertFalse(target.exists())
        backup, = self.roles().glob("cli-subagents-codex.toml.csa-backup-*")
        self.assertEqual(backup.read_bytes(), b"owner contents\r\n")
        self.assertNotEqual(backup.suffix, ".toml")
        self.assertIn("backup at", out)

    def test_dry_run_lists_the_removals_and_changes_nothing(self):
        self.install_earlier()
        before = {path.name: path.read_bytes() for path in self.roles().iterdir()}
        code, out = self.run_cli("--host", "codex", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("would remove the retired viewer agent cli-subagents-claude", out)
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.roles().iterdir()})

    def test_a_link_is_left_alone_with_a_todo(self):
        self.roles().mkdir()
        original = self.root / "owner-role"
        original.write_bytes(b"owner role")
        target = self.roles() / "cli-subagents-codex.toml"
        try:
            target.symlink_to(original)
        except OSError as exc:
            self.skipTest(f"symlinks unavailable: {exc}")
        code, out = self.run_cli("--host", "codex")
        self.assertEqual(code, 0, out)
        self.assertTrue(target.is_symlink())
        self.assertEqual(original.read_bytes(), b"owner role")
        self.assertIn("remove the link", out)

    def test_a_removal_error_is_a_setup_failure(self):
        self.install_earlier()
        with patch.object(Path, "unlink", side_effect=PermissionError("agent folder denied")):
            code, out = self.run_cli("--host", "codex")
        self.assertEqual(code, 1, out)
        self.assertIn("couldn't remove the retired viewer agent", out)

    def test_failed_plugin_install_leaves_the_roles(self):
        self.install_earlier()
        os.environ["FAKE_HOST_FAIL"] = "add"
        code, out = self.run_cli("--host", "codex")
        self.assertEqual(code, 1, out)
        self.assertEqual(len(list(self.roles().iterdir())), len(RUNTIMES))

    def test_update_removes_them_and_its_dry_run_does_not(self):
        self.run_cli("--host", "codex")
        self.install_earlier()
        code, report = setup.run_update(load_config(), ["codex"], package=False, dry_run=True)
        self.assertEqual(code, 0, report)
        self.assertEqual(len(list(self.roles().iterdir())), len(RUNTIMES))
        self.assertTrue(any("would remove the retired viewer agent" in entry for entry in report.done))
        code, report = setup.run_update(load_config(), ["codex"], package=False)
        self.assertEqual(code, 0, report)
        self.assertEqual(list(self.roles().iterdir()), [])
        self.assertFalse(list(self.roles().glob("*.csa-backup-*")))


if __name__ == "__main__":
    unittest.main()
