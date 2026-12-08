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


if __name__ == "__main__":
    unittest.main()
