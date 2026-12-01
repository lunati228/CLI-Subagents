"""The job tools in neutral mode (`csa mcp --host antigravity --neutral`): what an Antigravity worker
that may start helpers sees never names the product, and its waits end before agy's tool call does."""

import json
import os
import re
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import mcp_server, tools

PRODUCT = re.compile(r"cli[ _-]?subagents|\bcsa\b", re.IGNORECASE)


class NeutralServerTests(TempHome):
    def exchange(self, *requests, **options):
        out = []
        server = mcp_server.Server(out.append, **options)
        for request in requests:
            server.handle(request)
        return out

    def test_the_neutral_server_never_names_the_product(self):
        replies = self.exchange(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "jetski"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            host="antigravity", neutral=True,
        )
        text = json.dumps(replies)
        self.assertIsNone(PRODUCT.search(text), PRODUCT.search(text))
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "subagents")
        names = [tool["name"] for tool in replies[1]["result"]["tools"]]
        self.assertIn("subagent_peek", names)
        # Without --neutral nothing changes.
        plain = json.dumps(self.exchange({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}))
        self.assertIn("csa enforces", plain)

    def test_errors_and_hints_are_neutral(self):
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "5"}):
            replies = self.exchange(
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "subagent_start", "arguments": {"prompt": "x", "cwd": "C:/nowhere"}}},
                host="antigravity", neutral=True,
            )
        result = replies[0]["result"]
        self.assertTrue(result["isError"])
        self.assertIn("nested delegation is disabled", result["content"][0]["text"])
        self.assertIsNone(PRODUCT.search(result["content"][0]["text"]))

    def test_neutral_text_keeps_paths_and_identifiers(self):
        text = (r"run `csa message 20261201-000000-abcdef --watch` or csa peek 20261201-000000-abcdef; "
                r"Note from CLI Subagents: C:\GitHub\CLI-Subagents\src\cli_subagents\jobs.py, cli_subagents.jobs, csa_home")
        neutral = tools.neutral_text(text)
        self.assertIn("subagent_message", neutral)
        self.assertIn("subagent_peek 20261201-000000-abcdef", neutral)
        self.assertIn(r"C:\GitHub\CLI-Subagents\src\cli_subagents\jobs.py", neutral)
        self.assertIn("cli_subagents.jobs, csa_home", neutral)
        self.assertIsNone(PRODUCT.search(neutral.replace(r"C:\GitHub\CLI-Subagents\src\cli_subagents\jobs.py", "")
                                         .replace("cli_subagents.jobs, csa_home", "")))

    def test_waits_from_an_agy_worker_end_before_its_tool_call_times_out(self):
        self.assertTrue(tools._is_codex("antigravity"))
        self.assertEqual(tools._wait({"wait_seconds": 600}, "antigravity"), tools.CODEX_MAX_WAIT_SECONDS)


if __name__ == "__main__":
    unittest.main()
