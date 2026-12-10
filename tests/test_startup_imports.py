"""The read commands the desktop panes run every few seconds must not import the heavy modules.

Every `csa` call starts a new Python process, so each module imported at startup is paid on each call
(2026-12-08: setup, openrouter and the runtime adapters were ~400 ms of a ~650 ms `csa jobs --json`).
"""

import json
import os
import subprocess
import sys
import time
import unittest

from helpers import TempHome

from cli_subagents import jobs
from cli_subagents.fsutil import process_start_time

HEAVY = (
    "cli_subagents.setup", "cli_subagents.openrouter", "cli_subagents.sync", "cli_subagents.mcp_translate",
    "cli_subagents.agy_review", "cli_subagents.runtimes.antigravity", "cli_subagents.runtimes.claude",
    "cli_subagents.runtimes.codex", "cli_subagents.runtimes.opencode", "urllib.request", "http.client",
)
PROBE = """
import json, sys
from cli_subagents import cli
try:
    cli.main(sys.argv[1:])
except SystemExit:
    pass
sys.stdout.flush()
sys.stderr.write("LOADED " + json.dumps([m for m in sys.modules if m in %r or m.startswith("cli_subagents.agy_review")]))
""" % (HEAVY,)


class StartupImportTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        self.job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), start=False)["job_id"]
        jobs.update_status(self.job, state="done", outcome="success", finished_at=time.time())
        self.active = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), start=False)["job_id"]
        jobs.update_status(self.active, state="running", runner_pid=os.getpid(),
                           runner_started=process_start_time(os.getpid()))
        (jobs.job_dir(self.job) / "result.md").write_text("done\n", encoding="utf-8")

    def loaded(self, *argv):
        done = subprocess.run([sys.executable, "-c", PROBE, *argv], capture_output=True, text=True, env=os.environ.copy())
        self.assertIn("LOADED", done.stderr, done.stderr)
        return json.loads(done.stderr.rsplit("LOADED", 1)[1])

    def test_read_commands_skip_the_heavy_modules(self):
        self.loaded("usage", "--json")  # leaves the shared snapshot that --cached reads
        for argv in (("--version",), ("jobs", "--json"), ("jobs", "--json", "--all"),
                     ("jobs", "--json", "--all", "--session", "s1"), ("peek", self.job, "--json"),
                     ("peek", self.active, "--json"), ("peek", self.active, "--json", "--since", "0"), ("usage", "--json", "--cached"), ("status", self.job),
                     ("result", self.job)):
            with self.subTest(argv=argv):
                self.assertEqual(self.loaded(*argv), [])

    def test_the_probe_sees_a_heavy_import(self):
        # Guards the guard: a command that needs the heavy modules must show them.
        self.assertIn("cli_subagents.openrouter", self.loaded("usage", "--json"))


class VersionImportTests(unittest.TestCase):
    def test_version_prints_version_without_importing_context(self):
        # `csa --version` is an argparse action that spawns nothing, so it must not pay for the
        # heavy module chain (context pulls in config and fsutil) just to print the version.
        from pathlib import Path

        from cli_subagents import __version__

        src = str(Path(__file__).resolve().parents[1] / "src")
        probe = (
            "import sys\n"
            "from cli_subagents import cli\n"
            "try:\n"
            "    cli.main(['--version'])\n"
            "except SystemExit:\n"
            "    pass\n"
            "sys.stdout.flush()\n"
            "print('CONTEXT_LOADED' if 'cli_subagents.context' in sys.modules else 'CONTEXT_ABSENT')\n"
        )
        env = {**os.environ, "PYTHONPATH": src}
        done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.strip().splitlines()
        self.assertEqual(lines[0], f"cli-subagents {__version__}")
        self.assertEqual(lines[1], "CONTEXT_ABSENT")

    def _run_csa(self, *argv):
        from pathlib import Path

        src = str(Path(__file__).resolve().parents[1] / "src")
        env = {**os.environ, "PYTHONPATH": src}
        return subprocess.run([sys.executable, "-m", "cli_subagents", *argv],
                              capture_output=True, text=True, env=env)

    def test_abbreviated_global_options_match_argparse(self):
        # argparse allows unique-prefix abbreviations of long options and acts on them in
        # order: --hom consumes the next token as --home's value, --h is ambiguous (error),
        # --he is --help, --ver is --version. The --version fast path must reproduce the
        # old parser's outcome for every one of these, not just the exact spellings.
        from cli_subagents import __version__

        version_out = f"cli-subagents {__version__}\n"
        cases = [
            # (argv, exit code, stdout kind: "version" | "help" | "empty")
            (("--hom", "--version"), 2, "empty"),
            (("--ho", "--version"), 2, "empty"),
            (("--h", "--version"), 2, "empty"),
            (("--he", "--version"), 0, "help"),
            (("--hel", "--version"), 0, "help"),
            (("--ver",), 0, "version"),
            (("--v", "--version"), 0, "version"),
            (("--version",), 0, "version"),
            (("--home", "--version"), 2, "empty"),
            (("--home", "--", "--version"), 2, "empty"),
            (("--hom", "--", "--ver"), 2, "empty"),
            (("--hom=x", "--version"), 0, "version"),
            (("--bogus", "--version"), 0, "version"),
            (("--ver=x", "--version"), 2, "empty"),
            (("--he",), 0, "help"),
            (("--h",), 2, "empty"),
        ]
        for argv, code, kind in cases:
            with self.subTest(argv=argv):
                done = self._run_csa(*argv)
                self.assertEqual(done.returncode, code, f"stdout={done.stdout!r} stderr={done.stderr!r}")
                if kind == "version":
                    self.assertEqual(done.stdout, version_out)
                elif kind == "help":
                    self.assertTrue(done.stdout.startswith("usage: csa"), done.stdout[:80])
                    self.assertNotIn("cli-subagents", done.stdout.splitlines()[0])
                else:
                    self.assertEqual(done.stdout, "")


if __name__ == "__main__":
    unittest.main()
