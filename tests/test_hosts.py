import os
from pathlib import Path
import tempfile
import unittest

from cli_subagents.hosts import detect_host, host_context, parent_note


class HostTests(unittest.TestCase):
    def test_detect_from_client_name_and_env(self):
        self.assertEqual(detect_host("claude-code", {}), "claude")
        self.assertEqual(detect_host("codex-mcp-client", {}), "codex")
        self.assertEqual(detect_host("Antigravity", {}), "antigravity")
        self.assertEqual(detect_host(None, {"CLAUDECODE": "1"}), "claude")
        self.assertEqual(detect_host(None, {"CLAUDE_CODE_SESSION_ID": "fake-session"}), "claude")
        self.assertEqual(detect_host(None, {"CODEX_THREAD_ID": "fake-thread"}), "codex")
        self.assertEqual(detect_host(None, {"ANTIGRAVITY_AGENT": "1"}), "antigravity")
        self.assertEqual(detect_host("codex", {"CLAUDECODE": "1"}), "codex")
        self.assertEqual(detect_host(None, {}), "unknown")

    def test_context_lists_only_existing_paths_and_note_skips_same_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "claude-config"
            (config / "skills").mkdir(parents=True)
            (config / "CLAUDE.md").write_text("rules", encoding="utf-8")
            project = root / "project"
            (project / ".claude" / "skills").mkdir(parents=True)
            context = host_context("claude", str(project), {"CLAUDE_CONFIG_DIR": str(config)})
            self.assertEqual(context["instructions"], [str(config / "CLAUDE.md")])
            self.assertEqual(context["skills"], [str(config / "skills"), str(project.resolve() / ".claude" / "skills")])
            note = parent_note(context, "codex")
            self.assertIn("Claude Code session", note)
            self.assertIn(str(config / "CLAUDE.md"), note)
            self.assertEqual(parent_note(context, "claude"), "")
            self.assertEqual(parent_note({"host": "unknown"}, "codex"), "")

    def test_host_context_separates_global_paths_and_rejects_escaping_project_links(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config = root / "claude-config"
            (config / "skills").mkdir(parents=True)
            (config / "CLAUDE.md").write_text("global rules", encoding="utf-8")
            outside = root / "private-notes.md"
            outside.write_text("secret", encoding="utf-8")
            project = root / "project"
            (project / ".claude" / "skills").mkdir(parents=True)
            escaped = project / "CLAUDE.md"
            escaped.write_text("link stand-in", encoding="utf-8")
            orig_realpath = os.path.realpath

            def fake_realpath(value, *args, **kwargs):
                if os.path.normcase(os.path.abspath(os.fspath(value))) == os.path.normcase(os.path.abspath(str(escaped))):
                    return orig_realpath(str(outside), *args, **kwargs)
                return orig_realpath(value, *args, **kwargs)

            with patch("os.path.realpath", side_effect=fake_realpath):
                context = host_context("claude", str(project), {"CLAUDE_CONFIG_DIR": str(config)})
            self.assertEqual(context["global_instructions"], [str(config / "CLAUDE.md")])
            self.assertEqual(context["global_skills"], [str(config / "skills")])
            self.assertNotIn(str(escaped), context["instructions"])
            self.assertIn(str(config / "CLAUDE.md"), context["instructions"])


if __name__ == "__main__":
    unittest.main()
