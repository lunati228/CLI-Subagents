"""Regression tests for sync manifest damage (CLI-41), failed-removal retention
(CLI-16) and in-place copydir refresh (CLI-14)."""

import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import sync
from cli_subagents.fsutil import is_link, make_dir_link, tree_signature
from cli_subagents.runtimes.claude import SYNC_PLAN


class SyncSafetyTests(TempHome):
    def setUp(self):
        super().setUp()
        self.target = self.root / "account"
        self.target.mkdir()
        self.alpha_src = self.primary / "skills" / "alpha"
        self.alpha_src.mkdir(parents=True)
        (self.alpha_src / "SKILL.md").write_text("v1", encoding="utf-8")

    def run_sync(self):
        report = sync.new_report()
        sync.sync(self.primary, self.target, SYNC_PLAN, report)
        return report

    def manifest(self):
        return json.loads((self.target / sync.MANIFEST).read_text(encoding="utf-8"))

    def make_copydir(self):
        def copy_fallback(source, destination):
            shutil.copytree(source, destination)
            return "copy"

        with patch.object(sync, "make_dir_link", side_effect=copy_fallback):
            self.run_sync()

    # CLI-41: a non-dict manifest "items" must not crash the sync or lose files.
    def test_damaged_manifest_items_preserves_account_files(self):
        (self.primary / "CLAUDE.md").write_text("primary", encoding="utf-8")
        (self.target / "CLAUDE.md").write_text("account own", encoding="utf-8")
        account_dir = self.target / "skills" / "alpha"
        account_dir.mkdir(parents=True)
        (account_dir / "mine.txt").write_text("mine", encoding="utf-8")
        for bad_items in ([], "x"):
            with self.subTest(items=bad_items):
                (self.target / sync.MANIFEST).write_text(
                    json.dumps({"version": 2, "items": bad_items}), encoding="utf-8"
                )
                report = self.run_sync()
                self.assertEqual((account_dir / "mine.txt").read_text(encoding="utf-8"), "mine")
                self.assertEqual((self.target / "CLAUDE.md").read_text(encoding="utf-8"), "account own")
                self.assertTrue(
                    any(sync.MANIFEST in w and "damaged" in w for w in report["warnings"]),
                    report["warnings"],
                )

    # CLI-16: a failed removal must keep the manifest entry so the next sync retries.
    def test_failed_removal_retains_manifest_entry_and_next_sync_removes(self):
        self.make_copydir()
        account_dir = self.target / "skills" / "alpha"
        self.assertEqual(self.manifest()["items"]["skills/alpha"]["kind"], "copydir")
        shutil.rmtree(self.alpha_src)
        with patch.object(sync, "_remove", side_effect=OSError("locked")):
            report = self.run_sync()
        self.assertTrue(any("could not remove skills/alpha" in w for w in report["warnings"]), report["warnings"])
        self.assertTrue((account_dir / "SKILL.md").is_file())
        self.assertIn("skills/alpha", self.manifest()["items"])
        report = self.run_sync()
        self.assertFalse(account_dir.exists())
        self.assertIn("skills/alpha", report["removed"])
        self.assertNotIn("skills/alpha", self.manifest()["items"])

    # CLI-14: a partial staged copy leaves the old tree and manifest untouched.
    def test_failed_copydir_refresh_keeps_old_tree_and_retry_succeeds(self):
        (self.alpha_src / "sub").mkdir()
        (self.alpha_src / "sub" / "data.bin").write_bytes(b"\x00\x01data")
        self.make_copydir()
        before = self.manifest()
        (self.alpha_src / "SKILL.md").write_text("v2-new", encoding="utf-8")

        def fail_partway(source, destination):
            Path(destination).mkdir(parents=True)
            (Path(destination) / "partial.txt").write_text("partial", encoding="utf-8")
            raise OSError("disk full")

        with patch.object(sync.shutil, "copytree", side_effect=fail_partway):
            report = self.run_sync()
        self.assertTrue(any("could not sync skills/alpha" in w for w in report["warnings"]), report["warnings"])
        account_dir = self.target / "skills" / "alpha"
        self.assertEqual((account_dir / "SKILL.md").read_text(encoding="utf-8"), "v1")
        self.assertFalse((account_dir / "partial.txt").exists())
        self.assertEqual(self.manifest(), before)
        self.assertEqual([p.name for p in (self.target / "skills").iterdir()], ["alpha"])
        # Retry unpatched: swap succeeds and the tree is byte-identical to the source.
        report = self.run_sync()
        self.assertIn("skills/alpha", report["copied"])
        self.assertEqual(
            {p.relative_to(account_dir).as_posix(): p.read_bytes() for p in account_dir.rglob("*") if p.is_file()},
            {p.relative_to(self.alpha_src).as_posix(): p.read_bytes() for p in self.alpha_src.rglob("*") if p.is_file()},
        )
        entry = self.manifest()["items"]["skills/alpha"]
        self.assertEqual(entry["signature"], tree_signature(account_dir))
        self.assertEqual(entry["source_signature"], tree_signature(self.alpha_src))

    # CLI-14 (G1a): a partway *initial* copy leaves no destination tree and no
    # manifest entry, so the next sync copies instead of "account has its own copy".
    def test_failed_initial_copydir_copy_leaves_no_destination_and_retry_succeeds(self):
        def fail_partway(source, destination):
            Path(destination).mkdir(parents=True)
            (Path(destination) / "partial.txt").write_text("partial", encoding="utf-8")
            raise OSError("disk full")

        with patch.object(sync, "make_dir_link", side_effect=fail_partway):
            report = self.run_sync()
        self.assertTrue(any("could not sync skills/alpha" in w for w in report["warnings"]), report["warnings"])
        account_dir = self.target / "skills" / "alpha"
        self.assertFalse(account_dir.exists())
        self.assertNotIn("skills/alpha", self.manifest()["items"])
        self.assertEqual(list((self.target / "skills").iterdir()), [])  # staged tree cleaned up
        # Retry unpatched (still copy fallback): succeeds cleanly.
        def copy_fallback(source, destination):
            shutil.copytree(source, destination)
            return "copy"

        with patch.object(sync, "make_dir_link", side_effect=copy_fallback):
            report = self.run_sync()
        self.assertEqual(report["conflicts"], [])
        self.assertIn("skills/alpha", report["copied"])
        self.assertEqual((account_dir / "SKILL.md").read_text(encoding="utf-8"), "v1")
        self.assertEqual(self.manifest()["items"]["skills/alpha"]["kind"], "copydir")

    # CLI-14 (G1b): a crash after the staged swap but before the end-of-sync
    # manifest write must not strand the new tree against the old signature:
    # the manifest is saved right after the swap, so the next sync is clean.
    def test_crash_after_copydir_swap_before_end_save_keeps_new_signature(self):
        self.make_copydir()
        account_dir = self.target / "skills" / "alpha"
        (self.alpha_src / "SKILL.md").write_text("v2-new", encoding="utf-8")
        real_write_json = sync.write_json
        saves = []

        def crash_on_end_save(path, value):
            saves.append(path)
            if len(saves) > 1:  # the incremental save after the swap succeeds; the end-of-sync one "crashes"
                raise OSError("crash")
            return real_write_json(path, value)

        with patch.object(sync, "write_json", side_effect=crash_on_end_save):
            with self.assertRaises(OSError):
                self.run_sync()
        self.assertEqual((account_dir / "SKILL.md").read_text(encoding="utf-8"), "v2-new")
        entry = self.manifest()["items"]["skills/alpha"]
        self.assertEqual(entry["signature"], tree_signature(account_dir))
        self.assertEqual(entry["source_signature"], tree_signature(self.alpha_src))
        report = self.run_sync()  # clean: no permanent conflict, no re-copy
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(report["warnings"], [])
        self.assertNotIn("skills/alpha", report["copied"])

    # CLI-14 (G1 residual): a crash during the incremental save right after
    # the staged tree is renamed into place must not strand the new tree
    # against the old signature. The signature is computed on the staged
    # tree before the rename; the next sync adopts the placed tree because
    # it is identical to the source. KeyboardInterrupt stands in for a crash:
    # it is not caught as OSError, so no end-of-sync save rescues the manifest.
    def test_crash_at_save_after_copydir_swap_next_sync_adopts_placed_tree(self):
        self.make_copydir()
        account_dir = self.target / "skills" / "alpha"
        (self.alpha_src / "SKILL.md").write_text("v2-new", encoding="utf-8")
        real_write_json = sync.write_json
        saves = []

        def crash_first_save(path, value):
            saves.append(path)
            if len(saves) == 1:  # the incremental save after the swap: crash inside it
                raise KeyboardInterrupt("crash after rename, during save")
            return real_write_json(path, value)

        with patch.object(sync, "write_json", side_effect=crash_first_save):
            with self.assertRaises(KeyboardInterrupt):
                self.run_sync()
        self.assertEqual((account_dir / "SKILL.md").read_text(encoding="utf-8"), "v2-new")
        stranded = self.manifest()["items"]["skills/alpha"]
        self.assertNotEqual(stranded["signature"], tree_signature(account_dir))  # disk still holds v1
        report = self.run_sync()
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(report["warnings"], [])
        entry = self.manifest()["items"]["skills/alpha"]
        self.assertEqual(entry["signature"], tree_signature(account_dir))
        self.assertEqual(entry["source_signature"], tree_signature(self.alpha_src))
        self.assertEqual((account_dir / "SKILL.md").read_text(encoding="utf-8"), "v2-new")

    # CLI-14 (G1 residual, initial place): a crash during the save right
    # after the first staged copy is renamed into place leaves a tree with
    # no manifest entry. The next sync adopts it (identical to the source)
    # instead of reporting "account has its own copy" forever.
    def test_crash_at_save_after_initial_place_next_sync_adopts_placed_tree(self):
        def copy_fallback(source, destination):
            shutil.copytree(source, destination)
            return "copy"

        real_write_json = sync.write_json
        saves = []

        def crash_first_save(path, value):
            saves.append(path)
            if len(saves) == 1:
                raise KeyboardInterrupt("crash after rename, during save")
            return real_write_json(path, value)

        with patch.object(sync, "make_dir_link", side_effect=copy_fallback), \
                patch.object(sync, "write_json", side_effect=crash_first_save):
            with self.assertRaises(KeyboardInterrupt):
                self.run_sync()
        account_dir = self.target / "skills" / "alpha"
        self.assertEqual((account_dir / "SKILL.md").read_text(encoding="utf-8"), "v1")
        with patch.object(sync, "make_dir_link", side_effect=copy_fallback):
            report = self.run_sync()
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(report["warnings"], [])
        entry = self.manifest()["items"]["skills/alpha"]
        self.assertEqual(entry["kind"], "copydir")
        self.assertEqual(entry["signature"], tree_signature(account_dir))
        self.assertEqual(entry["source_signature"], tree_signature(self.alpha_src))

    def make_internal_dir_link(self):
        """A junction/symlink inside alpha_src pointing at alpha_src/shared, or skip."""
        shared = self.alpha_src / "shared"
        link = self.alpha_src / "linked"
        try:
            shared.mkdir(exist_ok=True)
            (shared / "data.txt").write_text("shared-content", encoding="utf-8")
            kind = make_dir_link(shared, link)
        except OSError as exc:
            self.skipTest(f"cannot create a directory link here: {exc}")
        if kind == "copy" or not is_link(link):
            self.skipTest("cannot create a directory link here")
        return link

    # Dereferenced signature: a copytree'd copy of a link-containing source
    # (links followed, contents copied) must hash exactly like the source
    # hashed with follow_links=True, and unlike the normal signature.
    # Tampering with the copy must break the equality (exact match only).
    def test_tree_signature_follow_links_matches_dereferenced_copy(self):
        self.make_internal_dir_link()
        (self.alpha_src / "real.txt").write_text("real", encoding="utf-8")
        try:
            import os
            os.symlink(self.alpha_src / "real.txt", self.alpha_src / "linked-file.txt")
        except OSError:
            pass  # the directory junction alone exercises the deref path
        destination = self.root / "deref-copy"
        shutil.copytree(self.alpha_src, destination)
        self.assertEqual(tree_signature(destination), tree_signature(self.alpha_src, follow_links=True))
        self.assertNotEqual(tree_signature(destination), tree_signature(self.alpha_src))
        (destination / "shared" / "data.txt").write_text("tampered", encoding="utf-8")
        self.assertNotEqual(tree_signature(destination), tree_signature(self.alpha_src, follow_links=True))

    # Adoption for link trees: placed copies are dereferenced (copytree
    # follows links) while the normal source signature hashes links as
    # L+target, so crash-at-save adoption must compare the destination
    # against the dereferenced source signature.
    def test_crash_at_save_with_linked_source_next_sync_adopts_placed_tree(self):
        self.make_internal_dir_link()
        self.make_copydir()
        account_dir = self.target / "skills" / "alpha"
        self.assertEqual((account_dir / "linked" / "data.txt").read_text(encoding="utf-8"), "shared-content")
        (self.alpha_src / "SKILL.md").write_text("v2-new", encoding="utf-8")
        real_write_json = sync.write_json
        saves = []

        def crash_first_save(path, value):
            saves.append(path)
            if len(saves) == 1:  # incremental save after the swap: crash inside it
                raise KeyboardInterrupt("crash after rename, during save")
            return real_write_json(path, value)

        with patch.object(sync, "write_json", side_effect=crash_first_save):
            with self.assertRaises(KeyboardInterrupt):
                self.run_sync()
        self.assertEqual((account_dir / "SKILL.md").read_text(encoding="utf-8"), "v2-new")
        stranded = self.manifest()["items"]["skills/alpha"]
        self.assertNotEqual(stranded["signature"], tree_signature(account_dir))  # disk still holds v1
        report = self.run_sync()
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(report["warnings"], [])
        entry = self.manifest()["items"]["skills/alpha"]
        self.assertEqual(entry["signature"], tree_signature(account_dir))
        self.assertEqual(entry["source_signature"], tree_signature(self.alpha_src))
        self.assertEqual((account_dir / "linked" / "data.txt").read_text(encoding="utf-8"), "shared-content")
        report = self.run_sync()  # stays clean: no refresh loop, no conflict
        self.assertEqual(report["conflicts"], [])
        self.assertNotIn("skills/alpha", report["copied"])

    # L2: stale staged/backup siblings from a dead refresh (or a failed backup
    # rmtree) are swept at the next refresh; non-matching siblings stay.
    def test_stale_staging_siblings_are_swept_on_next_refresh(self):
        self.make_copydir()
        skills = self.target / "skills"
        orphan = skills / ".alpha.deadbeefcafe.tmp"  # temp_sibling shape: .<name>.<12 hex>.tmp
        orphan.mkdir()
        (orphan / "junk.txt").write_text("junk", encoding="utf-8")
        keep_dir = skills / ".alpha.keep.tmp"
        keep_dir.mkdir()
        keep_file = skills / ".alpha.0123456789ab.tmp"  # our shape but a file: only dirs are swept
        keep_file.write_text("mine", encoding="utf-8")
        other = skills / "alpha-old"
        other.mkdir()
        (self.alpha_src / "SKILL.md").write_text("v2-new", encoding="utf-8")
        report = self.run_sync()
        self.assertIn("skills/alpha", report["copied"])
        self.assertFalse(orphan.exists())
        self.assertTrue(keep_dir.is_dir())
        self.assertEqual(keep_file.read_text(encoding="utf-8"), "mine")
        self.assertTrue(other.is_dir())

    # L5: a crash inside the incremental save after a copydir swap leaves the
    # superseded backup sibling behind (the save precedes the backup removal).
    # The next sync adopts the placed tree and returns early, so it must sweep
    # that orphan on the adoption path too; non-matching siblings stay.
    def test_crash_at_save_orphan_backup_is_swept_on_adoption(self):
        self.make_copydir()
        account_dir = self.target / "skills" / "alpha"
        (self.alpha_src / "SKILL.md").write_text("v2-new", encoding="utf-8")
        real_write_json = sync.write_json
        saves = []

        def crash_first_save(path, value):
            saves.append(path)
            if len(saves) == 1:  # incremental save after the swap: crash before backup removal
                raise KeyboardInterrupt("crash after rename, during save")
            return real_write_json(path, value)

        with patch.object(sync, "write_json", side_effect=crash_first_save):
            with self.assertRaises(KeyboardInterrupt):
                self.run_sync()
        self.assertEqual((account_dir / "SKILL.md").read_text(encoding="utf-8"), "v2-new")
        skills = self.target / "skills"
        orphans = [p for p in skills.iterdir() if p.name != "alpha"]
        self.assertEqual(len(orphans), 1, [p.name for p in skills.iterdir()])  # the backup tree
        orphan = orphans[0]
        self.assertRegex(orphan.name, r"^\.alpha\.[0-9a-f]{12}\.tmp$")
        keep = skills / ".alpha.keep.tmp"
        keep.mkdir()
        report = self.run_sync()  # adoption path: placed tree matches the source
        self.assertEqual(report["conflicts"], [])
        self.assertEqual(report["warnings"], [])
        self.assertFalse(orphan.exists())
        self.assertTrue(keep.is_dir())
        self.assertEqual(
            {p.name for p in skills.iterdir()}, {"alpha", ".alpha.keep.tmp"})


if __name__ == "__main__":
    unittest.main()
