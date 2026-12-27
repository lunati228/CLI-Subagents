"""Shared user options through the CLI parser and MCP discovery."""

from itertools import product
import unittest
from unittest.mock import patch

from cli_subagents import cli, tools


class EntryContract(unittest.TestCase):
    def test_explicit_choices_reach_both_entry_points(self):
        runtimes = ("claude", "codex", "antigravity", "opencode")
        access = ("read", "edit", "full")
        with patch.object(tools, "offered_runtimes", return_value=runtimes):
            start = next(t for t in tools.definitions() if t["name"] == "subagent_start")
        props = start["inputSchema"]["properties"]
        self.assertEqual(props["runtime"]["enum"], list(runtimes))
        self.assertEqual(props["access"]["enum"], list(access))
        parser = cli.build_parser()
        for command, runtime, level in product(("run", "start"), runtimes, access):
            args = parser.parse_args([command, "task", "--runtime", runtime, "--access", level,
                                      "--strict-pins", "--read-first", "plan.md", "--read-first", "skill.md"])
            self.assertEqual((args.runtime, args.access), (runtime, level))
            self.assertTrue(args.strict_pins)
            self.assertEqual(args.read_first, ["plan.md", "skill.md"])

    def test_missing_access_stays_unset_until_resume_is_resolved(self):
        parser = cli.build_parser()
        for command in ("start", "run"):
            args = parser.parse_args([command, "task", "--resume-job", "old"])
            self.assertIsNone(args.access)
