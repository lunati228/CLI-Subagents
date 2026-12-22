"""Properties of the command sandbox's file policy: what it grants stays inside the approved folders.

Projects are generated with secrets, agent settings and git pointers at random depths. Only the
policy and the backend request are built; no sandbox starts.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest

from cli_subagents.sandbox import policy
from cli_subagents.sandbox.backends import get_backend
from cli_subagents.sandbox.model import Command, Policy, PolicyError
from helpers import TempHome
from prop import Gen, prop


def inside(path: str | Path, root: str | Path) -> bool:
    path, root = (Path(os.path.normcase(os.path.realpath(item))) for item in (path, root))
    return path == root or root in path.parents


class GrantTests(TempHome):
    SECRETS = (".env", ".env.local", "server.key", "id_rsa", "client.pem", ".ssh/known", "credentials.json")
    SETTINGS = (".mcp.json", "opencode.json", ".claude/settings.json", ".vscode/tasks.json", ".git/config")

    def setUp(self) -> None:
        super().setUp()
        self.outside = self.root / "elsewhere"
        for folder in (self.outside, self.user_home / ".ssh", self.user_home / ".claude", self.root / "tools"):
            folder.mkdir()
        self.count = 0

    def new_project(self) -> Path:
        self.count += 1
        project = self.root / f"work{self.count}"
        project.mkdir()
        return project

    def plant(self, project: Path, folders: list[str], name: str) -> Path:
        path = project.joinpath(*folders, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("made up\n", encoding="utf-8")
        return path

    @prop(cases=25)
    def test_only_the_approved_folders_are_writable_and_nothing_private_is_readable(self, g: Gen) -> None:
        """SBX-3, SBX-7..11, SBX-20, SBX-22, 85cfbee, f94ccd9."""

        project = self.new_project()
        deep = lambda: g.list(lambda: g.choice(["a", "b", "pkg"]), 0, 3)  # noqa: E731
        secrets = [self.plant(project, deep(), name) for name in g.sample(self.SECRETS)]
        settings = [self.plant(project, deep(), name) for name in g.sample(self.SETTINGS)]
        # A worktree's .git file that points where the project's author chose.
        target = g.choice([self.outside, self.user_home / ".ssh", self.user_home, self.root, self.home, Path(self.root.anchor),
                           "../../elsewhere", "//host.example/share", "\\\\host.example\\share", "", "a\0b"])
        self.plant(project, ["linked"], "x")
        (project / "linked" / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")
        env = {"PATH": os.pathsep.join([str(self.root / "tools"), str(self.user_home), str(self.user_home / ".ssh"), str(self.root)]),
               g.choice(["CARGO_HOME", "NUGET_PACKAGES", "GOPATH"]): str(g.choice([self.user_home, self.home, self.primary, self.root]))}

        value = policy.command_policy([str(project)], env)
        request = get_backend("mxc").request(value, Command([sys.executable], str(project), env))
        files = json.loads(json.dumps(request))["filesystem"]

        self.assertEqual([path for path in files["readwritePaths"] if not inside(path, project)], [])
        for secret in secrets:
            self.assertTrue(any(inside(secret, path) for path in files["deniedPaths"]), secret)
        for setting in settings:
            self.assertTrue(any(inside(setting, path) for path in [*files["deniedPaths"], *files["readonlyPaths"]]), setting)
        private = [self.home, self.user_home, self.user_home / ".ssh", self.user_home / ".claude", self.outside]
        for path in files["readonlyPaths"]:
            self.assertFalse(any(inside(folder, path) or (folder != self.user_home and inside(path, folder))
                                 for folder in private), path)

    @prop(cases=40)
    def test_a_folder_that_holds_or_lies_in_private_state_is_never_a_workspace(self, g: Gen) -> None:
        """SBX-5, SBX-11: refused in every spelling of the folder."""

        project = self.new_project()
        inner = project / g.choice([".git", ".claude", ".vscode", ".codex"]) / "x"
        inner.mkdir(parents=True)
        folder = g.choice([self.user_home, self.root, self.home, self.home / "jobs", self.user_home / ".ssh",
                           self.user_home / ".claude" / "x", Path(self.root.anchor), inner, inner.parent])
        text = str(folder)
        text = g.choice([text, text + os.sep, os.path.join(text, "x", ".."), os.path.join(str(project), "..", os.path.relpath(text, self.root))])
        with self.assertRaises(PolicyError, msg=text):
            policy.command_policy(g.shuffled([str(project), text]), {})

        # A workspace swapped for another folder after its approval is refused too.
        ids = policy.workspace_identities([str(project)])
        moved = project.with_name(project.name + "-old")
        project.rename(moved)
        if g.boolean():
            project.mkdir()
        if ids.get(str(project)):
            with self.assertRaises(PolicyError):
                policy.command_policy([str(project)], {}, expected_ids=ids)

    @prop(cases=100)
    def test_a_malformed_policy_or_command_is_refused(self, g: Gen) -> None:
        """c50872e, 8fe54e9: the launcher's request file fails closed."""

        good_policy = Policy([str(self.project)]).to_dict()
        good_command = Command([sys.executable], str(self.project), {}).to_dict()
        Policy.from_dict(good_policy)
        Command.from_dict(good_command)
        wrong = g.choice([None, 7, "x", {"a": 1}, [1], [""], ["a\0b"], [["x"]]])
        with self.assertRaises(PolicyError):
            Policy.from_dict({**good_policy, g.choice(["workspaces", "readonly", "denied", "pinned", "protected_names"]): wrong})
        with self.assertRaises(PolicyError):
            Policy.from_dict({**good_policy, "extra" + g.word(): []})
        key, bad = g.choice([("argv", []), ("argv", "x"), ("argv", [1]), ("cwd", ""), ("cwd", 3), ("env", []), ("env", {"A": 1}),
                             ("network", "all"), ("network", None), ("timeout", -1), ("timeout", "5"), ("timeout", float("nan")),
                             ("timeout", float("inf")), ("extra", 1)])
        with self.assertRaises(PolicyError, msg=f"{key}={bad!r}"):
            Command.from_dict({**good_command, key: bad})


if __name__ == "__main__":
    unittest.main()
