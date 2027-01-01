"""MCP panel negotiation over the same stdio server shipped with csa."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import cli, mcp_server
from cli_subagents.codex_panel import mcp


def initialize():
    return {"capabilities": {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": [mcp.MIME]}}}}


class PanelRegistration(TempHome):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"CODEX_THREAD_ID": "thread-demo", "CLI_SUBAGENTS_JOB_ID": "", "CLI_SUBAGENTS_DEPTH": "0"}))

    def test_command(self):
        with patch("cli_subagents.codex_panel.run", return_value=0) as run:
            self.assertEqual(cli.main(["panel", "--no-open", "--session", "sample"]), 0)
            run.assert_called_once_with(session="sample", no_open=True)

    def test_main_stdio(self):
        with subprocess.Popen(
            [sys.executable, "-m", "cli_subagents", "mcp"], text=True, encoding="utf-8",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).resolve().parents[1])},
        ) as process:
            deadline = threading.Timer(60, process.kill)
            deadline.start()
            try:
                def request(method, **params):
                    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
                    print(json.dumps(message), file=process.stdin, flush=True)
                    return json.loads(process.stdout.readline())

                result = request("initialize", **initialize())["result"]
                self.assertIn("resources", result["capabilities"])
                tools = request("tools/list")["result"]["tools"]
                names = [t["name"] for t in tools]
                self.assertIn("subagent_start", names)
                for name in ("subagent_panel", "subagent_panel_read"):
                    self.assertEqual(names.count(name), 1)
                panel, = [t for t in tools if t.get("_meta", {}).get("openai/ui", {}).get("entrypoints")]
                self.assertEqual(panel["name"], "subagent_panel")
                self.assertEqual(panel["_meta"]["openai/ui"]["entrypoints"], [{"type": "global"}, {"type": "thread"}])
                self.assertTrue(panel["annotations"]["readOnlyHint"])
                resource, = request("resources/list")["result"]["resources"]
                self.assertEqual(panel["_meta"]["ui"]["resourceUri"], resource["uri"])
                self.assertEqual(resource["uri"], mcp.RESOURCE["uri"])
                page, = request("resources/read", uri=resource["uri"])["result"]["contents"]
                self.assertIn("<script", page["text"])
                self.assertEqual(page["mimeType"], mcp.MIME)
                self.assertEqual(request("resources/read", uri="file:///not-allowed")["error"]["code"], -32002)
                result = request("tools/call", name=panel["name"], arguments={})["result"]
                token = result["_meta"]["panelData"]["panel"]
                self.assertNotIn(token, str(result["content"]))
                args = {"panel": token, "view": "jobs", "scope": "session"}
                data = request("tools/call", name="subagent_panel_read", arguments=args)["result"]
                self.assertEqual(data["_meta"]["panelData"]["jobs"], [])
                self.assertNotIn(token, str(data["content"]))
                request("initialize", **initialize())
                data = request("tools/call", name="subagent_panel_read", arguments=args)["result"]
                self.assertTrue(data["isError"])
            finally:
                deadline.cancel()
                process.stdin.close()
                process.wait(timeout=15)
            self.assertEqual(process.returncode, 0)

    def test_nested_session_cannot_open_resources(self):
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1"}):
            server = mcp_server.Server(lambda _: None)
            self.assertNotIn("resources", server._dispatch("initialize", initialize())["capabilities"])

    def test_only_capable_manager(self):
        for parent, options, capabilities in (
            ("job", {}, initialize()), ("", {"worker_job": "job"}, initialize()),
            ("", {"neutral": True}, initialize()), ("", {}, {}), ("", {}, {"capabilities": {"extensions": []}}),
        ):
            with (
                self.subTest(parent=parent, options=options, params=capabilities),
                patch.dict(os.environ, {"CLI_SUBAGENTS_JOB_ID": parent}),
            ):
                server = mcp_server.Server(lambda _: None, **options)
                result = server._dispatch("initialize", capabilities)
                self.assertNotIn("resources", result["capabilities"])
                tools = server._dispatch("tools/list", {})["tools"]
                self.assertFalse(any("panel" in t["name"] for t in tools))
                with self.assertRaises(mcp_server._RpcError):
                    server._dispatch("resources/list", {})
