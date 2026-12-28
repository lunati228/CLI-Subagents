"""Verify the workload selected by the command startup benchmark."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import bench_startup


class StartupWorkload(unittest.TestCase):
    def test_peek_uses_a_finished_job_even_when_ids_sort_backwards(self):
        src = str(Path(__file__).resolve().parents[1] / "src")
        with patch.object(sys, "path", [src, *sys.path]):
            from cli_subagents import jobs

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, USERPROFILE=tmp,
                                                               CLI_SUBAGENTS_HOME=tmp, CLAUDE_CONFIG_DIR=tmp,
                                                               CODEX_HOME=tmp, CLAUDE_CODE_SESSION_ID="caller"):
            ids = [f"20261227-120000-{n:06x}" for n in reversed(range(10))]
            with patch.object(jobs, "new_job_id", side_effect=ids):
                target = bench_startup.seed(Path(tmp), len(ids))
            self.assertEqual(jobs.read_status(target)["state"], "done")
            self.assertEqual(sum(jobs.read_status(job)["state"] == "running" for job in ids), 5)
            self.assertEqual(os.environ["CLAUDE_CODE_SESSION_ID"], "caller")
