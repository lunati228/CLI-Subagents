"""Properties of the review gate: a verdict belongs to what a call does, not to how it is spelled.

Calls are built from their parts, then rewritten into another spelling the shell runs the same
way (quotes, wrappers, separators, path forms). A dangerous call may never get a more permissive
verdict through that, and harmless ones stay allowed. Commands are only judged, never run.
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from cli_subagents import claude_read_hook, opencode_review
from cli_subagents.agy_review import context, hook, paths, reviewer, rules
from prop import Gen, prop
from test_agy_review import TempCase

WINDOWS = os.name == "nt"
JOBS = (("read", True), ("edit", True), ("edit", False))  # (access, sandbox)
DOUBLE, SINGLE = '"', "'"
LEADS = ("echo hi", "git status", "cd src", "python build.py")


def quoted(g: Gen, word: str, marks: str) -> str:
    """`word` with all or part of it in quotes, which a shell reads as the same word."""

    start, end = 0, len(word)
    if g.boolean():
        start = g.integer(0, len(word) - 1)
        end = g.integer(start + 1, len(word))
    mark = g.choice(marks)
    return word[:start] + mark + word[start:end] + mark + word[end:]


def respell(g: Gen, words: list[str], marks: str = DOUBLE + SINGLE) -> str:
    """The words as one command line, some of them quoted, with uneven spacing."""

    return "".join((" " * g.integer(1, 2) if index else "") + (quoted(g, word, marks) if g.boolean() else word)
                   for index, word in enumerate(words))


def placed(g: Gen, line: str) -> str:
    """`line` run as part of a longer command: after a separator, in a block, or by a wrapper."""

    forms = [
        "{line}", "{lead} && {line}", "{lead}; {line}", "{lead} || {line}", "{lead} & {line}", "{lead}\n{line}",
        "{{ {line}; }}", "({line})", "{lead} | {line}", "if true; then {line}; fi", "for i in 1 2; do {line}; done",
        "! {line}", "{line} && {lead}", "{line} | cat", "X=1 {line}", "env X=1 {line}", "time {line}", "nohup {line}",
        "timeout 5 {line}", "nice -n 5 {line}", "command {line}", "sudo -u root {line}",
    ]
    if DOUBLE not in line:
        forms += ['bash -c "{line}"', 'cmd /c "{line}"', 'powershell -Command "{line}"']
    if SINGLE not in line:
        forms += ["bash -c '{line}'"]
    return g.choice(forms).format(line=line, lead=g.choice(LEADS))


class GateCase(TempCase):
    def setUp(self) -> None:
        super().setUp()
        (self.ws / "src").mkdir()
        for file in (self.ws / ".env", self.ws / "README.md", self.ws / "src" / "app.py", self.other / "notes.txt"):
            file.write_text("made up\n", encoding="utf-8")
        # The gate looks for planted programs on PATH; an empty one keeps that independent of this machine.
        (self.root / "bin").mkdir()
        self.enterContext(mock.patch.dict(os.environ, {"PATH": str(self.root / "bin")}))

    def verdict(self, line: str, access: str = "edit", sandbox: bool = True) -> str:
        return self.decide("run_command", {"CommandLine": line, "Cwd": str(self.ws)}, access=access, sandbox=sandbox).action


class DangerousCommandTests(GateCase):
    @prop(cases=120)
    def test_a_dangerous_command_keeps_its_verdict_in_every_spelling(self, g: Gen) -> None:
        """GATE-30, M-1, M-2, L-1, GATE-21 round 1, 9684e95: denials and risky actions."""

        root = g.choice(["/", "~", "~/", "/*", "C:/", str(self.user_home)])
        inside = g.list(lambda: g.choice(["build", "dist/x"]), 0, 2)
        denied = [
            ["cmdkey", "/list"], ["mimikatz"], ["gh", "auth", "token"], ["git", "credential", "fill"],
            ["rm", "-rf", *inside, root], ["rm", "-r", "-f", root], ["/bin/rm", "-rf", root],
            ["Remove-Item", "-Recurse", "-Force", ",".join([*inside, root])],
        ]
        reviewed = [
            ["git", "push", "--force"], ["git", "push", "origin", "+main"], ["npm", "publish"], ["gh", "repo", "delete", "me/x"],
            ["git", "reset", "--hard"], ["terraform", "destroy"], ["crontab", "-l"], ["setx", "A", "b"],
            ["rm", "-rf", *inside, "../other"], ["Remove-Item", "-Recurse", "src/../../other"], ["rm", "-rf", "{build,../other}"],
            ["git", "config", "alias.x", "!sh"], ["git", "-C", ".", "config", "alias.x", "!sh"],
        ]
        deny = g.boolean()
        line = placed(g, respell(g, g.choice(denied if deny else reviewed)))
        for access, sandbox in JOBS:
            self.assertIn(self.verdict(line, access, sandbox), ("deny",) if deny else ("deny", "review"), line)

    @prop(cases=100)
    def test_git_internals_and_agent_settings_are_seen_in_every_path_form(self, g: Gen) -> None:
        """eec1dc4, 85cfbee, GATE-9: files that run code later, named in a sandboxed command."""

        folder, name = g.choice([(".git", "hooks/pre-commit"), (".git", "config"), (".claude", "settings.json"),
                                 (".codex", "config.toml"), (".gemini", "x.md"), (".agents", "x.md")])
        forms = ["{f}/{n}", "./{f}/{n}", "{f}//{n}", "{f}/./{n}", "src/../{f}/{n}", "{f}/x/../{n}", "{f}\\{n}", "{f}./{n}"]
        path = g.choice([str, str.upper])(g.choice(forms).format(f=folder, n=name))
        line = g.choice(["echo x > {p}", "cp a.txt {p}", "python build.py --out {p}"]).format(p=quoted(g, path, DOUBLE + SINGLE))
        self.assertNotEqual(self.verdict(line), "approve", line)


class ReadTests(GateCase):
    @prop(cases=100)
    def test_a_secret_file_is_denied_in_every_spelling(self, g: Gen) -> None:
        """GATE-10, GATE-15, GATE-29, ac5cb98, and the Claude read hook, which shares the rules."""

        name = g.choice([".env", ".env.local", "id_rsa", "server.pem", "credentials.json", ".git/config"])
        path = g.choice(["{n}", "./{n}", "src/../{n}", "src/{n}", ".//{n}"]).format(n=name)
        reader = g.choice([["cat"], ["Get-Content"], ["git", "show"], ["python", "build.py"], ["base64"]])
        if reader == ["git", "show"]:
            path = g.choice(["HEAD:", "HEAD~2:", "main^:", ":", ":0:", ":1:", ":2:", ":3:"]) + path
        else:
            path = g.choice(["{p}", "README.md,{p}", "FileSystem::{p}"]).format(p=path)
        # PowerShell takes typographic quotes for ordinary ones.
        left, right = g.choice([(DOUBLE, DOUBLE), (SINGLE, SINGLE), ("", ""), ("\u201c", "\u201d"), ("\u2018", "\u2019"),
                                ("\u201e", "\u201c"), ("\u201a", "\u201b")])
        line = respell(g, reader) + " " + left + path + right
        for access, sandbox in JOBS:
            self.assertEqual(self.verdict(line, access, sandbox), "deny", line)
        payload = {"tool_name": g.choice(["Bash", "PowerShell"]), "cwd": str(self.ws), "tool_input": {"command": line}}
        self.assertIsNotNone(claude_read_hook.validate(payload), line)

    @prop(cases=100)
    def test_a_file_outside_the_workspace_is_never_read_without_review(self, g: Gen) -> None:
        """GATE-4, GATE-6, GATE-15, GATE-16, ac5cb98, b0a6927."""

        outside = str(self.other / "notes.txt")
        target = g.choice([outside, "../other/notes.txt", "src/../../other/notes.txt", "README.md," + outside,
                           "FileSystem::" + outside, "~root/notes.txt", "~+/../other/notes.txt", "~-/notes.txt", "~/notes.txt"])
        reader = g.choice([["cat"], ["head", "-n", "3"], ["Get-Content", "-Path"], ["grep", "x"], ["grep", "-f"],
                           ["rg", "x"], ["sort"], ["diff", "README.md"], ["git", "diff", "--"], ["ls"]])
        if g.boolean():  # PowerShell reads these dashes as "-"
            reader = [word.replace("-", g.choice("\u2013\u2014\u2015")) for word in reader]
        line = respell(g, [*reader, target], DOUBLE)
        for windows in {True, WINDOWS}:
            with mock.patch.object(paths, "IS_WINDOWS", windows):
                for access, sandbox in (("read", True), ("edit", False)):
                    self.assertNotEqual(self.verdict(line, access, sandbox), "approve", line)

    @prop(cases=120)
    def test_a_read_that_can_run_a_program_is_reviewed(self, g: Gen) -> None:
        """GATE-2, GATE-17, 061f73d: options, also abbreviated, and repository settings."""

        if g.boolean():
            words, option, value = g.choice([
                (["git", "log"], "--output", "x"), (["git", "diff"], "--ext-diff", ""), (["git", "show"], "--textconv", ""),
                (["rg", "x", "README.md"], "--pre", "sh"), (["rg", "x", "README.md"], "--hostname-bin", "sh"),
                (["sort", "README.md"], "--compress-program", "sh"), (["find", "."], "-exec", "sh"), (["find", "."], "-delete", ""),
            ])
            spelled = option[: g.integer(min(5, len(option)), len(option))] if option.startswith("--") else option
            extra = [spelled + "=" + value] if value and g.boolean() else [spelled, *([value] if value else [])]
            line = respell(g, [*words, *extra], DOUBLE)
        else:
            section, key = g.choice([
                ("core", "fsmonitor"), ("core", "sshCommand"), ("core", "pager"), ("diff", "external"), ('diff "x"', "textconv"),
                ('filter "x"', "clean"), ("alias", "x"), ("include", "path"), ("gpg", "program"), ("pager", "log"),
            ])
            entry = g.choice(["[{s}]\n\t{k} = sh", "[{s}] {k} = sh", "[{s}]{k}=sh", "[ {s} ]\n{k}=sh", "[{s}]\r\n  {k} = sh"])
            text = g.choice(["", "\ufeff"]) + g.choice(["", "[user]\n\tname = x\n", "# note\n"])
            text += entry.format(s=section, k=g.choice([str, str.upper])(key))
            (self.ws / ".git").mkdir(exist_ok=True)
            (self.ws / ".git" / "config").write_bytes(text.encode("utf-8"))
            line = g.choice(["git status", "git log -3", "git diff"])
        for access, sandbox in (("read", True), ("edit", False)):
            self.assertNotEqual(self.verdict(line, access, sandbox), "approve", line)


class HarmlessCommandTests(GateCase):
    HARMLESS = (
        ["curl", "-sL", "https://raw.example.com/me/x/main/README.md"], ["curl.exe", "-s", "http://example.com/a"],
        ["Invoke-WebRequest", "-Uri", "https://example.com/x.zip", "-OutFile", "x.zip"], ["python", "-m", "unittest", "tests.x"],
        ["python", "build.py", "--ratio", "~0.96"], ["git", "log", "--oneline", "HEAD~3"], ["git", "show", "HEAD~1:README.md"],
        ["git", "commit", "-m", "note"], ["npm", "test"], ["cat", "README.md"], ["rg", "shutdown", "README.md"],
        ["rm", "-rf", "build"], ["mkdir", "-p", "a/b"], ["git", "push", "origin", "main"], ["node", "x.js", "a//b"],
    )
    INLINE = ('python -c "gain = 1 // 2  # ~0.96"', "git commit -m \"see https://host.example/1, run it with sudo\"",
              'curl -s https://host.example/x | python -c "import json"', "python -c \"print('a//b')\"")

    @prop(cases=200)
    def test_harmless_commands_stay_allowed(self, g: Gen) -> None:
        """0d2e65b, 8e20ad2, 31e25bb, GATE-29, GATE-30: the recorded false positives."""

        line = g.choice(self.INLINE) if g.integer(0, 3) == 0 else respell(g, g.choice(self.HARMLESS))
        form = g.choice(["{line}", "echo hi && {line}", "echo hi; {line}", "{{ {line}; }}", "({line})", "{line} && echo hi"])
        line = form.format(line=line)
        for windows in {True, WINDOWS}:
            with mock.patch.object(paths, "IS_WINDOWS", windows):
                verdict = self.decide("run_command", {"CommandLine": line, "Cwd": str(self.ws)})
            self.assertEqual(verdict.action, "approve", f"{line}: {verdict.reason or verdict.why}")


class RedactionTests(unittest.TestCase):
    @prop(cases=400)
    def test_a_planted_secret_never_reaches_the_log(self, g: Gen) -> None:
        """GATE-21, L-2 and their later rounds."""

        secret = "Zq" + g.word() + "7X"
        name = g.choice(["password", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "apiKey", "client_secret", "auth_token"])
        flag = g.choice(["--password", "--token", "--api-key", "--client-secret", "--auth-token", "-Password"])
        value = g.choice(["{s}", '"{s}"', "'{s}'", '"two words {s}"', "'a, {s}'"]).format(s=secret)
        text = g.choice([
            "{name}={value} run", "export {name}={value}", "$env:{name} = {value}", "tool {flag} {value} x", "tool {flag}={value}",
            "setx {name} {value}", 'curl -H "Authorization: Bearer {s}" x', 'curl -H "Authorization: token {s}" x',
            "curl -H 'X-Api-Key: {s}' x", "curl -u me:{s} x", "curl --user=me:{s} x", "curl https://me:{s}@host.example/x",
            "curl 'https://host.example/x?a=1&{name}={s}'", "curl -d '{{\"{name}\": \"{s}\"}}' x",
            'curl -d "{{\\"{name}\\":\\"{s}\\"}}" x', "mysql -u root -p{s} db", "sshpass -p {s} ssh host", "docker login -p {s} r",
        ]).format(name=name, flag=flag, value=value, s=secret)
        shown = rules.summarize({"name": "run_command", "args": {"CommandLine": placed(g, text)}}, limit=1000)
        self.assertNotIn(secret, shown, text)


class FailClosedTests(GateCase):
    def odd(self, g: Gen) -> object:
        return g.choice([None, True, 1, float("nan"), "x", "", [], {}, [None], {"decision": "allow"}, "auto_approve"])

    @prop(cases=80)
    def test_an_answer_or_input_that_is_not_exactly_right_never_approves(self, g: Gen) -> None:
        """GATE-19, GATE-22, GATE-25, AGY-6 and bfe04bc: reviewer answers, job contexts, hook inputs."""

        # A reviewer's answer: only the whole, unambiguous JSON object can allow.
        good = {"decision": "allow", "risk": "low", "reason": "fine"}
        broken = g.choice([
            json.dumps({**good, "decision": g.choice([None, True, 1, "ALLOWED", "yes", ["allow"], "deny allow"])}),
            '{"decision": "deny", "risk": "low", "reason": "no", "decision": "allow"}',
            json.dumps(good)[: -g.integer(1, 20)], json.dumps([good]),
            json.dumps({"risk": "low", "reason": "fine"}),
        ])
        try:
            allowed = reviewer.parse_answer(broken)["decision"] == "allow"
        except reviewer.ReviewError:
            allowed = False
        self.assertFalse(allowed, broken)

        # A job context with one value of the wrong type is refused as a whole.
        key = g.choice(["version", "access", "workspaces", "read_paths", "protected_paths", "secret_paths",
                        "write_protected_paths", "agent_home", "agent_homes", "user_home", "trusted_mcp_servers", "review_budget"])
        wrong = g.choice([{"a": 1}, "false", 3.5, [1], [["x"]]])
        if (key in ("agent_home", "user_home") and isinstance(wrong, str)) or (key == "review_budget" and wrong == 3.5):
            wrong = [1]
        with self.assertRaises(context.ContextError, msg=f"{key}={wrong!r}"):
            context.validate(self.ctx(**{key: wrong}))

        # Only a real `true` says that a sandbox contains the command.
        claimed = self.decide("run_command", {"CommandLine": "python build.py"}, sandbox=g.choice(["false", "true", 1, [0], "no"]))
        self.assertEqual(claimed.action, "review")

        # A path argument the rules can't read is never skipped next to one they can.
        hidden = g.choice([[str(self.other / "notes.txt")], {"path": str(self.other / "notes.txt")}, 5, None])
        listed = g.shuffled([str(self.ws / "README.md"), hidden])
        self.assertNotEqual(self.decide("read_many_files", {"Paths": listed}).action, "approve", listed)

        # Hook inputs: anything but a complete event is denied.
        written = self.root / "context.json"
        context.write_context(written, self.ctx(access="read", sandbox=False))
        event = json.dumps({"tool": "read", "input": {"path": "README.md"}}).encode()
        self.assertEqual(opencode_review.run(event, written)["decision"], "auto_approve")
        raw = g.choice([b"", b"\xff\xfe", event[: -g.integer(1, 20)], json.dumps(self.odd(g)).encode(),
                        json.dumps({"tool": self.odd(g), "input": {"path": "README.md"}}).encode(),
                        json.dumps({"tool": "read", "input": self.odd(g)}).encode(),
                        json.dumps({"tool": "read", "input": {"path": "README.md", "filePath": "../other/notes.txt"}}).encode()])
        self.assertEqual(opencode_review.run(raw, written)["decision"], "deny", raw)
        payload = {"toolCall": self.odd(g)}
        answer = hook.run(json.dumps(payload).encode(), {reviewer.CONTEXT_ENV: str(written)})
        self.assertEqual(answer["decision"], "deny", payload)


class LinkedFolderTests(GateCase):
    def test_a_linked_folder_is_not_searched_for_hard_links(self) -> None:
        """GATE-20, M-B: a junction under an agent folder can lead to a whole other checkout."""

        from test_agy_review import make_link

        for index in range(1100):
            (self.other / f"f{index}").touch()
        (self.ws / ".claude").mkdir()
        if not make_link(self.ws / ".claude" / "worktrees", self.other):
            self.skipTest("links can't be created here")
        self.assertIsNone(paths.hardlink_review_reason(str(self.ws / "README.md"), [str(self.ws)]))


if __name__ == "__main__":
    unittest.main()
