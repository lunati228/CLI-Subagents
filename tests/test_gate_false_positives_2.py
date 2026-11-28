"""Second round of real worker commands the gate refused by mistake (2026-11-28), and what it must still refuse."""

from __future__ import annotations

import unittest
from unittest import mock

from test_agy_review import TempCase

from cli_subagents.agy_review import paths, rules


class ShortNameTests(unittest.TestCase):
    def test_real_short_names_still_match(self) -> None:
        for part in ("progra~1", "server~1.pem", "creden~1.jso", "keys~1", "a~12", "runner~1"):
            with self.subTest(part=part):
                self.assertTrue(paths.SHORT_NAME_RE.fullmatch(part))

    def test_approximations_in_text_are_not_short_names(self) -> None:
        for part in ("~0.963", "~1", "~2x", "~", "about~0.5.", "a~b", "gain~0.9634", "toolongname~1"):
            with self.subTest(part=part):
                self.assertFalse(paths.SHORT_NAME_RE.fullmatch(part))


class SecondRoundTests(TempCase):
    def cmd(self, line: str, *, access: str = "edit", sandbox: bool = True) -> rules.Verdict:
        with mock.patch.object(paths, "IS_WINDOWS", True):
            return self.decide("run_command", {"CommandLine": line, "Cwd": str(self.ws)}, access=access, sandbox=sandbox)

    def test_inline_math_with_tilde_approximations(self) -> None:
        line = ('python -c "\nimport math\n# low-pass gain at 70Hz is ~ 1 / sqrt(1 + (70/250)^2) = 0.963\n'
                '# so m ~0.96 * p and the footstep peak ~2x\nprint(math.sqrt(2))\n"')
        for access, sandbox in (("read", False), ("edit", True), ("edit", False)):
            with self.subTest(access=access, sandbox=sandbox):
                verdict = self.cmd(line, access=access, sandbox=sandbox)
                self.assertNotEqual(verdict.action, "deny", verdict.reason)

    def test_short_name_paths_are_still_refused(self) -> None:
        self.assertEqual(self.cmd(f"Get-Content {self.ws}\\SERVER~1.PEM").action, "deny")
        for line in (f"type {self.user_home}\\CREDEN~1.JSO", "cat KEYS~1/key.txt"):
            with self.subTest(line=line):
                self.assertEqual(self.cmd(line).action, "review")

    def test_cleaning_up_inside_the_workspace_and_the_own_scratch_folder(self) -> None:
        (self.ws / "Microsoft").mkdir()
        (self.artifacts / "scratch").mkdir()
        line = (f"Remove-Item -Recurse -Force '{self.ws}\\Microsoft' -ErrorAction SilentlyContinue\n"
                f"Remove-Item -Recurse -Force '{self.artifacts}\\scratch' -ErrorAction SilentlyContinue")
        verdict = self.cmd(line)
        self.assertNotEqual(verdict.action, "deny", verdict.reason)

    def test_deleting_the_scratch_folder_itself_or_outside_stays_refused(self) -> None:
        for target in (self.artifacts, self.other, self.agent_home / ".gemini" / "antigravity-cli" / "brain"):
            with self.subTest(target=str(target)):
                verdict = self.cmd(f"Remove-Item -Recurse -Force '{target}'")
                self.assertEqual(verdict.action, "review")
        for root_target in (self.user_home, "C:\\"):
            with self.subTest(root_target=str(root_target)):
                self.assertEqual(self.cmd(f"Remove-Item -Recurse -Force '{root_target}'").action, "deny")


if __name__ == "__main__":
    unittest.main()
