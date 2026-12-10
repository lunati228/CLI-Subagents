"""Regression tests for sync manifest damage (CLI-41), failed-removal retention
(CLI-16) and in-place copydir refresh (CLI-14)."""

import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import sync
from cli_subagents.fsutil import tree_signature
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


if __name__ == "__main__":
    unittest.main()
