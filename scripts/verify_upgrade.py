"""Replay a live package upgrade in disposable homes. Requires full Git history."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = {
    "0.2.111": "2ad1908c19a1539665747129c2e42db0a1329004",
    "0.2.110": "7d0b5394c9e89f2d1e0f3056e08b2b34c8b1dec6",
    "0.2.101": "e07e87cd23e62e6d4d23b654b84cb8a51cb6540f",
    "0.2.106": "baa2a51365248880f6a43f0da029d56a5bcdbd63",
}

# An existing MCP server keeps imported modules when a package upgrade replaces files.
SESSION = """
import json, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path("src").resolve()))
from cli_subagents import cli, mcp_server
assert cli.__version__ == sys.argv[3]
server = mcp_server.Server(lambda reply: print(json.dumps(reply)))
server.handle(json.loads(sys.stdin.readline()))
if sys.argv[2] == "discovered":
    server.handle({"id": 0, "method": "tools/list"})
shutil.copytree(sys.argv[1], "src/cli_subagents", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
for line in sys.stdin:
    server.handle(json.loads(line))
from cli_subagents import fsutil
for child in fsutil._SPAWNED:
    child.wait(timeout=20)
"""


class Upgrade(unittest.TestCase):
    def test_existing_server_can_load_tools_and_start_a_job_after_upgrade(self):
        for version, revision in PREVIOUS.items():
            with self.subTest(version=version):
                self.check_upgrade(version, revision)

    def test_new_plugin_hook_is_harmless_with_an_older_package(self):
        group = json.loads((ROOT / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
        command = group["hooks"][0]["command"].split()
        self.assertEqual(command[0], "csa")
        for version, revision in PREVIOUS.items():
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                archive = subprocess.check_output(["git", "archive", "--format=zip", revision, "src"], cwd=ROOT)
                with ZipFile(io.BytesIO(archive)) as files:
                    files.extractall(tmp)
                env = {**os.environ, "PYTHONPATH": str(Path(tmp) / "src"), "CLI_SUBAGENTS_HOME": tmp, "HOME": tmp, "USERPROFILE": tmp}
                done = subprocess.run([sys.executable, "-m", "cli_subagents", *command[1:]], input=b'{"tool_name": "Agent"}',
                                      cwd=tmp, env=env, capture_output=True, timeout=60, check=False)
                # Exit code 2 would deny every native agent until the package is updated too.
                self.assertEqual((done.returncode, done.stdout), (0, b""), done.stderr)

    def check_upgrade(self, version, revision):
        archive = subprocess.check_output(["git", "archive", "--format=zip", revision, "src"], cwd=ROOT)
        for stage in ("initialized", "discovered"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                with ZipFile(io.BytesIO(archive)) as files:
                    files.extractall(home)
                profile = home / "primary"
                profile.mkdir()
                (home / "config.toml").write_text(
                    "[claude]\nprimary = " + json.dumps(str(profile)) +
                    '\n[[claude.accounts]]\nname = "sample"\nhome = ' + json.dumps(str(home / "sample")),
                    encoding="utf-8")
                env = {k: v for k, v in os.environ.items() if k.upper() in {
                    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR", "LANG"}}
                env.update(HOME=tmp, USERPROFILE=tmp, CLI_SUBAGENTS_HOME=tmp, CLAUDE_CONFIG_DIR=str(profile),
                           CODEX_HOME=str(home / "codex"), PYTHONUTF8="1",
                           CLI_SUBAGENTS_CLAUDE_COMMAND=json.dumps([sys.executable, str(ROOT / "tests/fake_claude.py")]))
                (home / "project").mkdir()
                arguments = dict(prompt="check", cwd=str(home / "project"), account="sample", access="read", wait_seconds=20)
                requests = [
                    {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"id": 2, "method": "tools/list"},
                    {"id": 3, "method": "tools/call", "params": {"name": "subagent_start", "arguments": arguments}},
                ]
                data = "".join(json.dumps({"jsonrpc": "2.0", **msg}) + "\n" for msg in requests)
                result = subprocess.run([sys.executable, "-I", "-B", "-c", SESSION, str(ROOT / "src/cli_subagents"),
                                         stage, version],
                                        input=data, encoding="utf-8", cwd=tmp, env=env, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                replies = {item["id"]: item for item in map(json.loads, result.stdout.splitlines())}
                self.assertIn("result", replies[2], replies[2])
                self.assertFalse(replies[3]["result"]["isError"], replies[3])
                response = json.loads(replies[3]["result"]["content"][0]["text"])
                self.assertEqual(response["result"], "done on sample")


if __name__ == "__main__":
    unittest.main()
