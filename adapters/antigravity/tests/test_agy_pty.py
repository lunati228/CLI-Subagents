import contextlib
import io
import os
import subprocess
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

import agy_pty
from agy_pty import clean_terminal_output, run_conpty, run_pty, run_subprocess


class _FakeProcess:
    exitstatus = 0

    def __init__(self):
        self._read = False
        self.wait_timeouts = []

    def read(self, _size):
        if self._read:
            raise EOFError
        self._read = True
        return "PTY_OK"

    def isalive(self):
        return not self._read

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        return self.exitstatus


class _FakePtyProcess:
    @staticmethod
    def spawn(_argv, cwd, dimensions):
        if not cwd or not dimensions:
            raise AssertionError("spawn arguments were not supplied")
        return _FakeProcess()


class AgyPtyTests(unittest.TestCase):
    def test_clean_terminal_output_removes_osc_window_title(self):
        raw = "\x1b[1t\x1b]0;C:\\path\\agy.exe\x1b\\RESULT\r\n"
        self.assertEqual(clean_terminal_output(raw), "RESULT")

    def test_conpty_reader_path(self):
        fake_winpty = types.SimpleNamespace(PtyProcess=_FakePtyProcess)
        with patch.dict("sys.modules", {"winpty": fake_winpty}):
            status, output = run_conpty(["agy", "--version"], ".", 2)
        self.assertEqual(status, 0)
        self.assertEqual(output, "PTY_OK")


    def test_clean_terminal_output_two_osc_st_around_result(self):
        # AGY-22: greedy OSC match must not eat across the first ST terminator.
        raw = "\x1b]0;first title\x1b\\RESULT\x1b]0;second title\x07\r\n"
        self.assertEqual(clean_terminal_output(raw), "RESULT")
        raw_bel_first = "\x1b]0;first\x07RESULT\x1b]0;second\x1b\\\r\n"
        self.assertEqual(clean_terminal_output(raw_bel_first), "RESULT")

    @unittest.skipUnless(os.name == "nt", "PTY fallback only applies on Windows")
    def test_run_pty_does_not_rerun_after_post_launch_error(self):
        # AGY-19: a post-launch capture/status failure must not re-run via pipes.
        pipe = Mock(return_value=(0, "second run"))
        with (
            patch("agy_pty.run_conpty", side_effect=RuntimeError("status exploded")),
            patch("agy_pty.run_subprocess", pipe),
        ):
            with self.assertRaises(RuntimeError):
                run_pty(["agy", "-p", "hi"], ".", 5)
        pipe.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "PTY fallback only applies on Windows")
    def test_run_pty_falls_back_when_spawn_definitely_fails(self):
        # AGY-19: fallback is allowed only when process creation failed.
        from agy_pty import PtyLaunchError

        class BadSpawn:
            @staticmethod
            def spawn(_argv, cwd, dimensions):
                raise OSError("cannot create process")

        fake_winpty = types.SimpleNamespace(PtyProcess=BadSpawn)
        pipe = Mock(return_value=(0, "PIPE_OK"))
        with (
            patch.dict("sys.modules", {"winpty": fake_winpty}),
            patch("agy_pty.run_subprocess", pipe),
        ):
            status, output = run_pty(["agy", "--version"], ".", 5)
        self.assertEqual(status, 0)
        self.assertIn("PIPE_OK", output)
        self.assertIn("[pty unavailable:", output)
        pipe.assert_called_once()
        with patch.dict("sys.modules", {"winpty": fake_winpty}):
            with self.assertRaises(PtyLaunchError):
                run_conpty(["agy", "--version"], ".", 5)
        with patch.dict("sys.modules", {"winpty": types.SimpleNamespace()}):
            with self.assertRaises(PtyLaunchError):
                run_conpty(["agy", "--version"], ".", 5)

    def test_conpty_reap_wait_is_bounded_by_deadline(self):
        # AGY-20: reader finished but process still alive; wait must be bounded.
        class HungProcess:
            exitstatus = 0

            def __init__(self):
                self._reads = 0
                self.wait_timeouts = []

            def read(self, _size):
                self._reads += 1
                if self._reads == 1:
                    return "CHUNK"
                raise EOFError

            def isalive(self):
                return True

            def wait(self, timeout=None):
                self.wait_timeouts.append(timeout)
                if timeout is None:
                    raise AssertionError("unbounded wait")
                return None

        proc = HungProcess()

        class FakePty:
            @staticmethod
            def spawn(_argv, cwd, dimensions):
                return proc

        fake_winpty = types.SimpleNamespace(PtyProcess=FakePty)
        started = time.monotonic()
        with patch.dict("sys.modules", {"winpty": fake_winpty}):
            status, output = run_conpty(["agy", "--version"], ".", 0.5)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(status, 124)
        self.assertIn("[pty timeout", output)
        self.assertTrue(proc.wait_timeouts)
        for timeout in proc.wait_timeouts:
            self.assertIsNotNone(timeout)
            self.assertGreaterEqual(timeout, 0)
            self.assertLessEqual(timeout, 0.5 + 1e-6)  # the difference of two clock readings is rounded

    def test_conpty_timeout_terminates_and_reaps_within_deadline(self):
        # AGY-20: one deadline covers read, terminate and reap.
        never = threading.Event()

        class BlockingProcess:
            exitstatus = None

            def __init__(self):
                self.terminated = False
                self.killed = False
                self.wait_timeouts = []

            def read(self, _size):
                never.wait()
                return ""

            def isalive(self):
                return True

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.killed = True

            def wait(self, timeout=None):
                self.wait_timeouts.append(timeout)
                if timeout is None:
                    raise AssertionError("unbounded wait")
                return None

        proc = BlockingProcess()

        class FakePty:
            @staticmethod
            def spawn(_argv, cwd, dimensions):
                return proc

        fake_winpty = types.SimpleNamespace(PtyProcess=FakePty)
        started = time.monotonic()
        with patch.dict("sys.modules", {"winpty": fake_winpty}):
            status, output = run_conpty(["agy", "--version"], ".", 0.3)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(status, 124)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)
        self.assertTrue(proc.wait_timeouts)
        for timeout in proc.wait_timeouts:
            self.assertIsNotNone(timeout)
            self.assertGreaterEqual(timeout, 0)
            self.assertLessEqual(timeout, 0.3 + 1e-6)  # the difference of two clock readings is rounded

    def test_subprocess_timeout_decodes_streams_independently(self):
        # AGY-21: timeout streams may be bytes/str/None independently.
        exc = subprocess.TimeoutExpired(cmd=["agy"], timeout=1, output=b"OUT", stderr="ERR")
        completed = Mock(side_effect=exc)
        with patch.object(agy_pty.subprocess, "run", completed):
            status, output = run_subprocess(["agy"], ".", 1)
        self.assertEqual(status, 124)
        self.assertIn("OUT", output)
        self.assertIn("ERR", output)
        exc2 = subprocess.TimeoutExpired(cmd=["agy"], timeout=1, output=None, stderr=b"ONLYERR")
        with patch.object(agy_pty.subprocess, "run", Mock(side_effect=exc2)):
            status2, output2 = run_subprocess(["agy"], ".", 1)
        self.assertEqual(status2, 124)
        self.assertIn("ONLYERR", output2)

    def test_subprocess_launch_oserror_is_explicit_failure_not_answer_text(self):
        # AGY-21: OSError must not become (None, error-text) callers can parse as output.
        with patch.object(agy_pty.subprocess, "run", Mock(side_effect=FileNotFoundError("agy missing"))):
            status, output = run_subprocess(["agy-missing-name"], ".", 1)
        self.assertEqual(status, 127)
        self.assertEqual(output, "")

    def test_main_none_exitstatus_is_failure(self):
        # AGY-21: exitstatus None is never success.
        with (
            patch.object(agy_pty, "run_pty", return_value=(None, "ANSWER")),
            patch.object(agy_pty.sys, "argv", ["agy_pty.py", "hello"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(agy_pty.main(), 1)


if __name__ == "__main__":
    unittest.main()
