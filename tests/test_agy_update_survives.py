"""agy's self-update can no longer leave the PC without agy.exe.

agy updates itself by renaming agy.exe to agy.EXE.<unix ns>.old and having a
background copy of itself (`--bg-updater`) write the new binary. csa runs each
worker in a Windows job object that kills the whole tree when the job ends, so a
short agy job cut the updater off between the rename and the write, and every
later agy job failed with agy.exe missing (2026-12-12). Now a finished worker's
job waits for `--bg-updater` processes before closing, and csa restores agy.exe
from the newest .old copy when an update was cut off anyway.
"""

import os
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cli_subagents import fsutil
from cli_subagents.config import RuntimeConfig
from cli_subagents.runtimes import antigravity
from cli_subagents.runtimes.antigravity import AntigravityRuntime, restore_interrupted_update


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = 1797085105.887 + 3600

    def old(self, renamed_at, content=b"agy-binary"):
        path = self.folder / f"agy.EXE.{int(renamed_at * 1e9)}.old"
        path.write_bytes(content)
        return path

    def test_restores_the_newest_old_copy_and_keeps_it(self):
        self.old(self.now - 7200, b"older")
        newest = self.old(self.now - 3600, b"newest")
        restored = restore_interrupted_update(self.folder, now=self.now)
        self.assertEqual(restored, self.folder / "agy.exe")
        self.assertEqual(restored.read_bytes(), b"newest")
        self.assertTrue(newest.exists())
        self.assertEqual(sorted(path.name for path in self.folder.iterdir() if path.suffix == ".tmp"), [])

    def test_leaves_a_recent_rename_alone_while_the_update_may_still_run(self):
        self.old(self.now - 60)
        self.assertIsNone(restore_interrupted_update(self.folder, now=self.now))
        self.assertFalse((self.folder / "agy.exe").exists())

    def test_does_nothing_when_agy_exists_or_there_is_no_old_copy(self):
        self.assertIsNone(restore_interrupted_update(self.folder, now=self.now))
        self.old(self.now - 3600)
        (self.folder / "agy.exe").write_bytes(b"current")
        self.assertIsNone(restore_interrupted_update(self.folder, now=self.now))
        self.assertEqual((self.folder / "agy.exe").read_bytes(), b"current")

    def test_find_binary_restores_agy_when_only_the_old_copy_is_left(self):
        local = self.folder / "Local"
        bin_folder = local / "agy" / "bin"
        bin_folder.mkdir(parents=True)
        (bin_folder / "agy.EXE.1797085105887234400.old").write_bytes(b"agy")
        env = {"LOCALAPPDATA": str(local), "PATH": str(self.folder / "empty")}
        with patch.dict(os.environ, env), patch.object(antigravity, "locate_program", return_value=None):
            os.environ.pop("CLI_SUBAGENTS_AGY_COMMAND", None)
            os.environ.pop("AGY_CMD", None)
            found = AntigravityRuntime().find_binary(RuntimeConfig(runtime="antigravity", primary=self.folder))
        self.assertEqual(found, [str(bin_folder / "agy.exe")])
        self.assertEqual((bin_folder / "agy.exe").read_bytes(), b"agy")

    def test_the_runtime_spares_its_updater(self):
        self.assertIn("--bg-updater", AntigravityRuntime.spare_on_exit)
        self.assertGreaterEqual(AntigravityRuntime.spare_seconds, 60)


@unittest.skipUnless(os.name == "nt", "job objects are Windows-only")
class JobObjectSpareTests(unittest.TestCase):
    """A worker that starts a background child and exits at once, like a short agy job."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_worker(self, **spare):
        updater_done = self.folder / "updater-done"
        other_done = self.folder / "other-done"
        child = textwrap.dedent("""
            import sys, time
            time.sleep(float(sys.argv[2]))
            open(sys.argv[1], "w").close()
        """)
        script = self.folder / "child.py"
        script.write_text(child, encoding="utf-8")
        worker = textwrap.dedent(f"""
            import subprocess, sys
            flags = subprocess.CREATE_NO_WINDOW
            subprocess.Popen([sys.executable, {str(script)!r}, {str(updater_done)!r}, "1.5", "--bg-updater"],
                             creationflags=flags)
            subprocess.Popen([sys.executable, {str(script)!r}, {str(other_done)!r}, "6"], creationflags=flags)
        """)
        began = time.monotonic()
        with fsutil.worker_process([sys.executable, "-c", worker], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, **spare) as process:
            process.wait(timeout=30)
        return updater_done.exists(), other_done.exists(), time.monotonic() - began

    def test_the_updater_finishes_before_the_tree_goes(self):
        updater, other, seconds = self.run_worker(spare=("--bg-updater",), spare_seconds=30)
        self.assertTrue(updater, "the --bg-updater child was cut off")
        self.assertFalse(other, "a child without the marker outlived the job")
        self.assertLess(seconds, 5.5)

    def test_without_spare_the_tree_goes_at_once(self):
        updater, other, seconds = self.run_worker()
        time.sleep(2)
        self.assertFalse(updater or other)
        self.assertLess(seconds, 1.5)

    def test_the_wait_is_capped(self):
        updater, _other, seconds = self.run_worker(spare=("--bg-updater",), spare_seconds=0.5)
        self.assertFalse(updater)
        self.assertLess(seconds, 1.4)


if __name__ == "__main__":
    unittest.main()
