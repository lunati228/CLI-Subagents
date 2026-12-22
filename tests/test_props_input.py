"""Properties of what csa reads from other programs: one bad frame never stops the MCP server, and piped
text arrives as it was written."""

import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

import helpers  # noqa: F401  (puts src on the path)
from prop import prop
from cli_subagents import claude_read_hook, cli, hooks, mcp_server

BAD_FRAMES = (b"{", b"\xff\xfe", b"[" * 100_000, b'{"id": ' + b"9" * 5000 + b"}", b"5", b"null", b'[1, "x"]',
              b'{"id": {}}')


class Piped:
    """Like sys.stdin on Windows: a pipe that Python would decode in the code page."""

    def __init__(self, data):
        self.buffer = io.BytesIO(data)

    def read(self):
        return self.buffer.read().decode("cp1252", "replace")


class InputProperties(unittest.TestCase):
    @prop(cases=60)
    def test_every_ping_is_answered_whatever_comes_between(self, g):
        frames, ids = [], []
        for number in range(g.integer(1, 8)):
            if g.boolean():
                frames.append(g.choice(BAD_FRAMES))
            half = json.loads('"\\ud83d"') if g.boolean(0.3) else ""  # UTF-8 can't store half an emoji
            frames.append(json.dumps({"jsonrpc": "2.0", "id": f"{number}{half}", "method": "ping"}).encode())
            ids.append(f"{number}{'?' if half else ''}")
        out = io.BytesIO()
        mcp_server.serve(io.BytesIO(b"\n".join(frames) + b"\n"), out)
        answers = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([item["id"] for item in answers if "result" in item], ids)

    @prop(cases=100)
    def test_piped_text_and_hook_events_arrive_as_written(self, g):
        text = g.text()
        with mock.patch.object(sys, "stdin", Piped(g.choice((b"", b"\xef\xbb\xbf")) + text.encode())):
            self.assertEqual(cli._read_stdin(), text.replace("\r\n", "\n").removeprefix("\ufeff"))
        event = {"tool_name": "Bash", "tool_input": {"command": text}}
        data = json.dumps(event, ensure_ascii=False).encode()
        self.assertEqual(hooks.read_input(Piped(data)), event)
        with mock.patch.object(claude_read_hook, "validate", side_effect=lambda payload: seen.append(payload)):
            seen = []
            with mock.patch("sys.stdout", io.StringIO()):
                claude_read_hook.main(Piped(data))
        self.assertEqual(seen, [event])

    def test_text_in_the_code_page_is_still_read(self):
        with mock.patch.object(sys, "stdin", Piped("caf\u00e9".encode("cp1252"))), \
                mock.patch.object(cli.locale, "getencoding", return_value="cp1252"):
            self.assertEqual(cli._read_stdin(), "caf\u00e9")

    def test_a_real_pipe(self):
        source = "import sys; from cli_subagents import cli; sys.stdout.buffer.write(cli._read_stdin().encode())"
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), "PYTHONUTF8": "0"}
        result = subprocess.run([sys.executable, "-c", source], input="Grüße 😀".encode(), capture_output=True, env=env)
        self.assertEqual(result.stdout.decode(), "Grüße 😀", result.stderr)


if __name__ == "__main__":
    unittest.main()
