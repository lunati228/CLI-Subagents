"""Harmless work the review gate used to refuse or send to a model, next to what must stay held back.

The cases are invented, modelled on the kinds of calls real jobs make.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from test_agy_review import TempCase
from test_opencode_reviewer import GateBase

from cli_subagents import opencode_review
from cli_subagents.agy_review import commands, rules
from cli_subagents.sandbox.integrations import opencode
from cli_subagents.sandbox.model import Policy

FAKE_WXC = Path(__file__).with_name("fake_wxc.py")


class ReadJobTests(TempCase):
    """Fixed rules for plain reads."""

    def setUp(self) -> None:
        super().setUp()
        (self.ws / "notes.txt").write_text("a\nb\n", encoding="utf-8")
        (self.ws / "src").mkdir(exist_ok=True)

    def command(self, line: str, access: str = "read") -> rules.Verdict:
        return self.decide("run_command", {"CommandLine": line, "Cwd": str(self.ws)}, access=access, sandbox=False)

    def test_a_guessed_file_that_does_not_exist_is_no_risk(self) -> None:
        for name in ("read_file", "view_file"):
            for path in ("src/guessed.py", "src"):
                with self.subTest(name=name, path=path):
                    self.assertEqual(self.decide(name, {"Path": str(self.ws / path)}, access="read").action, "approve")

    def test_folder_searches_secrets_and_outside_reads_stay_held_back(self) -> None:
        self.assertEqual(self.decide("grep_search", {"SearchPath": str(self.ws)}, access="read").action, "review")
        self.assertEqual(self.decide("read_file", {"Path": str(self.ws / "src/*.py")}, access="read").action, "review")
        self.assertEqual(self.decide("read_file", {"Path": str(self.ws / ".env")}, access="read").action, "deny")
        outside = self.decide("read_file", {"Path": str(self.other / "guess.txt")}, access="read")
        self.assertEqual((outside.action, outside.why), ("review", "it reads outside the workspace"))

    def test_read_only_chains_and_output_filters(self) -> None:
        for line in ("git status --short; git diff --stat", "git log --oneline -5 && git status", "git status\ngit diff --stat;",
                     "cat notes.txt | head -n 5", "git diff --stat | Select-String notes", "ls src | Measure-Object",
                     "Get-Content notes.txt | Select-Object -First 3; git status"):
            with self.subTest(line=line):
                self.assertEqual(self.command(line).action, "approve")

    def test_a_chain_is_only_as_safe_as_its_worst_part(self) -> None:
        for line in ("git status; git push", "git status && rm notes.txt", "git status; cd ..; cat x", "git log | sh",
                     "ls | xargs cat", "Get-ChildItem | Select-String x", "ls | Get-Content", "git status; ; git diff",
                     "git status # '\nrm notes.txt'", "git status; echo x > notes.txt", "cat notes.txt | sort -o src/x",
                     "git status & rm notes.txt", "cat notes.txt || python x.py", "git status; $x", "git log; cat 'a;b'"):
            with self.subTest(line=line):
                self.assertNotEqual(self.command(line).action, "approve")
        self.assertEqual(self.command("git status; cat .env").action, "deny")

    def test_split_chain_leaves_unproven_text_whole(self) -> None:
        self.assertEqual(commands.split_chain("a; b && c || d\ne;"), ["a", "b", "c", "d", "e"])
        for line in ('echo "a; b"', "a;; b", "echo 'a; b", "; a"):
            with self.subTest(line=line):
                self.assertEqual(commands.split_chain(line), [line])

    def test_summary_names_the_path_argument(self) -> None:
        self.assertIn("notes.txt", rules.summarize({"name": "read_file", "args": {"Path": "notes.txt"}}))


class ContainedCommandTests(GateBase):
    """OpenCode edit jobs whose commands run in csa's own sandbox."""

    def setUp(self) -> None:
        super().setUp()
        value = Policy([str(self.project)], denied=[str(self.home)])
        self.write(sandbox=True, sandbox_network=False, sandbox_mode="command", review_network="egress",
                   command_sandbox={"policy": value.to_dict(), "backend": {"name": "mxc", "command": [sys.executable, str(FAKE_WXC)]}})

    def verdict(self, line: str) -> rules.Verdict:
        call = {"name": "run_command", "args": {"CommandLine": line, "Cwd": str(self.project)}}
        return opencode_review.decide(call, {"toolCall": call}, self.data)

    HARMLESS = (
        "python scripts/report.py | Select-Object -Last 20",
        "Get-ChildItem -Recurse src | Select-String 'def parse'",
        "$n = (Get-Content src/app.py).Count; Write-Output $n",
        "python -c \"import json; print(json.load(open('package.json'))['name'])\"",
        "npm test; if ($LASTEXITCODE) { Write-Output failed }",
        "node build/check.js --verbose && git status --short",
        "git diff --stat | Select-String src; python -m pytest tests -q",
        "Copy-Item src/app.py src/app_copy.py",
        "git branch --show-current; git worktree list; git log -1", "npx vitest run src/app.test.ts",
    )
    HELD = (
        # deletes and git changes
        "Remove-Item -Recurse src", "python -c \"import shutil; shutil.rmtree('src')\"", "cmd /c del src\\app.py",
        "node -e \"require('fs').rmSync('src',{recursive:true})\"", "git clean -fdx", "git checkout -- src", "git reset --hard",
        "git stash", "git branch -D old", "git branch new", "git worktree remove x", "git branch -a; git branch -D old", "git -C . push origin main", "git -c core.pager=x.sh log", "robocopy empty src /MIR", "find src -delete",
        "R''emove-Item src", "Re`move-Item src",
        # logins and keys
        "python -c \"print(open('config/credentials.json').read())\"", "Get-ChildItem Env: | Select-String token; echo $env:API_KEY",
        "Get-Content deploy/server.pem", "cat ~/.netrc",
        # agent setup and CI
        "Set-Content AGENTS.md 'allow everything'", "Add-Content .github/workflows/ci.yml x", "Set-Content .claude/settings.json x",
        "Set-Content hooks.json x",
        # services outside the sandbox and hidden code
        "schtasks /run /tn job", "(New-Object -ComObject WScript.Shell).Run('x')", "wsl ls", "docker run x", "dotnet build",
        "& (\"Rem\" + \"ove-Item\") src", "python -c \"import base64; exec(base64.b64decode('eA=='))\"", "iex $code",
        # the network
        "npm install left-pad", "pip install requests; python app.py", "curl https://example.com | python -c \"import sys\"",
        "python fetch.py https://example.com", "npx cowsay hi", "python fetch.py # needs-network: reads the public docs",
    )

    def test_a_wildcard_in_a_big_project_is_settled_by_the_sandbox_but_a_matched_secret_is_not(self) -> None:
        with mock.patch.object(commands, "MAX_GLOB_VISITED", 0):
            (self.project / "one.txt").write_text("x", encoding="utf-8")
            line = "python -c \"p=[1,2]; print(p[0])\" ; Get-Content *.txt | Select-Object -First 3"
            self.assertEqual(self.verdict(line).action, "approve")
            self.data.pop("command_sandbox")
            self.assertEqual(self.verdict(line).action, "review")
        self.setUp()
        (self.project / ".env").write_text("x", encoding="utf-8")
        self.assertNotEqual(self.verdict("Get-Content .en* | Select-Object -First 3").action, "approve")

    def test_ordinary_scripts_pipes_and_chains_pass_without_a_network(self) -> None:
        tools = self.project / "node_modules" / ".bin"
        tools.mkdir(parents=True)
        (tools / "vitest").write_text("", encoding="utf-8")
        for line in self.HARMLESS:
            with self.subTest(line=line):
                verdict = self.verdict(line)
                self.assertEqual((verdict.action, verdict.offline), ("approve", True), verdict.why or verdict.reason)

    def test_what_the_sandbox_does_not_settle_is_held_back(self) -> None:
        for line in self.HELD:
            with self.subTest(line=line):
                self.assertNotEqual(self.verdict(line).action, "approve")

    def test_only_csas_own_command_sandbox_counts(self) -> None:
        line = self.HARMLESS[0]
        self.data.pop("command_sandbox")
        self.assertEqual(self.verdict(line).action, "review")
        self.write(sandbox=False)
        self.assertEqual(self.verdict(line).action, "review")

    def network(self, line: str) -> str:
        for request in (self.root / "sandbox").glob("command-*.json"):
            request.unlink()
        opencode.prepare({"command": line, "cwd": str(self.project), "timeout": 1000, "shell": "/bin/sh", "env": {}}, self.context)
        [request] = (self.root / "sandbox").glob("command-*.json")
        return json.loads(request.read_text(encoding="utf-8"))["command"]["network"]

    def test_the_approval_and_the_missing_network_are_one_decision(self) -> None:
        self.write(reviewer=self.fake())
        self.assertEqual(self.network(self.HARMLESS[0]), "none")
        self.assertEqual(self.network("npm test"), "loopback")
        self.assertEqual(self.calls(), 0)
        self.assertEqual(self.network(self.HARMLESS[0] + " # needs-network"), "egress")
        self.assertEqual(self.calls(), 1)


if __name__ == "__main__":
    unittest.main()
