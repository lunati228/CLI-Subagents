"""Display filtering must leave the original worker event intact."""

import json
import subprocess
import sys
import time

from helpers import TempHome

from cli_subagents import jobs
from cli_subagents.agy_review import rules
from cli_subagents.agy_review.rules import summarize
from cli_subagents.fsutil import write_json
from cli_subagents.runtimes.base import JobSpec


class CommandSummaries(TempHome):
    def test_display_shortcut_agrees_with_full_filter(self):
        for text in ("https://u:fixture@host", "host/?apiKey=fixture", "KEY=fixture", "BEARER fixture",
                     "Basic fixture", "authorization: token fixture", "curl -u me:fixture", "mysql -pfixture",
                     "sshpass -p fixture ssh host", "docker login -P fixture", "setx KEY fixture",
                     "setx /P fixture KEY value", "example --token fixture", "git diff --stat"):
            with self.subTest(text=text):
                self.assertEqual(rules._redact(text), rules._redact_values(text))

    def test_compact_sensitive_flag_names_with_equals(self):
        for name in ("password", "passwd", "pwd", "secret", "token", "apikey", "accesstoken", "refreshtoken",
                     "auth", "credential", "clientsecret", "privatekey", "accessToken", "PRIVATE_KEY"):
            with self.subTest(name=name):
                command = f"show --{name}=prefix,fixture --format short"
                shown = summarize({"name": "run_command", "args": {"CommandLine": command}})
                self.assertEqual(shown, f"show --{name}=*** --format short")

    def test_keep_non_sensitive_options_and_shell_boundaries(self):
        for command in ("git log --author=Alice", "show --max-tokens=200"):
            with self.subTest(command=command):
                self.assertEqual(summarize({"name": "run_command", "args": {"CommandLine": command}}), command)
        for sep in (";", "&&"):
            with self.subTest(separator=sep):
                command = f"show --token=a{sep}echo public"
                shown = summarize({"name": "run_command", "args": {"CommandLine": command}})
                self.assertEqual(shown, f"show --token=***{sep}echo public")

    def test_sensitive_flags_mask_one_whole_argument(self):
        for value in ('"a;fixture"', '"a&fixture"', "a,fixture", "a]fixture", r'"a\"fixture"', '"a`"fixture"', r'a\ fixture',
                      '"a, fixture"', "'a b'fixture", "a=fixture"):
            for separator in (" ", "="):
                with self.subTest(value=value, separator=separator):
                    command = f"show --token{separator}{value} --format short"
                    shown = summarize({"name": "run_command", "args": {"CommandLine": command}})
                    self.assertEqual(shown, f"show --token{separator}*** --format short")

    def test_follow_peek_and_live_mask_command_arguments_before_clipping(self):
        marker = "sample-value-only"
        command = f'example --token {marker} --token x,{marker} --api-key="a\\"{marker}"'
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
