"""Harmless work the review gate used to refuse or send to a model, next to what must stay held back.

The cases are invented, modelled on the kinds of calls real jobs make.
"""

from __future__ import annotations

import unittest

from test_agy_review import TempCase

from cli_subagents.agy_review import commands, rules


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


if __name__ == "__main__":
    unittest.main()
