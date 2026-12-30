import contextlib
import io
import json
import os
import time
from unittest.mock import patch

from helpers import TempHome
from test_watch_peek import JobFiles, claude_result, claude_tool, folder_state

from cli_subagents import accounts, cli, jobs, messages, openrouter, peek, spend, tools
from cli_subagents.config import state_dir
from cli_subagents.fsutil import file_lock, write_json


def json_command(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main([*args, "--json"]) == 0
    return json.loads(out.getvalue())


class UsageFeedTests(TempHome):
    def test_usage_cached_reuses_shared_snapshot_without_refresh_or_config(self):
        data = json_command("usage")
        path = state_dir() / "usage-snapshot.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), data)
        stamp = path.stat().st_mtime_ns
        with (file_lock(path.with_suffix(".lock")),
              patch("cli_subagents.config.load_config", side_effect=AssertionError("config read"))):
            cached = json_command("usage", "--cached")
        self.assertEqual(cached, data)
        self.assertEqual(path.stat().st_mtime_ns, stamp)

    def test_usage_cached_builds_missing_or_damaged_snapshot_then_plain_replaces_it(self):
        first = json_command("usage", "--cached")
        self.assertTrue(first["refresh_pending"])
        path = state_dir() / "usage-snapshot.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), first)
        path.write_text("{", encoding="utf-8")
        rebuilt = json_command("usage", "--cached")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), rebuilt)
        write_json(path, {**rebuilt, "generated_at": 1})
        refreshed = json_command("usage")
        self.assertNotIn("refresh_pending", refreshed)
        self.assertGreater(refreshed["generated_at"], 1)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), refreshed)

    def test_usage_cached_hides_legacy_primary_job_figures(self):
        write_json(state_dir() / "usage-snapshot.json", {
            "generated_at": 123, "spend": [], "accounts": [
                {"runtime": "claude", "account": "primary", "source": "claude rate-limit event",
                 "updated_at": 100, "windows": [{"name": "week", "left_percent": 10}]},
            ],
        })
        data = json_command("usage", "--cached")
        self.assertTrue(data["refresh_pending"])
        self.assertEqual(data["accounts"][0]["windows"], [])
        self.assertIsNone(data["accounts"][0]["checked_at"])

    def test_usage_feed_reads_spend_while_a_writer_holds_the_ledger(self):
        self.write_config(accounts=("api-key",))
        with (self.home / "config.toml").open("a", encoding="utf-8") as config:
            config.write('spend_cap_usd = 20\nspend_period = "week"\n')
        with file_lock(spend._path("claude").with_suffix(".lock")):
            data = json_command("usage")
        self.assertEqual(data["spend"], [{"account": "api-key", "period": "week", "used_usd": 0.0,
                                          "cap_usd": 20.0, "label": "api-key · this week", "over_cap": False}])

    def test_a_disabled_account_reports_no_spend(self):
        self.write_config(accounts=("off", "on"))
        path = self.home / "config.toml"
        text = path.read_text(encoding="utf-8")
        for name, extra in (("off", "\nenabled = false"), ("on", "")):
            home = f'home = {json.dumps(str(self.root / "homes" / name))}'
            text = text.replace(home, f'{home}\nopenrouter_weekly_cap_usd = 20\nspend_cap_usd = 20{extra}')
        path.write_text(text, encoding="utf-8")
        with patch.object(openrouter, "api_key", return_value=None):
            data = json_command("usage")
        states = {row["account"]: row["state"] for row in data["accounts"] if row["runtime"] == "claude"}
        self.assertEqual((states["off"], states["on"]), ("disabled", "ok"))
        self.assertEqual({row["account"] for row in data["spend"]}, {"on"})

    def test_cached_usage_from_before_a_config_change_is_not_shown(self):
        from cli_subagents import usage_view
        from cli_subagents.config import load_config

        self.write_config(accounts=("work",))
        json_command("usage")
        saved = state_dir() / "usage-snapshot.json"
        path = self.home / "config.toml"
        path.write_text(path.read_text(encoding="utf-8").replace('name = "work"', 'name = "office"\naliases = ["work"]'),
                        encoding="utf-8")
        for changed, shown in ((-60, "work"), (60, "office")):
            os.utime(path, (saved.stat().st_mtime + changed,) * 2)
            data = usage_view.json_snapshot(load_config, cached=True)
            names = {row["account"] for row in data["accounts"] if row["runtime"] == "claude"}
            self.assertIn(shown, names)
        self.assertNotIn("work", names)
        self.assertIs(data["refresh_pending"], True)

    def test_spend_reads_overlap_the_refresh_instead_of_trailing_it(self):
        import threading

        from cli_subagents import usage_view
        from cli_subagents.config import load_config

        self.write_config(accounts=("a1", "a2"))
        path = self.home / "config.toml"
        text = path.read_text(encoding="utf-8")
        for name in ("a1", "a2"):
            home = f'home = {json.dumps(str(self.root / "homes" / name))}'
            text = text.replace(home, f'{home}\nspend_cap_usd = 20\nspend_period = "week"')
        path.write_text(text, encoding="utf-8")
        barrier = threading.Barrier(2)

        def fake_spend(runtime, account, now=None, wait_for_ledger=True):
            # Both spend reads must be in flight together; a trailing serial read times out here.
            barrier.wait(timeout=5)
            return {"spend_caps": []}

        with patch.object(spend, "snapshot", side_effect=fake_spend):
            data = usage_view.snapshot(load_config(), refresh=False)
        accounts = {row["account"] for row in data["accounts"] if row["runtime"] == "claude"}
        self.assertEqual({"a1", "a2"} <= accounts, True)

    def test_usage_feed_shape_and_cached_spend(self):
        self.write_config(accounts=("deepseek",))
        with (self.home / "config.toml").open("a", encoding="utf-8") as config:
            config.write('openrouter_weekly_cap_usd = 20\nsection = "DeepSeek (OpenRouter)"\n[opencode]\nenabled = false\n')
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
        with patch.object(openrouter, "api_key", return_value=None):
            data = json_command("usage")
        self.assertEqual(set(data), {"generated_at", "accounts", "spend"})
        rows = {(row["runtime"], row["account"]): row for row in data["accounts"]}
        claude = rows["claude", "deepseek"]
        self.assertEqual(set(claude), {"runtime", "provider", "label", "account", "plan", "state", "cooldown_until",
                                      "pool_cooldowns", "running_jobs", "max_jobs", "source", "updated_at", "windows", "kind"})
        self.assertEqual(claude["pool_cooldowns"], {})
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
        self.assertEqual((agy["provider"], agy["label"]), ("antigravity", "Main"))
        self.assertEqual(rows["opencode", "primary"]["state"], "disabled")
        self.assertEqual(rows["opencode", "primary"]["windows"], [])
        self.assertEqual(rows["opencode", "primary"]["label"], "OpenCode free")
        self.assertEqual(data["spend"], [
            {"account": "deepseek", "period": "month", "used_usd": None, "cap_usd": None,
             "label": "DeepSeek (OpenRouter) · this month", "over_cap": False, "source": "openrouter",
             "section": "DeepSeek (OpenRouter)"},
            {"account": "deepseek", "period": "week", "used_usd": 3.2, "cap_usd": 20.0,
             "label": "DeepSeek (OpenRouter) · this week", "over_cap": False, "source": "openrouter",
             "section": "DeepSeek (OpenRouter)"},
        ])

    def test_usage_feed_resets_labels_and_plans(self):
        self.write_config(accounts=("api-key",), extra='include_primary = true\nplan = "auto"')
        path = self.home / "config.toml"
        with path.open("a", encoding="utf-8") as config:
            config.write('spend_caps = [{amount_usd = 1, window = "7d"}, {amount_usd = 2, window = "36500d"}]\n'
                         f'[codex]\nplan = "pro"\ninclude_primary = true\n[[codex.accounts]]\n'
                         f'name = "extra"\nhome = {json.dumps(str(self.root / "codex-extra"))}\n')
        write_json(self.primary / ".claude.json", {"oauthAccount": {"userRateLimitTier": "default_claude_max_5x"}})
        now = int(time.time())
        accounts.update_usage("codex", "primary", plan="free",
                              windows={"primary": {"utilization": 1, "resets_at": now - 1}})
        rollout = self.root / "codex-extra" / "sessions" / "2026" / "12" / "06" / "rollout-fixture.jsonl"
        rollout.parent.mkdir(parents=True)
        rollout.write_text(json.dumps({"payload": {"rate_limits": {
            "plan_type": "plus", "primary": {"used_percent": 20, "resets_at": now + 60},
        }}}) + "\n", encoding="utf-8")
        ledger = {"spend_caps": [{"spend_period": period, "spent_usd": used, "spend_cap_usd": cap}
                                 for period, used, cap in [("7d", 0.5, 1), ("36500d", 3, 2)]]}
        with patch.object(spend, "snapshot", return_value=ledger):
            data = json_command("usage")
        rows = {(row["runtime"], row["account"]): row for row in data["accounts"]}
        self.assertEqual(rows["claude", "primary"]["label"], "CLI seat")
        self.assertEqual(rows["claude", "primary"]["plan"], "max-5x")
        self.assertEqual(rows["codex", "extra"]["plan"], "plus")
        codex = rows["codex", "primary"]
        self.assertEqual((codex["label"], codex["plan"]), ("Main", "pro"))
        self.assertEqual(codex["windows"], [{"name": "5h", "group": None, "left_percent": None,
                                             "resets_at": now - 1, "reset_passed": True}])
        self.assertEqual([(cap["label"], cap["over_cap"]) for cap in data["spend"]],
                         [("api-key · 7 days", False), ("api-key · all time", True)])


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
        self.assertEqual(set(row), {"job_id", "runtime", "account", "account_plan", "model", "effort", "access", "state", "title",
                                   "cwd", "parent_job", "session_id", "started_at", "updated_at", "heartbeat",
                                   "heartbeat_at", "outcome", "duration_seconds", "cost", "continues", "continued_by"})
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
        # The limit caps finished rows only: the waiting job always appears.
        limited = json_command("jobs", "--all", "--limit", "2")["jobs"]
        self.assertEqual(len(limited), 3)
        self.assertIn(active, {row["job_id"] for row in limited})
        self.assertEqual(len([row for row in limited if row["state"] != "waiting"]), 2)
        messages.post_to_worker(active, "Use the default.", reply_to=question["id"])
        self.assertEqual(json_command("jobs")["jobs"][0]["state"], "running")

    def test_jobs_feed_keeps_verbatim_outcome_and_message(self):
        # X-2: the pane state word stays collapsed, but the JSON row's outcome is
        # the status outcome verbatim, with the status message when one was written.
        timeout = self.make_job()
        self.finish(timeout, "", outcome="timeout", message="deadline passed")
        error = self.make_job()
        self.finish(error, "", outcome="error", message="worker exited early")
        lost = self.make_job()
        self.finish(lost, "", outcome="lost", message="the runner never started")
        success = self.make_job()
        self.finish(success)
        rows = {row["job_id"]: row for row in json_command("jobs", "--all")["jobs"]}
        for job, outcome, message in (
            (timeout, "timeout", "deadline passed"),
            (error, "error", "worker exited early"),
            (lost, "lost", "the runner never started"),
        ):
            with self.subTest(outcome=outcome):
                self.assertEqual(rows[job]["state"], "failed")  # pane word unchanged
                self.assertEqual(rows[job]["outcome"], outcome)
                self.assertEqual(rows[job]["message"], message)
        self.assertEqual(rows[success]["state"], "done")
        self.assertEqual(rows[success]["outcome"], "success")
        self.assertNotIn("message", rows[success])

    def test_large_active_log_streams_with_identical_heartbeat_and_cost(self):
        # X-1: a multi-MB events.jsonl is read in one streaming pass; the row's
        # heartbeat and cost match a hand-computed expectation from the last
        # step event and the single cost event.
        from pathlib import Path

        events = [{"type": "system", "subtype": "init", "session_id": "s-1", "model": "claude-haiku-5-5"}]
        for index in range(12000):
            events.append(claude_tool(f"t{index}", "Read", {"file_path": str(self.project / "app.py")}))
            events.append(claude_result(f"t{index}", "ok"))
        events.append(claude_tool("tlast", "Bash", {"command": "python -m pytest -q"}))
        events.append({"type": "result", "session_id": "s-1",
                       "usage": {"input_tokens": 1000, "output_tokens": 200,
                                 "cache_read_input_tokens": 4000, "cache_creation_input_tokens": 2000},
                       "total_cost_usd": 0.14})
        job = self.make_job(events=events)
        events_path = jobs.job_dir(job) / "events.jsonl"
        self.assertGreater(events_path.stat().st_size, 2_000_000)

        # Bounded memory: the streaming helper keeps only the latest step
        # (and its pending call), however long the log is.
        activity = peek.PanelActivity("claude", "")
        record = peek._stream_activity(events_path, activity, None)
        self.assertEqual(record.model, "claude-haiku-5-5")
        self.assertEqual(activity.total, 12001)
        self.assertLessEqual(len(activity.steps), 1)
        self.assertLessEqual(len(activity._calls), 1)

        # The events file is never slurped whole through Path.read_text.
        folder = jobs.job_dir(job)
        status = jobs.load_status(folder, repair=False)
        original = Path.read_text

        def guard(self_path, *args, **kwargs):
            if self_path.name == "events.jsonl":
                raise AssertionError("events.jsonl read whole via Path.read_text")
            return original(self_path, *args, **kwargs)

        with patch.object(Path, "read_text", guard):
            row = peek._job_row(folder, status, peek._feed_spec(folder), "running", "claude", None, time.time())
        self.assertEqual(row["heartbeat"], "Haiku: running tests")
        self.assertEqual(row["cost"], {"usd": 0.14, "kind": "api_estimate", "tokens": {
            "input": 1000, "output": 200, "cache_read": 4000, "cache_write": 2000,
        }})

    # L4: parallel calls. A second call starting must not drop the first
    # call's pending entry: its later result still sets the test counts,
    # exactly as in the non-streaming `_read_activity` pass.
    def test_stream_activity_keeps_parallel_pending_call_result(self):
        events = [
            claude_tool("call1", "Bash", {"command": "python -m pytest -q"}),
            claude_tool("call2", "Read", {"file_path": str(self.project / "app.py")}),
            claude_result("call1", "5 passed in 0.10s"),
        ]
        job = self.make_job(events=events)
        events_path = jobs.job_dir(job) / "events.jsonl"

        streamed = peek.PanelActivity("claude", "")
        peek._stream_activity(events_path, streamed, None)
        self.assertEqual(streamed.tests, "5 passed")
        self.assertEqual(streamed.total, 2)
        self.assertLessEqual(len(streamed.steps), 1)  # steps stay pruned to the latest
        self.assertEqual(set(streamed._calls), {"call2"})  # call1 popped by its result

        whole = peek.PanelActivity("claude", "")
        peek._read_activity(events_path, whole, include_text=False)
        self.assertEqual(streamed.title("Haiku"), whole.title("Haiku"))
        self.assertEqual(streamed.tests, whole.tests)
        self.assertEqual(streamed.errors, whole.errors)
        self.assertEqual(streamed.total, whole.total)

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

    def test_session_keeps_transitive_helpers_of_finished_jobs(self):
        config = self.home / "config.toml"
        config.write_text("max_depth = 3\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            parent = self.make_job()
        # Helpers carry their parent_job from creation, as a worker's nested
        # start writes it; only the legacy title-less prompt is rewritten below.
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent}):
            helper = self.make_job()
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "2", "CLI_SUBAGENTS_JOB_ID": helper}):
            nested = self.make_job()
        unrelated = self.make_job()
        for job in (helper, nested):
            path = jobs.job_dir(job) / "spec.json"
            spec = json.loads(path.read_text(encoding="utf-8"))
            spec.pop("title")
            write_json(path, {**spec, "prompt": "\n[depth 2 of 2]\n\n  Build panel\nDetails"})
        self.finish(parent)
        # Creating the other jobs can take seconds on a busy machine.
        # Give this finished job a fixed duration independent of fixture setup.
        ended = int(time.time()) - 10
        jobs.update_status(parent, started_at=ended - 75, finished_at=ended)
        self.finish(helper, outcome="usage_limit")
        self.finish(unrelated)
        self.assertEqual([row["job_id"] for row in json_command("jobs", "--session", "host-a")["jobs"]], [nested])
        rows = {row["job_id"]: row for row in json_command("jobs", "--all", "--session", "host-a")["jobs"]}
        self.assertEqual(set(rows), {parent, helper, nested})
        self.assertEqual(rows[helper]["outcome"], "usage_limit")
        self.assertEqual(rows[parent]["outcome"], "success")
        self.assertIsNone(rows[parent]["heartbeat"])
        self.assertEqual(rows[parent]["duration_seconds"], 75)
        self.assertEqual(rows[nested]["title"], "Build panel")

    def test_scoped_history_includes_more_than_the_unscoped_default(self):
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            ids = {self.make_job() for _ in range(22)}
        for job in ids:
            self.finish(job)

        self.assertEqual(len(json_command("jobs", "--all")["jobs"]), 20)
        self.assertEqual({row["job_id"] for row in json_command("jobs", "--all", "--session", "host-a")["jobs"]}, ids)
        self.assertEqual(len(json_command("jobs", "--all", "--session", "host-a", "--limit", "3")["jobs"]), 3)

    def test_active_job_beyond_the_finished_limit_still_appears(self):
        # The limit caps finished rows only: an older still-running job must
        # appear however many newer finished jobs fill the limit first.
        ids = [f"job-{index:02}" for index in range(25)]
        with patch.object(jobs, "new_job_id", side_effect=ids):
            running = self.make_job()  # job-00, the oldest folder
            for _ in range(24):
                self.finish(self.make_job())
        feed = peek.job_feed(20, include_finished=True, include_chain_history=True)
        rows = feed["jobs"]
        finished = [row for row in rows if row["state"] not in ("queued", "running", "waiting")]
        self.assertIn(running, {row["job_id"] for row in rows})
        self.assertEqual(rows[-1]["job_id"], running)
        self.assertLessEqual(len(finished), 20)
        self.assertEqual(len(finished), 20)
        self.assertEqual(len(rows), 21)

    def test_paused_job_counts_toward_the_limit_like_a_finished_one(self):
        # Paused is not a live pane state (activeJob/LIVE_STATES exclude it),
        # so a paused job beyond the finished limit is not pulled in.
        ids = [f"job-{index:02}" for index in range(25)]
        with patch.object(jobs, "new_job_id", side_effect=ids):
            paused = self.make_job()  # job-00, the oldest folder
            jobs.update_status(paused, state="paused", outcome="paused",
                               paused_at=time.time(), finished_at=time.time())
            for _ in range(24):
                self.finish(self.make_job())
        rows = peek.job_feed(20, include_finished=True, include_chain_history=True)["jobs"]
        self.assertNotIn(paused, {row["job_id"] for row in rows})
        self.assertEqual(len(rows), 20)
        self.assertTrue(all(row["state"] != "paused" for row in rows))

    def test_continuations_keep_the_original_task_title_in_new_and_legacy_specs(self):
        task = "Make the csa status band use the full width, and move the cost breakdown into a side pane"
        origin = jobs.create_job(
            runtime="claude", cwd=str(self.project), start=False,
            prompt=f"[depth 1 of 2: one helper]\n\nRouting context.\n\n# **Task:** {task}\n\nMore detail.",
        )["job_id"]
        self.finish(origin, session_id="worker-session", account="a1")
        # Exercise the real continuation path without launching a worker process.
        create = jobs.create_job
        with patch.object(jobs, "create_job", side_effect=lambda **kwargs: create(**kwargs, start=False)):
            continued = tools.continue_job(origin, "The first follow-up.")["new_job"]["job_id"]
            self.assertEqual(jobs.read_spec(continued).title, task)
            self.assertEqual(jobs.read_spec(continued).prompt, "The first follow-up.")

            for job in (origin, continued):
                path = jobs.job_dir(job) / "spec.json"
                spec = json.loads(path.read_text(encoding="utf-8"))
                spec.pop("title")
                write_json(path, spec)
            self.assertEqual(json_command("jobs")["jobs"][0]["title"], task)

            self.finish(continued, session_id="worker-session", account="a1")
            latest = tools.continue_job(continued, "The second follow-up.")["new_job"]["job_id"]
            self.assertEqual(jobs.read_spec(latest).title, task)
            self.assertEqual(json_command("jobs")["jobs"][0]["title"], task)

    def test_session_can_find_a_chain_resumed_from_another_session(self):
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-a"}):
            origin = self.make_job()
        self.finish(origin, session_id="worker-session", account="a1")
        create = jobs.create_job
        with (patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "host-b"}),
              patch.object(jobs, "create_job", side_effect=lambda **kwargs: create(**kwargs, start=False))):
            continuation = tools.continue_job(origin, "Keep going.")["new_job"]["job_id"]
        unrelated = self.make_job()
        for session in ("host-a", "host-b"):
            with self.subTest(session=session):
                rows = {row["job_id"]: row for row in json_command("jobs", "--all", "--session", session)["jobs"]}
                self.assertEqual(set(rows), {origin, continuation})
                self.assertNotIn(unrelated, rows)
                self.assertEqual(rows[origin]["continued_by"], continuation)
                self.assertEqual(rows[continuation]["continues"], origin)
                self.assertEqual(rows[continuation]["session_id"], "host-b")
                self.assertEqual({job_id for job_id, row in rows.items() if row.get("chain_context")},
                                 {continuation} if session == "host-a" else {origin})
                active = json_command("jobs", "--session", session)["jobs"]
                self.assertEqual([row["job_id"] for row in active], [continuation])
        self.assertEqual(set(row["job_id"] for row in json_command("jobs", "--all")["jobs"]),
                         {origin, continuation, unrelated})

    def test_default_history_keeps_older_runs_in_a_recent_chain(self):
        ids = ["chain-origin", *[f"middle-{i:02}" for i in range(19)], "recent-run"]
        with patch.object(jobs, "new_job_id", side_effect=ids):
            origin = self.make_job()
            self.finish(origin)
            for _ in range(19):
                self.finish(self.make_job())
            latest = self.make_job(continues=origin)
        rows = {row["job_id"]: row for row in json_command("jobs", "--all")["jobs"]}
        self.assertEqual(set(rows), set(ids))
        self.assertEqual(rows[origin]["continued_by"], latest)
        # With an explicit limit there is no chain-history pass, but the
        # limit now caps finished rows only, so the running latest run plus
        # the 20 finished runs (the origin included) all appear.
        limited = {row["job_id"] for row in json_command("jobs", "--all", "--limit", "20")["jobs"]}
        self.assertEqual(limited, set(ids))

    def test_antigravity_effort_comes_from_the_model_id(self):
        models = {
            "claude-opus-5-5-medium": "medium",
            "claude-opus-5-5-high": "high",
            "claude-opus-5-5-xhigh": "xhigh",
            "gemini-4-neon-high": "high",
            "claude-opus-5-5": None,
        }
        for model in models:
            self.make_job("antigravity", model=model)
        rows = json_command("jobs")["jobs"]
        self.assertEqual({row["model"]: row["effort"] for row in rows}, models)

    def test_shell_heartbeat_unwraps_commands(self):
        def codex_shell(command, item_id):
            return {"type": "item.started", "item": {"id": item_id, "type": "command_execution", "command": command}}

        shell = r'"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe" -Command '
        job = self.make_job("codex", model="codex", events=[codex_shell(shell + "'git status'", "item_0")])
        self.assertEqual(json_command("jobs")["jobs"][0]["heartbeat"], "Codex: running git status")
        self.append(job, [codex_shell(shell + "'$root = Get-Location\nGet-Item $root'", "item_1")])
        self.assertEqual(json_command("jobs")["jobs"][0]["heartbeat"], "Codex: running a PowerShell command")

    def test_csa_tool_heartbeats_describe_the_action(self):
        job = self.make_job("codex", model="codex")
        for server, tool, phrase in (
            ("csa_parent", "message_parent", "messaging the manager"),
            ("cli-subagents", "subagent_wait", "waiting for a helper"),
            ("cli-subagents", "subagent_start", "starting a helper"),
        ):
            with self.subTest(tool=tool):
                self.append(job, [{"type": "item.started", "item": {
                    "type": "mcp_tool_call", "server": server, "tool": tool,
                }}])
                self.assertEqual(json_command("jobs")["jobs"][0]["heartbeat"], f"Codex: {phrase}")
        claude = self.make_job(events=[claude_tool("t1", "mcp__plugin_cli-subagents_cli-subagents__subagent_start", {})])
        rows = {row["job_id"]: row for row in json_command("jobs")["jobs"]}
        self.assertIn("starting a helper", rows[claude]["heartbeat"])

    def test_job_cost_for_subscriptions_deepseek_and_missing_usage(self):
        self.write_config(accounts=("deepseek",))
        with (self.home / "config.toml").open("a", encoding="utf-8") as config:
            config.write('kind = "openrouter"\n')
        claude_usage = {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 4000,
                        "cache_creation_input_tokens": 2000}
        claude_result = {"type": "result", "usage": claude_usage, "total_cost_usd": 0.14}
        claude = self.make_job(events=[claude_result])
        deepseek = self.make_job(model="deepseek/deepseek-v4.1-flash-1017", account="deepseek",
                                 events=[claude_result])
        codex_events = [
            {"type": "thread.started", "thread_id": "test-thread"},
            {"type": "turn.completed", "usage": {"input_tokens": 200, "output_tokens": 20,
                                                  "cached_input_tokens": 150}},
            {"type": "turn.completed", "usage": {"input_tokens": 1000, "output_tokens": 100,
                                                  "cached_input_tokens": 600, "cache_write_input_tokens": 100}},
        ]
        codex = self.make_job("codex", model="gpt-6.2-sol", events=codex_events)
        astra = self.make_job("codex", model="gpt-6.3-astra", events=codex_events)
        agy = self.make_job("antigravity", model="gemini-4-neon-medium", events=[
            {"event": "result", "result": {"usage": {"input_tokens": 1000, "output_tokens": 200,
                                                     "thinking_tokens": 50, "cache_read_tokens": 2000}}},
        ])
        missing = self.make_job("antigravity", model="gemini-4-hydrogen", events=[{"event": "result", "result": {}}])
        unknown = self.make_job(model="unknown", events=[claude_result])
        self.finish(claude)
        rows = {row["job_id"]: row["cost"] for row in json_command("jobs", "--all")["jobs"]}
        self.assertEqual(rows[claude], {"usd": 0.14, "kind": "api_estimate", "tokens": {
            "input": 1000, "output": 200, "cache_read": 4000, "cache_write": 2000,
        }})
        self.assertEqual(rows[deepseek]["kind"], "billed")
        self.assertAlmostEqual(rows[deepseek]["usd"], 0.00036456)
        self.assertEqual(rows[codex]["tokens"], {"input": 300, "output": 100, "cache_read": 600, "cache_write": 100})
        self.assertAlmostEqual(rows[codex]["usd"], 0.00191)
        self.assertEqual(rows[astra]["kind"], rows[codex]["kind"])
        self.assertAlmostEqual(rows[astra]["usd"], 0.00764)
        self.assertAlmostEqual(rows[agy]["usd"], 0.0063)
        self.assertEqual(rows[missing], {"usd": None, "kind": "none", "tokens": dict.fromkeys(rows[claude]["tokens"])})
        self.assertEqual(rows[unknown], {**rows[claude], "usd": None, "kind": "none"})

    def test_opus_and_sonnet_5_6_jobs_have_a_cost(self):
        usage = {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 4000,
                 "cache_creation_input_tokens": 2000}
        expected = {self.make_job(model="claude-opus-5-6", events=[{"type": "result", "usage": usage}]): 0.0188,
                    self.make_job(model="claude-sonnet-5-6", events=[{"type": "result", "usage": usage}]): 0.0094}
        rows = {row["job_id"]: row["cost"] for row in json_command("jobs", "--all")["jobs"]}
        for job, usd in expected.items():
            self.assertEqual(rows[job]["kind"], "api_estimate")
            self.assertAlmostEqual(rows[job]["usd"], usd)

    def test_resumed_antigravity_cost_uses_only_new_tokens(self):
        def result(input_tokens):
            return {"event": "result", "result": {"conversation_id": "conversation", "usage": {
                "input_tokens": input_tokens, "output_tokens": input_tokens // 10, "cache_read_tokens": input_tokens,
            }}}

        model = "gemini-4-neon"
        original = self.make_job("antigravity", model=model, events=[result(1000)])
        self.finish(original)
        continuation = self.make_job("antigravity", model=model, continues=original, events=[result(2500)])
        row = json_command("jobs")["jobs"][0]
        self.assertEqual(row["job_id"], continuation)
        self.assertEqual(row["cost"]["tokens"], {"input": 1500, "output": 150, "cache_read": 1500,
                                                  "cache_write": None})
