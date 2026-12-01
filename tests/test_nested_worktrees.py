"""Nested helpers may work in other checkouts of the parent's git repository, and nowhere else outside it.

Regression from 0.2.54 (CORE-2): a loop orchestrator in a repo's checkout starts Builders in linked
worktrees under the workspace's `.worktrees` folder; those starts were refused.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

import test_runner_robustness as base
from cli_subagents import jobs
from cli_subagents.config import load_config, save_config
from cli_subagents.fsutil import make_dir_link
from cli_subagents.worktrees import repository_checkouts


def make_repo(path: Path) -> Path:
    (path / ".git" / "refs").mkdir(parents=True)
    (path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return path


def add_worktree(repo: Path, checkout: Path, name: str | None = None, *, pointer: Path | None = None) -> Path:
    """Register `checkout` as a linked worktree the way `git worktree add` does."""

    name = name or checkout.name
    entry = repo / ".git" / "worktrees" / name
    entry.mkdir(parents=True)
    (entry / "HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
    (entry / "commondir").write_text("../..\n", encoding="utf-8")
    (entry / "gitdir").write_text(f"{(pointer or checkout) / '.git'}\n", encoding="utf-8")
    checkout.mkdir(parents=True, exist_ok=True)
    (checkout / ".git").write_text(f"gitdir: {entry}\n", encoding="utf-8")
    return entry


class NestedWorktreeTests(base.RobustnessBase):
    def setUp(self):
        super().setUp()
        config = load_config()
        config.max_depth = 2
        save_config(config)
        self.workspace = self.root / "workspace"
        self.shared = self.workspace / ".worktrees"
        self.shared.mkdir(parents=True)
        self.repo = make_repo(self.workspace / "pool-ingest")
        self.unit_a = self.shared / "pool-ingest-a"
        self.unit_b = self.shared / "pool-ingest-b"
        add_worktree(self.repo, self.unit_a)
        add_worktree(self.repo, self.unit_b)

    def parent(self, cwd: Path, access: str = "edit", add_dirs: list[Path] | None = None) -> dict[str, str]:
        record = jobs.create_job(runtime="codex", prompt="parent", cwd=str(cwd), access=access,
                                 add_dirs=[str(item) for item in add_dirs or []], start=False)
        return {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": record["job_id"]}

    def helper(self, env: dict[str, str], cwd: Path, add_dirs: list[Path] | None = None) -> dict:
        with patch.dict(os.environ, env):
            return jobs.create_job(runtime="codex", prompt="helper", cwd=str(cwd), access="edit",
                                   add_dirs=[str(item) for item in add_dirs or []], start=False)

    def refused(self, env: dict[str, str], cwd: Path, add_dirs: list[Path] | None = None) -> None:
        with self.assertRaisesRegex(ValueError, "outside the parent job's authorized folders"):
            self.helper(env, cwd, add_dirs)

    def test_helper_may_start_in_a_registered_worktree_of_the_parents_repo(self):
        env = self.parent(self.repo)
        child = self.helper(env, self.unit_a)
        self.assertEqual(Path(child["cwd"]), self.unit_a.resolve())
        (self.unit_b / "src").mkdir()
        self.helper(env, self.unit_b / "src")
        self.helper(env, self.repo, add_dirs=[self.unit_b])

    def test_unregistered_folders_stay_refused(self):
        env = self.parent(self.repo)
        stray = self.shared / "pool-ingest-stray"
        stray.mkdir()
        for folder in (stray, self.shared, self.workspace):
            self.refused(env, folder)
        self.refused(env, self.repo, add_dirs=[stray])

    def test_worktree_of_another_repository_is_refused(self):
        other = make_repo(self.workspace / "research-agent")
        other_unit = self.shared / "research-agent-a"
        add_worktree(other, other_unit)
        env = self.parent(self.repo)
        self.refused(env, other_unit)
        self.refused(env, other)

    def test_parent_in_a_linked_worktree_reaches_main_checkout_and_sibling_worktrees(self):
        env = self.parent(self.unit_a)
        self.helper(env, self.repo)
        self.helper(env, self.unit_b)
        self.refused(env, self.shared)
        self.refused(env, self.workspace)

    def test_read_access_parent_also_gets_worktrees(self):
        env = self.parent(self.repo, access="read")
        with patch.dict(os.environ, env):
            jobs.create_job(runtime="codex", prompt="helper", cwd=str(self.unit_a), access="read", start=False)

    def test_worktree_in_parents_add_dirs_counts(self):
        elsewhere = self.root / "notes"
        elsewhere.mkdir()
        env = self.parent(elsewhere, add_dirs=[self.repo])
        self.helper(env, self.unit_a)

    def test_forged_git_files_grant_nothing(self):
        env = self.parent(self.repo)
        # A folder whose .git file names a real entry of the repo, but the entry points elsewhere.
        borrower = self.shared / "borrower"
        borrower.mkdir()
        (borrower / ".git").write_text(f"gitdir: {self.repo / '.git' / 'worktrees' / 'pool-ingest-a'}\n",
                                       encoding="utf-8")
        self.refused(env, borrower)
        # An entry registered in the repo whose folder never points back.
        target = self.shared / "unclaimed"
        target.mkdir()
        entry = self.repo / ".git" / "worktrees" / "unclaimed"
        entry.mkdir()
        (entry / "gitdir").write_text(f"{target / '.git'}\n", encoding="utf-8")
        (entry / "commondir").write_text("../..\n", encoding="utf-8")
        self.refused(env, target)
        # A .git file that points at another repository's entry.
        other = make_repo(self.workspace / "other")
        add_worktree(other, self.shared / "other-a")
        (target / ".git").write_text(f"gitdir: {other / '.git' / 'worktrees' / 'other-a'}\n", encoding="utf-8")
        self.refused(env, target)

    def test_parent_whose_git_file_points_elsewhere_gets_nothing(self):
        fake_parent = self.shared / "fake-parent"
        fake_parent.mkdir()
        (fake_parent / ".git").write_text(f"gitdir: {self.repo / '.git' / 'worktrees' / 'pool-ingest-a'}\n",
                                          encoding="utf-8")
        self.assertEqual(repository_checkouts(fake_parent), [])
        env = self.parent(fake_parent)
        self.refused(env, self.repo)
        self.refused(env, self.unit_a)

    def test_stale_entry_grants_nothing(self):
        env = self.parent(self.repo)
        shutil.rmtree(self.unit_b)
        self.unit_b.mkdir()  # the folder is back, but nothing ties it to the repo any more
        self.refused(env, self.unit_b)

    def test_entries_reached_through_links_are_refused(self):
        real = self.root / "real-unit"
        link = self.shared / "linked-unit"
        real.mkdir()
        if make_dir_link(real, link) == "copy":
            self.skipTest("this system can't create directory links")
        add_worktree(self.repo, real, "linked-unit", pointer=link)
        self.assertNotIn(real.resolve(), repository_checkouts(self.repo))
        env = self.parent(self.repo)
        self.refused(env, link)
        self.refused(env, real)

    def test_linked_git_metadata_is_refused(self):
        real_meta = self.root / "real-meta"
        real_meta.mkdir()
        (real_meta / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        linked_repo = self.workspace / "linked-repo"
        linked_repo.mkdir()
        if make_dir_link(real_meta, linked_repo / ".git") == "copy":
            self.skipTest("this system can't create directory links")
        self.assertEqual(repository_checkouts(linked_repo), [])

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_real_git_worktree_add_layout_is_accepted(self):
        repo = self.workspace / "real-repo"
        repo.mkdir()
        unit = self.shared / "real-repo-unit"
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        run = {"cwd": repo, "check": True, "capture_output": True,
               "env": {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}}
        subprocess.run([*git, "init", "-q"], **run)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], **run)
        subprocess.run([*git, "worktree", "add", "-q", "--detach", str(unit), "HEAD"], **run)
        self.assertEqual(set(repository_checkouts(repo)), {repo.resolve(), unit.resolve()})
        self.assertEqual(set(repository_checkouts(unit)), {repo.resolve(), unit.resolve()})
        self.helper(self.parent(repo), unit)
        self.helper(self.parent(unit), repo)


if __name__ == "__main__":
    unittest.main()
