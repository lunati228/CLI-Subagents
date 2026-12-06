import contextlib
import io
import json
import os
import time
from unittest.mock import patch

from helpers import TempHome
from test_watch_peek import JobFiles, claude_tool, folder_state

from cli_subagents import accounts, cli, jobs, messages, openrouter, peek, spend
from cli_subagents.config import state_dir
from cli_subagents.fsutil import file_lock, write_json


def json_command(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main([*args, "--json"]) == 0
    return json.loads(out.getvalue())


class UsageFeedTests(TempHome):
    def test_usage_feed_reads_spend_while_a_writer_holds_the_ledger(self):
        self.write_config(accounts=("api-key",))
        with (self.home / "config.toml").open("a", encoding="utf-8") as config:
            config.write('spend_cap_usd = 20\nspend_period = "week"\n')
        with file_lock(spend._path("claude").with_suffix(".lock")):
            data = json_command("usage")
        self.assertEqual(data["spend"], [{"account": "api-key", "period": "week", "used_usd": 0.0, "cap_usd": 20.0}])

    def test_usage_feed_shape_and_cached_spend(self):
        self.write_config(accounts=("deepseek",))
        with (self.home / "config.toml").open("a", encoding="utf-8") as config:
            config.write('openrouter_weekly_cap_usd = 20\n[opencode]\nenabled = false\n')
        accounts.record_rate_limit_event("claude", "deepseek", {
            "rateLimitType": "five_hour", "utilization": 0.9,
        })
        observed = int(time.time()) - 10
        accounts.update_usage("antigravity", "primary", checked_at=time.time(), observed_at=observed, groups={
            "Gemini Models": {"seven_day": {"utilization": 0.998, "resets_at": observed + 86400}},
            "Claude and GPT models": {"five_hour": {"utilization": 0, "resets_at": None}},
        })
        accounts.set_cooldown("antigravity", "primary", observed + 86400, "quota")
        write_json(state_dir() / "openrouter-usage.json", {"deepseek": {"at": time.time(), "usage_weekly": 3.2}})
        with patch.object(openrouter, "_fetch", side_effect=AssertionError("network call")):
            data = json_command("usage")
        self.assertEqual(set(data), {"generated_at", "accounts", "spend"})
        rows = {(row["runtime"], row["account"]): row for row in data["accounts"]}
        claude = rows["claude", "deepseek"]
        self.assertEqual(set(claude), {"runtime", "account", "plan", "state", "cooldown_until",
                                      "running_jobs", "max_jobs", "source", "updated_at", "windows"})
        self.assertEqual(claude["windows"], [{"name": "5h", "group": None, "left_percent": 10.0, "resets_at": None}])
        self.assertEqual(claude["state"], "ok")
        self.assertIsNotNone(claude["updated_at"])
        agy = rows["antigravity", "primary"]
        self.assertEqual(agy["windows"], [
            {"name": "week", "group": "Gemini Models", "left_percent": 0.2, "resets_at": observed + 86400},
            {"name": "5h", "group": "Claude and GPT models", "left_percent": 100.0, "resets_at": None},
        ])
        self.assertEqual(agy["updated_at"], observed)
        self.assertEqual(agy["source"], "agy usage")
        self.assertEqual(agy["state"], "cooldown")
        self.assertEqual(rows["opencode", "primary"]["state"], "disabled")
        self.assertEqual(rows["opencode", "primary"]["windows"], [])
        self.assertEqual(data["spend"], [{"account": "deepseek", "period": "week", "used_usd": 3.2, "cap_usd": 20.0}])


class JobsFeedTests(JobFiles):
    def test_jobs_feed_shows_waiting_neutral_progress_without_writing(self):
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-session"}):
            active = self.make_job(events=[claude_tool("t1", "Bash", {"command": "python -m pytest -q"})],
                                   session_id="worker-session")
        question = messages.post_from_worker(active, "Please specify the target.", kind="question")
        cancelled, failed, done = (self.make_job() for _ in range(3))
        self.finish(cancelled, outcome="cancelled")
        self.finish(failed, outcome="error")
        self.finish(done)
        before = folder_state(jobs.job_dir(active))
        data = json_command("jobs")
        self.assertEqual(set(data), {"generated_at", "jobs"})
        self.assertEqual(len(data["jobs"]), 1)
        row = data["jobs"][0]
        self.assertEqual(set(row), {"job_id", "runtime", "account", "model", "effort", "access", "state", "title",
                                   "cwd", "parent_job", "session_id", "started_at", "updated_at", "heartbeat",
                                   "heartbeat_at"})
        self.assertEqual(row["job_id"], active)
        self.assertEqual(row["title"], "task")
        self.assertEqual(row["state"], "waiting")
        self.assertEqual(row["session_id"], "host-session")
        self.assertIsNone(row["parent_job"])
        self.assertEqual(row["heartbeat"], peek.snapshot(active)["now"])
        self.assertIsInstance(row["heartbeat_at"], (int, float))
        self.assertEqual(folder_state(jobs.job_dir(active)), before)
        self.assertEqual({row["state"] for row in json_command("jobs", "--all")["jobs"]},
                         {"waiting", "cancelled", "done", "failed"})
        self.assertEqual(len(json_command("jobs", "--all", "--limit", "2")["jobs"]), 2)
        messages.post_to_worker(active, "Use the default.", reply_to=question["id"])
        self.assertEqual(json_command("jobs")["jobs"][0]["state"], "running")

    def test_nested_job_identifies_its_parent(self):
        config = self.home / "config.toml"
        config.write_text("max_depth = 2\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
        parent = self.make_job()
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent}):
            child = jobs.create_job(runtime="claude", prompt="  child task\nmore details",
                                    cwd=str(self.project), start=False)
        rows = {row["job_id"]: row for row in json_command("jobs")["jobs"]}
        self.assertEqual(rows[child["job_id"]]["parent_job"], parent)
        self.assertEqual(rows[child["job_id"]]["title"], "child task")
        self.assertEqual(rows[child["job_id"]]["state"], "queued")
        self.assertIsNone(rows[child["job_id"]]["session_id"])
