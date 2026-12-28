"""CSA must not send local job context to Codex Cloud or replay a hosted job locally."""

from contextlib import redirect_stderr
import io
import json
import os
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import cli, jobs, tools
from cli_subagents.config import load_config
from cli_subagents.runtimes.codex import CodexRuntime


class LocalExecutionTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        with (self.home / "config.toml").open("a", encoding="utf-8") as file:
            file.write(f'\n[codex]\nprimary = {json.dumps(str(self.root / "codex"))}\ninclude_primary = true\n')

    def test_interactive_cloud_flags_stop_before_account_setup(self):
        for args in (["--cloud"], ["exec", "--cloud"], ["--env=synthetic"], ["resume", "--cloud", "id"]):
            with self.subTest(args=args), patch("cli_subagents.config.load_config") as config, redirect_stderr(io.StringIO()) as err:
                config.side_effect = ValueError("reached account setup")
                self.assertEqual(cli.main(["launch", "--runtime", "codex", "--", *args]), 2)
                self.assertIn("local", err.getvalue())
                config.assert_not_called()

    def test_local_task_describing_cloud_stays_local(self):
        request = dict(prompt="Explain --cloud", cwd=str(self.project), access="read", runtime="codex")
        job = tools.call("subagent_start", {**request, "execution": "local"})["job_id"]
        self.assertEqual(jobs.wait_for(job, 30)["outcome"], "success")
        self.assertNotIn("--cloud", self.records()[-1]["argv"])
        self.assertIn("Explain --cloud", self.records()[-1]["stdin"])

    def test_command_override_cannot_redirect_workers_or_reviewers(self):
        config = load_config().runtime("codex")
        original = json.loads(os.environ["CLI_SUBAGENTS_CODEX_COMMAND"])
        for flag in ("--cloud", "--cloud=true", "--env", "--env=synthetic", "--remote=ws://localhost:9000"):
            with self.subTest(flag=flag), patch.dict(os.environ, CLI_SUBAGENTS_CODEX_COMMAND=json.dumps(original + [flag])):
                with self.assertRaisesRegex(ValueError, "local"):
                    CodexRuntime().find_binary(config)
        with patch.dict(os.environ, CLI_SUBAGENTS_CODEX_COMMAND=json.dumps(original + ["--", "--cloud"])):
            with self.assertRaisesRegex(ValueError, "local"):
                CodexRuntime().find_binary(config)
        self.assertEqual(CodexRuntime().find_binary(config), original)

    def test_mcp_never_drops_an_execution_request(self):
        for action in ("start", "resume", "message"):
            for options in ({"execution": "cloud"}, {"execution": "auto"}, {"cloud_env": "synthetic"},
                            {"execution": "local", "cloud": True}, {"execution": None}):
                with self.subTest(action=action, options=options), self.assertRaisesRegex(tools.ToolError, "local"):
                    tools.call("subagent_" + action, dict(options, job_id="invalid", runtime="codex"))

    def test_hosted_record_never_restarts_locally(self):
        status = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project), start=False)
        job = status["job_id"]
        jobs.update_status(job, state="done", outcome="lost", session_id="remote", account="primary")
        path = jobs.job_dir(job) / "spec.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(jobs.read_spec(job).runtime, "codex")
        for options in ({"execution": "cloud"}, {"cloud_env": "synthetic"}):
            path.write_text(json.dumps({**original, **options}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "local"):
                jobs.read_spec(job)
            with self.assertRaisesRegex(ValueError, "local"):
                jobs.create_job(runtime="codex", prompt="again", cwd=str(self.project), resume_job=job, start=False)
        self.assertFalse(self.record.exists())
