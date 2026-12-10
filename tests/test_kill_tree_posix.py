"""POSIX kill_tree must reach descendants that escaped the root's process group."""

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cli_subagents import fsutil


class KillTreePosixMockedTests(unittest.TestCase):
    def test_posix_kill_tree_signals_each_descendant_with_term_then_kill(self):
        root, child, grandchild = 1000, 1001, 1002
        calls = []

        def fake_snapshot(target):
            calls.append(("snapshot", target))
            return [child, grandchild]

        def fake_kill(target, sig):
            calls.append(("kill", target, sig))

        def fake_killpg(target, sig):
            calls.append(("killpg", target, sig))

        with patch.object(fsutil, "_descendant_pids", side_effect=fake_snapshot) as enumerate_pids, \
                patch.object(fsutil.os, "kill", fake_kill), \
                patch.object(fsutil.os, "killpg", fake_killpg, create=True), \
                patch.object(fsutil.time, "sleep") as sleep:
            fsutil._kill_tree_posix(root)

        enumerate_pids.assert_called_once_with(root)
        # The descendant snapshot must precede the first signal: signalling the
        # root first reparents descendants and a later walk would miss them.
        snapshot_at = calls.index(("snapshot", root))
        first_signal_at = min(index for index, call in enumerate(calls) if call[0] in ("kill", "killpg"))
        self.assertEqual(snapshot_at < first_signal_at, True)
        self.assertEqual(calls[0], ("snapshot", root))
        # Windows' signal module has no SIGKILL; fsutil falls back to SIGTERM there.
        term, kill = signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)
        self.assertEqual(calls, [
            ("snapshot", root),
            ("kill", root, term), ("killpg", root, term),
            ("kill", child, term), ("killpg", child, term),
            ("kill", grandchild, term), ("killpg", grandchild, term),
            ("kill", root, kill), ("killpg", root, kill),
            ("kill", child, kill), ("killpg", child, kill),
            ("kill", grandchild, kill), ("killpg", grandchild, kill),
        ])
        sleep.assert_called_once_with(2)

    def test_no_grace_sleep_when_every_term_signal_fails(self):
        root, child = 1000, 1001
        attempts = []

        def failing(target, sig):
            attempts.append((target, sig))
            raise OSError("no such process")

        with patch.object(fsutil, "_descendant_pids", return_value=[child]), \
                patch.object(fsutil.os, "kill", failing), \
                patch.object(fsutil.os, "killpg", failing, create=True), \
                patch.object(fsutil.time, "sleep") as sleep:
            fsutil._kill_tree_posix(root)

        # No TERM landed, so no grace to wait out; the KILL wave still runs:
        # 2 pids x 2 call forms x 2 phases.
        self.assertEqual(sleep.call_count, 0)
        self.assertEqual(len(attempts), 8)

    def test_descendant_pids_walks_the_parent_chain(self):
        with tempfile.TemporaryDirectory() as folder:
            proc = Path(folder)
            entries = {
                1000: (1, "root"),
                1001: (1000, "child"),
                1002: (1001, "setsid grandchild (weird) name"),
                1003: (1, "unrelated"),
                1004: (1002, "great-grandchild"),
            }
            for pid, (ppid, comm) in entries.items():
                entry = proc / str(pid)
                entry.mkdir()
                (entry / "stat").write_text(f"{pid} ({comm}) S {ppid} 1000 1000\n", encoding="utf-8")
            (proc / "cpuinfo").write_text("not a process\n", encoding="utf-8")
            self.assertEqual(fsutil._descendant_pids(1000, proc=str(proc)), [1001, 1002, 1004])
            self.assertEqual(fsutil._descendant_pids(1003, proc=str(proc)), [])
            self.assertEqual(fsutil._descendant_pids(1000, proc=str(proc / "missing")), [])


_ROOT_CODE = """
import subprocess
import sys
import time

grandchild_code = (
    "import os, sys, time\\n"
    "os.setsid()\\n"
    "open(sys.argv[1], 'w').write(str(os.getpid()))\\n"
    "time.sleep(60)\\n"
)
subprocess.Popen([sys.executable, '-c', grandchild_code, sys.argv[1]])
time.sleep(60)
"""


@unittest.skipUnless(os.name != "nt", "POSIX only")
@unittest.skipUnless(Path("/proc").is_dir(), "descendant discovery needs /proc (Linux); elsewhere kill_tree falls back to killpg")
class KillTreePosixIntegrationTests(unittest.TestCase):
    def test_kill_tree_kills_a_grandchild_that_called_setsid(self):
        with tempfile.TemporaryDirectory() as folder:
            pid_file = Path(folder) / "grandchild.pid"
            root = subprocess.Popen(
                [sys.executable, "-c", _ROOT_CODE, str(pid_file)],
                start_new_session=True,
            )
            grandchild_pid = None
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and not pid_file.exists():
                    time.sleep(0.05)
                self.assertEqual(pid_file.exists(), True)
                grandchild_pid = int(pid_file.read_text(encoding="utf-8"))
                self.assertEqual(grandchild_pid > 1, True)
                os.kill(grandchild_pid, 0)

                fsutil.kill_tree(root.pid)

                self.assertEqual(root.wait(timeout=10), -signal.SIGTERM)
                deadline = time.monotonic() + 5
                dead = False
                while time.monotonic() < deadline:
                    try:
                        os.kill(grandchild_pid, 0)
                    except OSError:
                        dead = True
                        break
                    time.sleep(0.05)
                self.assertEqual(dead, True)
            finally:
                for pid in (grandchild_pid, root.pid):
                    if pid:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except OSError:
                            pass
                if root.poll() is None:
                    root.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
