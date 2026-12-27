"""Display filtering must leave the original worker event intact."""

import json
import subprocess
import sys
import time

from helpers import TempHome

from cli_subagents import jobs
from cli_subagents.fsutil import write_json
from cli_subagents.runtimes.base import JobSpec


class CommandSummaries(TempHome):
    def test_follow_peek_and_live_mask_command_arguments_before_clipping(self):
        marker = "sample-value-only"
        command = f"example --token {marker}"
        events = {
            "antigravity": {"event": "step_update", "step_update": {
                "step_index": 1, "step_type": "tool", "tool_name": "run_command",
                "tool_info": {"parameters": {"CommandLine": command}},
            }},
            "opencode": {"type": "tool_use", "part": {
                "tool": "bash", "state": {"status": "completed", "input": {"command": command}},
            }},
            "codex": {"type": "item.started", "item": {"type": "command_execution", "command": command}},
            "claude": {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": command}},
            ]}},
        }
        for runtime, event in events.items():
            job = jobs.new_job_id()
            folder = jobs.job_dir(job)
            folder.mkdir(parents=True)
            spec = JobSpec(job, runtime, "sample", str(self.project), access="read")
            write_json(folder / "spec.json", spec.to_dict())
            write_json(folder / "status.json", dict(job_id=job, runtime=runtime, state="done", outcome="success",
                                                    started_at=time.time() - 10, finished_at=time.time()))
            log = folder / "events.jsonl"
            log.write_text(json.dumps(event) + "\n", encoding="utf-8")
            for args in (["follow", job, "--max-wait", "0"], ["peek", job, "--json"],
                         ["peek", job, "--json", "--since", "0"]):
                with self.subTest(runtime=runtime, args=args):
                    output = subprocess.check_output([sys.executable, "-m", "cli_subagents", *args],
                                                     encoding="utf-8", timeout=30)
                    self.assertNotIn(marker, output)
                    self.assertIn("example", output)
                    self.assertEqual(json.loads(log.read_text(encoding="utf-8")), event)
