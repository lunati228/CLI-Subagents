"""Properties of the account folder sync.

Rule: at every moment, a sync that dies at any file operation included, the user's own files in the account
folder are untouched and the last usable copy of a shared folder still exists; the next sync then ends where
an uninterrupted one would have.
"""

import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from cli_subagents import fsutil, sync

PLAN = sync.SyncPlan(whole=("agents",), folders=("skills",), files=("CLAUDE.md",))


REAL_COPYTREE = shutil.copytree


def copytree(source, target, symlinks=False, ignore=None, copy_function=None, *rest, **options):
    """shutil.copytree, but it looks copy2 up on every call, so a test can make a single file copy fail."""

    return REAL_COPYTREE(source, target, symlinks, ignore, lambda *args, **kwargs: shutil.copy2(*args, **kwargs),
                         *rest, **options)


class Crash(BaseException):
    """The process died: no later file operation happens, cleanup handlers included."""


class FailFrom:
    """Let `after` file operations through, then fail: one operation (an I/O error) or all of them (a crash)."""

    NAMES = {os: ("open", "mkdir", "rename", "replace", "link", "unlink", "rmdir", "fsync"), shutil: ("copy2", "copystat")}

    def __init__(self, after: int, crash: bool):
        self.left, self.crash, self.failed = after, crash, False
        self._patches = [patch.object(module, name, self._wrap(getattr(module, name)))
                         for module, names in self.NAMES.items() for name in names]

    def _wrap(self, real):
        def run(*args, **kwargs):
            self.left -= 1
            if self.left == -1 or (self.crash and self.left < 0):
                self.failed = True
                raise Crash if self.crash else OSError(5, "simulated I/O error")
            return real(*args, **kwargs)
        return run

    def __enter__(self):
        for item in self._patches:
            item.start()
        return self

    def __exit__(self, kind, value, trace):
        for item in self._patches:
            item.stop()
        return kind is Crash or (not self.crash and kind is not None and issubclass(kind, OSError))


def no_link(*args, **kwargs):
    raise OSError("links refused")


def tree(folder: Path) -> dict[str, bytes]:
    """Every file under `folder`, links followed."""

    return {Path(base, name).relative_to(folder).as_posix(): Path(base, name).read_bytes()
            for base, _, names in os.walk(folder, followlinks=True) for name in names}


def write_tree(folder: Path, files: dict[str, bytes]) -> None:
    if folder.exists():
        shutil.rmtree(folder)
    for name, data in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)


class SyncProperties(TempHome):
    """141b6ca/5a13009/9d12692/24bea73 CLI-14 and L5 (staged refresh, crash windows, adoption), CLI-16 (manifest
    entry kept until the removal lands), 0856b52 CLI-8 (an edited hard link)."""

    case = 0

    def start(self, g):
        """A primary setup and an account folder with files of the user's own, before the first sync."""

        type(self).case += 1
        self.source, self.target = self.root / f"p{self.case}", self.root / f"a{self.case}"
        self.skills = {name: self.files(g) for name in ("one", "two", "three")}
        for name, files in self.skills.items():
            write_tree(self.source / "skills" / name, files)
        write_tree(self.source / "agents", {"helper.md": b"helper"})
        (self.source / "CLAUDE.md").write_bytes(b"rules 1")
        self.target.mkdir()
        self.own = {}  # path in the account folder -> content the sync must never touch
        for path in g.sample(("skills/mine/SKILL.md", "skills/one/SKILL.md", "agents/mine.md", "CLAUDE.md")):
            self.put_own(path)

    @staticmethod
    def copy_dir(source, link):
        link.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, link)
        return "copy"

    def files(self, g):
        return {"SKILL.md": g.text().encode() + g.word().encode()} | {
            f"{g.choice(('', 'sub/'))}{index}": g.word().encode() for index in range(g.integer(0, 2))}

    def put_own(self, path):
        file = self.target / path
        file.parent.mkdir(parents=True, exist_ok=True)
        # Saved as editors do: a new file renamed over the old one, never through a hard link.
        file.with_name("new").write_bytes(b"mine")
        os.replace(file.with_name("new"), file)
        self.own[path] = b"mine"

    def run_sync(self, copies):
        report = sync.new_report()
        with (patch.object(os, "link", no_link if copies else os.link), patch.object(shutil, "copytree", copytree),
              patch.object(sync, "make_dir_link", self.copy_dir if copies else fsutil.make_dir_link)):
            sync.sync(self.source, self.target, PLAN, report)
        return report

    def change_primary(self, g):
        """Change, drop or keep each shared entry; returns the skills as they were before."""

        before = dict(self.skills)
        for name in list(self.skills):
            action = g.choice(("keep", "change", "change", "drop"))
            if action == "change":
                self.skills[name] = self.files(g)
                write_tree(self.source / "skills" / name, self.skills[name])
            elif action == "drop":
                del self.skills[name]
                shutil.rmtree(self.source / "skills" / name)
        if g.boolean():
            (self.source / "new").write_bytes(b"rules 2")
            os.replace(self.source / "new", self.source / "CLAUDE.md")
        return before

    def assert_own(self):
        for path, data in self.own.items():
            self.assertEqual((self.target / path).read_bytes(), data, path)

    def is_own(self, skill):
        return any(path.startswith(f"skills/{skill}/") for path in self.own)

    def assert_settled(self, copies):
        """The account folder is where an uninterrupted sync ends, and another sync changes nothing."""

        self.assert_own()
        shown = {entry.name for entry in (self.target / "skills").iterdir()}
        own = {path.split("/")[1] for path in self.own if path.startswith("skills/")}
        self.assertEqual(shown, set(self.skills) | own)
        for name, files in self.skills.items():
            if name not in own:
                self.assertEqual(tree(self.target / "skills" / name), files)
        self.assertEqual((self.target / "agents" / "helper.md").read_bytes(), b"helper")
        if "CLAUDE.md" not in self.own:
            self.assertEqual((self.target / "CLAUDE.md").read_bytes(), (self.source / "CLAUDE.md").read_bytes())
        again = self.run_sync(copies)
        for line in again["conflicts"]:  # only the user's own files may be left out of the sharing
            self.assertTrue(any(path.startswith(line.partition(":")[0]) for path in self.own), line)
        # A single file that had to be copied is tried as a hard link again each time.
        again["copied"] = [item for item in again["copied"] if item not in ("CLAUDE.md", "agents/helper.md")]
        self.assertEqual([again[key] for key in ("linked", "copied", "removed", "warnings")], [[], [], [], []])

    @prop(cases=30)
    def test_an_interrupted_sync_loses_nothing_and_the_next_one_finishes_it(self, g):
        copies = g.boolean(0.7)
        self.start(g)
        self.run_sync(copies)
        self.assert_settled(copies)
        if g.boolean(0.4):  # an edit of a synced file in the account folder makes it the user's
            path = g.choice(("CLAUDE.md", "skills/two/SKILL.md") if copies else ("CLAUDE.md",))
            self.put_own(path)
            if path != "CLAUDE.md":
                self.own |= {f"skills/two/{name}": data for name, data in self.skills["two"].items() if name != "SKILL.md"}
        before = self.change_primary(g)
        shared = tree(self.source)
        with FailFrom(g.integer(0, 70), crash=g.boolean()):
            self.run_sync(copies)
        self.assert_own()
        if copies:
            # The disk is full now, so nothing can be copied again: what was usable must still be there.
            with patch.object(shutil, "copy2", no_link):
                self.run_sync(copies)
            for name in set(before) & set(self.skills):
                if not self.is_own(name):
                    self.assertIn(tree(self.target / "skills" / name), (before[name], self.skills[name]), name)
        self.assertEqual(tree(self.source), shared, "the sync changed the primary setup")
        self.run_sync(copies)
        self.assert_settled(copies)

    @prop(cases=1)
    def test_dying_at_every_single_step_is_repaired(self, g):
        """The same rule for one refreshed, one dropped and one kept copy, with no step left to chance."""

        self.start(g)
        self.own.clear()
        shutil.rmtree(self.target)
        self.run_sync(copies=True)
        old = dict(self.skills)
        del self.skills["one"]
        self.skills["two"] = {"SKILL.md": b"version 2"}
        saved = self.root / f"saved{self.case}"
        shutil.copytree(self.target, saved)
        shutil.rmtree(self.source / "skills" / "one")
        write_tree(self.source / "skills" / "two", self.skills["two"])
        for crash in (True, False):
            step = 0
            while True:
                shutil.rmtree(self.target)
                shutil.copytree(saved, self.target)
                with FailFrom(step, crash) as failure:
                    self.run_sync(copies=True)
                if not failure.failed:
                    break
                with patch.object(shutil, "copy2", no_link):
                    self.run_sync(copies=True)
                self.assertIn(tree(self.target / "skills" / "two"), (old["two"], self.skills["two"]), (step, crash))
                self.run_sync(copies=True)
                self.assert_settled(copies=True)
                step += 1
            self.assertGreater(step, 10)

    @prop(cases=15)
    def test_a_link_the_user_pointed_elsewhere_stays(self, g):
        self.start(g)
        self.run_sync(False)
        elsewhere = self.root / f"dev{self.case}"
        write_tree(elsewhere, {"SKILL.md": b"work in progress"})
        link = self.target / "skills" / "two"
        fsutil.remove_link(link)
        fsutil.make_dir_link(elsewhere, link)
        self.change_primary(g)
        report = self.run_sync(False)
        self.assertEqual(tree(link), {"SKILL.md": b"work in progress"})
        self.assertTrue(any(line.startswith("skills/two:") for line in report["conflicts"]), report)
        self.assert_own()


if __name__ == "__main__":
    unittest.main()
