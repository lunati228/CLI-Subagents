"""`csa scratch` with real git repositories and links in temporary folders."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import cli, scratch
from cli_subagents.config import load_config, save_config
from cli_subagents.fsutil import is_link, make_dir_link


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class ScratchHome(TempHome):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig")}))
        (self.root / "gitconfig").write_text("[user]\nname = t\nemail = t@example.invalid\n[core]\nautocrlf = false\n"
                                             "[init]\ndefaultBranch = main\n", encoding="utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        self.repo = self.root / "code" / "shop"
        self.repo.mkdir(parents=True)
        self.git("init", "-q")
        self.write(self.repo, {".gitignore": "node_modules/\n.venv/\nbuild/\n.env\n", "a.txt": "a\n", "b.txt": "b\n",
                               "old.txt": "old\n", "src/one.py": "1\n", "src/two.py": "2\n"})
        self.git("add", "-A")
        self.git("commit", "-qm", "first")
        os.chdir(self.repo)

    def git(self, *args, cwd=None, check=True):
        done = subprocess.run(["git", *args], cwd=cwd or self.repo, capture_output=True, text=True, encoding="utf-8")
        if check:
            self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def write(self, folder, files):
        for name, text in files.items():
            path = folder / name
            if text is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))

    def files(self, folder):
        """Every file by its path, links and .git left out."""

        found = {}
        for path, folders, names in os.walk(folder):
            folders[:] = [name for name in folders if name != ".git" and not is_link(Path(path) / name)]
            for name in names:
                if name != ".git":
                    file = Path(path) / name
                    found[file.relative_to(folder).as_posix()] = file.read_bytes().decode("utf-8")
        return found

    def run_csa(self, *argv, cwd=None):
        out, err = io.StringIO(), io.StringIO()
        before = os.getcwd()
        os.chdir(cwd or self.repo)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["scratch", *map(str, argv)])
        finally:
            os.chdir(before)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv, cwd=None):
        code, out, err = self.run_csa(*argv, cwd=cwd)
        self.assertEqual(code, 0, err)
        return out

    def refused(self, *argv, cwd=None):
        code, out, err = self.run_csa(*argv, cwd=cwd)
        self.assertEqual((code, out), (2, ""), err)
        return err

    def make(self, name="try", *argv, cwd=None):
        return Path(self.ok("make", name, *argv, cwd=cwd).strip())

    def worktrees(self):
        return self.git("worktree", "list", "--porcelain").count("worktree ")


class MakeTests(ScratchHome):
    def test_a_copy_has_every_file_of_the_checkout_and_shows_the_uncommitted_ones_as_the_diff(self):
        self.write(self.repo, {"a.txt": "changed\n", "old.txt": None, "new/file.txt": "new\n", "b.txt": "staged\n",
                               ".env": "secret\n", "build/out": "x\n"})
        self.git("add", "b.txt")
        self.write(self.repo, {"b.txt": "staged, then changed\n"})
        before = self.git("status", "--porcelain"), (self.repo / ".git" / "index").read_bytes()
        stashes = self.git("stash", "list")
        copy = self.make()
        self.assertEqual(copy, self.root / "code" / ".worktrees" / "shop-try")
        expected = {name: text for name, text in self.files(self.repo).items() if name not in (".env", "build/out")}
        self.assertEqual(self.files(copy), expected)
        self.assertEqual(self.git("diff", "HEAD", "--name-status", cwd=copy).split(),
                         ["M", "a.txt", "M", "b.txt", "A", "new/file.txt", "D", "old.txt"])
        self.assertEqual(self.git("diff", cwd=copy), "")  # all of it is staged
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=copy), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.git("branch", "--show-current", cwd=copy).strip(), "")
        self.assertEqual((self.git("status", "--porcelain"), (self.repo / ".git" / "index").read_bytes()), before)
        self.assertEqual(self.git("stash", "list"), stashes)
        self.assertEqual(self.ok("diff", copy), "")

    def test_it_works_from_a_folder_inside_the_checkout_and_runs_no_hooks(self):
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_bytes(b"#!/bin/sh\necho ran > hook-ran.txt\n")
        hook.chmod(0o755)
        copy = self.make(cwd=self.repo / "src")
        self.assertEqual(self.files(copy), self.files(self.repo))

    def test_a_change_made_right_after_a_commit_is_seen(self):
        """git looks at an index file's own time to notice such a change, so the copied index keeps it."""

        for number in range(5):
            self.write(self.repo, {"a.txt": f"{number}\n"})
            self.git("add", "-A")
            self.write(self.repo, {"a.txt": f"{number + 5}\n"})
            copy = self.make(f"n{number}")
            self.assertEqual((copy / "a.txt").read_text(), f"{number + 5}\n")

    def test_where_a_copy_may_lie(self):
        chosen = self.make("one", "--folder", self.root / "elsewhere" / "mine")
        self.assertEqual(chosen, self.root / "elsewhere" / "mine")
        for argv, message in (
            (("two", "--folder", self.repo / "sub"), "would lie inside the git checkout"),
            (("two", "--folder", chosen / "sub"), "would lie inside the git checkout"),
            (("one", "--folder", chosen), "exists already"),
            (("../two",), "the name may hold"), (("a b",), "the name may hold"), (("dot.",), "the name may hold"),
        ):
            with self.subTest(argv=argv):
                self.assertIn(message, self.refused("make", *argv))
        self.assertIn("isn't inside a git checkout", self.refused("make", "x", cwd=self.root))
        empty = self.root / "empty"
        empty.mkdir()
        self.git("init", "-q", cwd=empty)
        self.assertIn("has no commit yet", self.refused("make", "x", cwd=empty))
        self.assertEqual(self.worktrees(), 2)

    def test_the_folder_from_the_config(self):
        (self.home / "config.toml").write_text(f"[scratch]\nfolder = {json.dumps(str(self.root / 'copies'))}\n", encoding="utf-8")
        self.assertEqual(self.make(), self.root / "copies" / "shop-try")
        (self.home / "config.toml").write_text(
            f"[scratch]\nfolder = {json.dumps(str(self.root / 'by' / '{parent}' / 'copies'))}\n", encoding="utf-8")
        self.assertEqual(self.make("next"), self.root / "by" / self.repo.parent.name / "copies" / "shop-next")
        config = load_config()
        save_config(config)
        self.assertEqual(load_config().scratch_folder, config.scratch_folder)
        for text, message in (('[scratch]\nfolder = "copies"\n', "full path"), ("[scratch]\nfolder = 3\n", "full path"),
                              ('[scratch]\nfoldr = "x"\n', "takes only folder")):
            (self.home / "config.toml").write_text(text, encoding="utf-8")
            with self.subTest(text=text):
                self.assertIn(message, self.refused("make", "x"))

    def test_a_nested_repository_is_named_and_left_out(self):
        for name in ("inner", "bare-new"):
            (self.repo / name).mkdir()
            self.git("init", "-q", cwd=self.repo / name)
        self.write(self.repo / "inner", {"f": "f\n"})
        self.git("add", "-A", cwd=self.repo / "inner")
        self.git("commit", "-qm", "x", cwd=self.repo / "inner")
        code, out, err = self.run_csa("make", "try")
        self.assertEqual(code, 0, err)
        self.assertIn("not copied, because they are git repositories of their own:\n  bare-new\n  inner", err)
        self.assertNotIn("inner", self.git("status", "--porcelain", cwd=out.strip()))

    def test_a_failed_make_leaves_nothing_behind(self):
        (self.repo / "node_modules").mkdir()
        with patch.object(scratch, "make_dir_link", side_effect=OSError("no links here")):
            self.assertIn("no links here", self.refused("make", "try", "--link", "node_modules"))
        self.assertEqual((self.worktrees(), list((self.root / "code" / ".worktrees").iterdir())), (1, []))
        self.assertEqual(list((self.home / "state" / "scratch").glob("*.json")), [])
        self.make()


class DiffAndLandTests(ScratchHome):
    def test_diff_shows_only_what_changed_in_the_copy(self):
        self.write(self.repo, {"a.txt": "mine, uncommitted\n", "new.txt": "mine, untracked\n"})
        copy = self.make()
        self.write(copy, {"b.txt": "theirs\n", "made.txt": "made\n"})
        self.write(self.repo, {"src/one.py": "changed in the checkout\n"})
        patch_text = self.ok("diff", copy)
        self.assertIn("+theirs", patch_text)
        self.assertIn("+++ b/made.txt", patch_text)
        for name in ("a.txt", "new.txt", "one.py"):
            self.assertNotIn(name, patch_text)
        # Committed in the copy, taken out of its index and ignored: all still the same change.
        self.git("add", "-A", cwd=copy)
        self.git("commit", "-qm", "work", cwd=copy)
        self.assertEqual(self.ok("diff", copy), patch_text)
        self.git("rm", "-q", "--cached", "new.txt", cwd=copy)
        self.write(copy, {".gitignore": (copy / ".gitignore").read_text() + "new.txt\n"})
        self.assertNotIn("new.txt\n+++ /dev/null", self.ok("diff", copy))

    def test_land_applies_adds_changes_and_deletes_and_leaves_the_rest_alone(self):
        self.write(self.repo, {"a.txt": "mine, uncommitted\n", "new.txt": "mine, untracked\n"})
        copy = self.make()
        self.write(copy, {"b.txt": "theirs\n", "deep/er/made.txt": "made\n", "src/one.py": None, "src/two.py": None,
                          "crlf.txt": "one\r\ntwo\r\n", "\u00fcber \u00df.txt": "name\n"})
        index = (self.repo / ".git" / "index").read_bytes()
        os.chmod(self.repo / "src" / "one.py", 0o444)
        out = self.ok("land", copy)
        for name in ("b.txt", "deep/er/made.txt", "src/one.py", "crlf.txt"):
            self.assertIn(name, out)
        self.assertEqual(self.files(self.repo), self.files(copy))
        self.assertFalse((self.repo / "src").exists())
        self.assertEqual((self.repo / ".git" / "index").read_bytes(), index)  # nothing is staged
        self.assertIn("Nothing to land", self.ok("land", copy))

    def test_land_refuses_and_changes_nothing_when_a_file_it_would_write_changed_too(self):
        cases = {
            "the same file": ({"a.txt": "copy\n", "b.txt": "copy\n"}, {"a.txt": "checkout\n"}, "a.txt"),
            "deleted there": ({"a.txt": "copy\n", "b.txt": "copy\n"}, {"a.txt": None}, "a.txt"),
            "deleted here": ({"a.txt": None, "b.txt": "copy\n"}, {"a.txt": "checkout\n"}, "a.txt"),
            "both added it": ({"x.txt": "copy\n", "b.txt": "copy\n"}, {"x.txt": "checkout\n"}, "x.txt"),
            "a folder in its place": ({"x": "copy\n", "b.txt": "copy\n"}, {"x/y.txt": "checkout\n"}, "x"),
            "a file in its folder's place": ({"x/y.txt": "copy\n", "b.txt": "copy\n"}, {"x": "checkout\n"}, "x/y.txt"),
            "an ignored folder in its place": ({"build": "copy\n", "b.txt": "copy\n"}, {"build/kept": "checkout\n"}, "build"),
        }
        for number, (name, (ours, theirs, conflict)) in enumerate(cases.items()):
            with self.subTest(name):
                copy = self.make(f"c{number}")
                self.write(copy, ours)
                self.write(self.repo, theirs)
                before = self.files(self.repo)
                message = self.refused("land", copy)
                self.assertIn("nothing was landed", message)
                self.assertIn(f"\n  {conflict}\n", message)
                self.assertNotIn("\n  b.txt", message)
                self.assertEqual(self.files(self.repo), before)
                self.git("reset", "-q", "--hard")
                self.git("clean", "-qfdx")

    def test_land_never_overwrites_an_ignored_file(self):
        copy = self.make()
        self.write(copy, {".env": "from the copy\n"})
        self.git("add", "-f", ".env", cwd=copy)
        self.write(self.repo, {".env": "secret\n"})
        self.assertIn("\n  .env\n", self.refused("land", copy))
        self.assertEqual((self.repo / ".env").read_text(), "secret\n")

    def test_other_changes_in_the_checkout_and_a_copy_that_landed_first_dont_block(self):
        first, second = self.make("first"), self.make("second")
        self.write(first, {"a.txt": "first\n", "from-first.txt": "x\n"})
        self.write(second, {"b.txt": "second\n"})
        self.write(self.repo, {"src/one.py": "changed meanwhile\n", "meanwhile.txt": "x\n"})
        self.git("add", "-A")
        self.git("commit", "-qm", "meanwhile")
        self.ok("land", first)
        self.ok("land", second)
        self.assertEqual({name: text for name, text in self.files(self.repo).items() if name != ".gitignore"}, {
            "a.txt": "first\n", "b.txt": "second\n", "from-first.txt": "x\n", "meanwhile.txt": "x\n", "old.txt": "old\n",
            "src/one.py": "changed meanwhile\n", "src/two.py": "2\n"})
        third = self.make("third")
        self.write(third, {"a.txt": "third\n"})
        self.write(first, {"a.txt": "first again\n"})
        self.ok("land", third)
        self.assertIn("\n  a.txt\n", self.refused("land", first))  # the same file: now it does

    def test_a_copy_can_land_again(self):
        copy = self.make()
        self.write(copy, {"a.txt": "one\n", "x.txt": "one\n"})
        self.ok("land", copy)
        self.write(copy, {"a.txt": "two\n", "x.txt": None, "b.txt": "two\n"})
        self.ok("land", copy)
        self.assertEqual(self.files(self.repo), self.files(copy))
        self.write(copy, {"a.txt": "a\n"})  # as at the start, which the checkout no longer has
        self.ok("land", copy)
        self.assertEqual((self.repo / "a.txt").read_text(), "a\n")

    def test_a_file_landed_before_doesnt_block_when_another_copy_changed_it_since(self):
        first = self.make("first")
        self.write(first, {"a.txt": "first\n"})
        self.ok("land", first)
        second = self.make("second")
        self.write(second, {"a.txt": "second\n"})
        self.ok("land", second)
        self.write(first, {"b.txt": "first\n"})
        code, out, err = self.run_csa("land", first)
        self.assertEqual((code, out.splitlines()[1:]), (0, ["  b.txt"]), err)
        self.assertIn("a.txt was landed before", err)
        self.assertEqual((self.repo / "a.txt").read_text() + (self.repo / "b.txt").read_text(), "second\nfirst\n")
        # Taken back in the checkout, a landed change can land again.
        self.git("checkout", "-q", "--", "b.txt")
        self.assertIn("\n  b.txt", self.ok("land", first))
        self.assertEqual((self.repo / "b.txt").read_text(), "first\n")

    def test_a_landing_that_stops_partway_goes_on_when_repeated(self):
        copy = self.make()
        self.write(copy, {"a.txt": None, "b.txt": "new\n"})
        real = scratch.Checkout.git

        def broken(checkout, *args, **options):
            if args[0] == "checkout-index":
                raise scratch.ScratchError("b.txt is in use")
            return real(checkout, *args, **options)

        with patch.object(scratch.Checkout, "git", broken):
            self.assertIn("stopped partway", self.refused("land", copy))
        self.assertIn("neither landed", self.refused("remove", copy))
        self.ok("land", copy)
        self.assertEqual(self.files(self.repo), self.files(copy))

    def test_a_rename_that_only_changes_the_case_lands(self):
        copy = self.make()
        os.rename(copy / "a.txt", copy / "tmp")
        os.rename(copy / "tmp", copy / "A.txt")
        self.git("config", "core.ignorecase", "false")
        self.git("rm", "-q", "--cached", "a.txt", cwd=copy)
        self.git("add", "A.txt", cwd=copy)
        self.ok("land", copy)
        self.assertIn("A.txt", os.listdir(self.repo))
        self.assertNotIn("a.txt", os.listdir(self.repo))

    def test_a_copy_of_a_copy_lands_in_the_copy_it_was_made_from(self):
        (self.repo / "node_modules").mkdir()
        self.write(self.repo, {"node_modules/dep.js": "dep\n"})
        builder = self.make("builder", "--link", "node_modules")
        self.write(builder, {"a.txt": "builder\n"})
        self.git("add", "-A", cwd=builder)
        review = self.make("review", "--link", "node_modules", cwd=builder)
        self.assertEqual(review.name, "shop-review")
        self.assertEqual((review / "a.txt").read_text(), "builder\n")
        self.assertEqual((review / "node_modules" / "dep.js").read_text(), "dep\n")
        self.assertEqual(self.ok("diff", review), "")
        self.write(review, {"b.txt": "review\n"})
        self.assertIn(str(builder), self.ok("land", review))
        self.assertEqual((builder / "b.txt").read_text(), "review\n")
        self.assertEqual((self.repo / "b.txt").read_text(), "b\n")
        self.ok("remove", review)
        self.assertTrue((builder / "node_modules" / "dep.js").is_file())
        self.ok("land", builder)
        self.assertEqual((self.repo / "a.txt").read_text() + (self.repo / "b.txt").read_text(), "builder\nreview\n")
        self.ok("remove", builder)
        self.assertEqual(self.files(self.repo)["node_modules/dep.js"], "dep\n")

    def test_no_command_uses_the_stash(self):
        real, seen = subprocess.run, []

        def run(argv, *args, **options):
            seen.append(argv)
            return real(argv, *args, **options)

        self.write(self.repo, {"a.txt": "mine\n"})
        with patch("cli_subagents.scratch.subprocess.run", run):
            copy = self.make()
            self.write(copy, {"b.txt": "x\n"})
            self.ok("diff", copy)
            self.ok("land", copy)
            self.ok("remove", copy)
        self.assertTrue(seen)
        self.assertFalse([argv for argv in seen if "stash" in argv])
        self.assertEqual(self.git("for-each-ref").count("\n"), 1)  # main, and no trace of csa


class LinkTests(ScratchHome):
    def outside(self, name):
        """A folder of dependencies that lies elsewhere, linked into the checkout, as in many worktrees."""

        target = self.root / "shared" / name
        self.write(target, {"dep/index.js": "dep\n", "top.txt": "top\n"})
        make_dir_link(target, self.repo / name, allow_copy=False)
        return target

    def test_links_lead_to_the_real_folders_and_removing_the_copy_spares_them(self):
        self.write(self.repo, {".venv/lib/site.py": "site\n"})  # a real folder in the checkout
        modules = self.outside("node_modules")  # a link there already
        copy = self.make("try", "--link", "node_modules", "--link", ".venv")
        self.assertTrue(is_link(copy / "node_modules") and is_link(copy / ".venv"))
        if os.name == "nt":
            self.assertFalse((copy / "node_modules").is_symlink(), "a junction, which needs no admin rights")
        self.assertEqual((copy / "node_modules" / "dep" / "index.js").read_text(), "dep\n")
        self.assertEqual(self.ok("diff", copy), "")
        make_dir_link(modules, copy / "src" / "worker-made", allow_copy=False)  # one csa doesn't know of
        self.ok("remove", copy, "--discard")
        self.assertFalse(os.path.lexists(copy))
        self.assertEqual(self.worktrees(), 1)
        self.assertEqual(self.files(modules), {"dep/index.js": "dep\n", "top.txt": "top\n"})
        self.assertEqual((self.repo / ".venv" / "lib" / "site.py").read_text(), "site\n")
        self.assertTrue(is_link(self.repo / "node_modules"))

    def test_a_linked_folder_is_never_landed(self):
        self.outside("node_modules")
        copy = self.make("try", "--link", "node_modules")
        self.write(copy, {".gitignore": "", "b.txt": "x\n"})  # no longer ignored in the copy
        self.assertNotIn("dep/index.js", self.ok("diff", copy))
        self.ok("land", copy)
        self.assertTrue(is_link(self.repo / "node_modules"))

    def test_a_linked_folder_that_was_added_to_the_index_is_left_out(self):
        self.outside("node_modules")
        copy = self.make("try", "--link", "node_modules")
        self.write(copy, {"b.txt": "x\n"})
        blob = self.git("hash-object", "-w", "b.txt", cwd=copy).strip()
        for path in ("node_modules", "node_modules/dep/index.js"):  # what a symlink and a junction become in the index
            with self.subTest(path=path):
                self.git("update-index", "--add", "--replace", "--cacheinfo", f"100644,{blob},{path}", cwd=copy)
                self.assertNotIn("node_modules", self.ok("diff", copy))
                self.assertEqual(self.make("next", "--link", "node_modules", cwd=copy).name, "shop-next")
                self.ok("remove", copy.with_name("shop-next"))
        self.ok("land", copy)
        self.assertTrue(is_link(self.repo / "node_modules"))
        self.assertEqual((self.repo / "b.txt").read_text(), "x\n")

    def test_landing_never_writes_through_a_link_in_the_checkout(self):
        target = self.outside("build")
        self.write(self.repo, {".gitignore": (self.repo / ".gitignore").read_text() + "build\n"})  # also when it is a symlink
        copy = self.make()
        self.write(copy, {"build/top.txt": "from the copy\n", "build/new.txt": "from the copy\n"})
        self.git("add", "-f", "build", cwd=copy)
        self.assertIn("nothing was landed", self.refused("land", copy))
        self.assertEqual(self.files(target), {"dep/index.js": "dep\n", "top.txt": "top\n"})

    def test_a_link_in_the_place_of_a_new_file_is_left_alone(self):
        copy = self.make()
        self.write(copy, {"thing": "a file\n"})
        target = self.root / "shared"
        self.write(target, {"keep": "keep\n"})
        make_dir_link(target, self.repo / "thing", allow_copy=False)
        self.assertIn("nothing was landed", self.refused("land", copy))
        self.assertEqual(self.files(target), {"keep": "keep\n"})
        self.assertTrue(is_link(self.repo / "thing"))

    def test_only_ignored_folders_of_the_checkout_can_be_linked(self):
        self.write(self.repo, {"build/sub/x": "x\n", "plain/x": "x\n"})
        for names, message in (
            (("src",), "git doesn't ignore this folder"), (("plain",), "git doesn't ignore this folder"),
            (("missing",), "there is no folder"), (("../other",), "inside the checkout"),
            ((str(self.root),), "inside the checkout"), ((".",), "inside the checkout"),
            (("build", "build/sub"), "linked too"),
        ):
            with self.subTest(names=names):
                self.assertIn(message, self.refused("make", "try", *(part for name in names for part in ("--link", name))))
        self.git("add", "-f", "build/sub/x")
        self.assertIn("git tracks files in it", self.refused("make", "try", "--link", "build"))
        self.assertEqual(self.worktrees(), 1)


class RemoveTests(ScratchHome):
    def test_unsaved_changes_are_named_and_only_discard_drops_them(self):
        copy = self.make()
        self.write(copy, {"a.txt": "work\n", "new.txt": "work\n"})
        message = self.refused("remove", copy)
        self.assertIn("neither landed nor committed on a branch:\n  a.txt\n  new.txt\n", message)
        self.assertEqual((copy / "a.txt").read_text(), "work\n")
        self.git("add", "-A", cwd=copy)
        self.git("commit", "-qm", "on no branch", cwd=copy)
        self.assertIn("neither landed", self.refused("remove", copy))
        self.assertEqual(self.ok("remove", copy, "--discard"), f"Removed {copy}\n")
        self.assertFalse(os.path.lexists(copy))
        self.assertEqual((self.worktrees(), list((self.repo / ".git").glob("worktrees/*"))), (1, []))
        self.assertEqual(list((self.home / "state" / "scratch").glob("*.json")), [])

    def test_landed_or_committed_work_goes_without_asking(self):
        self.write(self.repo, {"new.txt": "uncommitted in the checkout\n"})
        landed, committed, untouched = self.make("landed"), self.make("committed"), self.make("untouched")
        self.write(landed, {"a.txt": "work\n"})
        self.ok("land", landed)
        self.write(landed, {"b.txt": "after landing\n"})
        self.assertIn("branch:\n  b.txt\n", self.refused("remove", landed))
        self.write(landed, {"b.txt": "b\n", "build/out": "ignored files don't count\n"})
        self.ok("remove", landed)
        self.git("switch", "-qc", "work", cwd=committed)
        self.write(committed, {"a.txt": "work\n", "b.txt": "more\n"})
        self.git("commit", "-qm", "work", "a.txt", cwd=committed)
        self.assertIn("branch:\n  b.txt\n", self.refused("remove", committed))
        self.git("commit", "-qm", "work", "b.txt", cwd=committed)
        self.ok("remove", committed)
        self.assertEqual(self.git("show", "work:b.txt"), "more\n")
        self.ok("remove", untouched)
        self.assertEqual(self.worktrees(), 1)

    def test_a_folder_csa_didnt_make_is_never_touched(self):
        own = self.root / "own"
        self.git("worktree", "add", "-q", "--detach", str(own))
        for folder in (own, self.repo, self.root / "code", self.root / "missing"):
            for action in ("remove", "diff", "land"):
                with self.subTest(folder=folder.name, action=action):
                    self.assertIn("csa didn't make", self.refused(action, folder))
        copy = self.make()
        shutil.move(copy, self.root / "moved")
        self.write(copy, {"mine.txt": "something else by now\n"})
        self.assertIn("isn't the copy csa made there", self.refused("remove", copy, "--discard"))
        self.assertTrue((copy / "mine.txt").is_file())

    def test_a_new_worktree_in_the_same_place_is_not_the_copy(self):
        copy = self.make()
        self.git("worktree", "remove", "--force", str(copy))
        self.git("worktree", "add", "-q", "--detach", str(copy))
        self.assertIn("isn't the copy csa made there", self.refused("remove", copy, "--discard"))
        self.assertTrue(copy.is_dir())

    def test_a_nested_repository_made_in_the_copy_is_unsaved_work(self):
        copy = self.make()
        (copy / "cloned").mkdir()
        self.git("init", "-q", cwd=copy / "cloned")
        self.assertIn("\n  cloned\n", self.refused("remove", copy))
        self.assertIn("\n  cloned\n", self.refused("land", copy))
        self.ok("remove", copy, "--discard")

    def test_not_from_inside_and_not_when_locked(self):
        copy = self.make()
        self.assertIn("this shell is inside", self.refused("remove", copy, cwd=copy / "src"))
        self.git("worktree", "lock", str(copy))
        self.assertIn("is locked", self.refused("remove", copy, "--discard"))
        self.git("worktree", "unlock", str(copy))
        self.ok("remove", copy)

    def test_an_interrupted_removal_goes_on_and_a_folder_already_gone_is_cleared(self):
        copy = self.make()
        self.write(copy, {"a.txt": "work\n"})
        with patch.object(scratch.os, "rmdir", side_effect=PermissionError("in use")):
            self.assertIn("isn't fully removed", self.refused("remove", copy, "--discard"))
        self.assertIn("isn't complete", self.refused("land", copy))
        self.ok("remove", copy)
        self.assertEqual((os.path.lexists(copy), self.worktrees()), (False, 1))
        gone = self.make("gone")
        shutil.rmtree(gone)
        self.assertIn("is gone", self.refused("diff", gone))
        self.ok("remove", gone)
        self.assertEqual(self.worktrees(), 1)

    @unittest.skipUnless(os.name == "nt", "Windows limits paths to 260 characters")
    def test_read_only_files_and_long_paths_go(self):
        copy = self.make()
        deep = "\\\\?\\" + str(copy) + "\\build"
        for _ in range(8):
            deep += "\\" + "d" * 40
        os.makedirs(deep)
        with open(deep + "\\file", "w") as handle:
            handle.write("x")
        os.chmod(deep + "\\file", 0o400)
        self.ok("remove", copy)
        self.assertFalse(os.path.lexists(copy))


if __name__ == "__main__":
    unittest.main()
