import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import cli, mcp_server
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


class RovoHostTests(TempHome):
    def test_explicit_host_points_a_worker_at_project_instructions_only(self):
        self.write_config()
        (self.project / ".git").mkdir()
        child = self.project / "src"
        child.mkdir()
        personal = self.user_home / ".rovo"
        (personal / "skills").mkdir(parents=True)
        for folder in (self.root, personal, self.project, child):
            (folder / "AGENTS.md").write_text("file contents", encoding="utf-8")
        (child / "AGENTS.local.md").write_text("private", encoding="utf-8")
        args = cli.parse_args(["mcp", "--host", "rovo"])
        replies = []
        server = mcp_server.Server(replies.append, host=args.host)
        server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"clientInfo": {"name": "generic-client"}}})
        server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                       "params": {"name": "subagent_start", "arguments": {
                           "runtime": "claude", "prompt": "Review the change", "cwd": str(child),
                           "access": "read", "wait_seconds": 30}}})
        self.assertFalse(replies[-1]["result"]["isError"], replies[-1])
        prompt = self.records()[0]["stdin"]
        self.assertIn("Rovo CLI session", prompt)
        self.assertIn(f"{self.project / 'AGENTS.md'}, {child / 'AGENTS.md'}", prompt)
        self.assertNotIn(str(self.root / "AGENTS.md"), prompt)
        self.assertNotIn(str(personal), prompt)
        self.assertNotIn("AGENTS.local.md", prompt)
        self.assertNotIn("file contents", prompt)

    def test_client_name_and_tool_arguments_cannot_opt_into_rovo(self):
        for host in (None, "claude", "codex", "antigravity"):
            with self.subTest(host=host):
                server = mcp_server.Server(lambda message: None, host=host)
                server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                               "params": {"clientInfo": {"name": "rovo"}}})
                with patch("cli_subagents.jobs.create_job", side_effect=ValueError("stop before launch")) as start:
                    server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                   "params": {"name": "subagent_start",
                                              "arguments": {"prompt": "Review", "host": "rovo"}}})
                self.assertEqual(start.call_args.kwargs["host"], host or "unknown")

    def test_rovo_skips_unresolved_projects_and_user_directories(self):
        (self.project / ".git").mkdir()
        (self.project / "AGENTS.md").write_text("rules", encoding="utf-8")
        with patch.object(Path, "resolve", side_effect=OSError("cannot resolve")):
            self.assertEqual(host_context("rovo", str(self.project))["instructions"], [])
        for name in (".rovo", ".rovodev"):
            folder = self.user_home / name
            (folder / ".git").mkdir(parents=True)
            (folder / "AGENTS.md").write_text("private", encoding="utf-8")
            self.assertEqual(host_context("rovo", str(folder))["instructions"], [])

    def test_rovo_skips_non_checkouts_and_linked_local_notes(self):
        instructions = self.project / "AGENTS.md"
        instructions.write_text("private", encoding="utf-8")
        self.assertEqual(parent_note(host_context("rovo", str(self.project)), "claude"), "")
        (self.project / ".git").mkdir()
        local = self.project / "AGENTS.local.md"
        instructions.rename(local)
        try:
            instructions.symlink_to(local)
        except OSError as exc:
            self.skipTest(str(exc))
        self.assertEqual(parent_note(host_context("rovo", str(self.project)), "claude"), "")


if __name__ == "__main__":
    unittest.main()
