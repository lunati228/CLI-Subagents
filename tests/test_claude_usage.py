from datetime import datetime, timezone
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import accounts, claude_usage, usage_view
from cli_subagents.config import load_config


FIXTURE = Path(__file__).with_name("fixtures").joinpath("claude-usage.txt").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 7, 4, tzinfo=timezone.utc).timestamp()


class ClaudeUsageTests(TempHome):
    def test_usage_wins_over_the_job_event_and_observations_are_cached(self):
        accounts.record_rate_limit_event("claude", "primary", {
            "rateLimitType": "seven_day", "utilization": 0.9,
        })
        calls = []

        def fake(argv, **kwargs):
            calls.append(argv)
            self.assertEqual(kwargs["env"]["CLAUDE_CONFIG_DIR"], str(self.primary))
            self.assertEqual(kwargs["env"]["MSYS_NO_PATHCONV"], "1")
            self.assertLessEqual(kwargs["timeout"], 15)
            if argv[-1] == "--version":
                return CompletedProcess(argv, 0, "2.1.332 (Claude Code)\n", "")
            self.assertEqual(argv[argv.index("-p") + 1], "/usage")
            self.assertIn("--no-session-persistence", argv)
            # Should Claude Code ever answer `/usage` with a model, it is the cheapest one at low effort.
            self.assertEqual(argv[argv.index("--model") + 1], "claude-haiku-5-5")
            self.assertEqual(argv[argv.index("--effort") + 1], "low")
            return CompletedProcess(argv, 0, json.dumps({
                "is_error": False, "num_turns": 0, "total_cost_usd": 0, "result": FIXTURE,
            }), "")

        self.write_config(accounts=())
        config = load_config()
        with (patch.object(claude_usage.subprocess, "run", side_effect=fake),
              patch.object(claude_usage.time, "time", return_value=NOW) as clock,
              patch.object(usage_view, "refresh_antigravity")):
            row = usage_view.snapshot(config)["accounts"][0]
            self.assertEqual(row["source"], "claude /usage")
            self.assertEqual((row["updated_at"], row["checked_at"]), (NOW, NOW))
            self.assertEqual([(w["group"], w["name"], w["left_percent"]) for w in row["windows"]],
                             [(None, "5h", 100), (None, "week", 0), ("Fable", "week", 66)])
            clock.return_value += 1
            usage_view.snapshot(config)
            self.assertEqual(len(calls), 2)
            row = usage_view.json_snapshot(lambda: config, cached=False, force=True)["accounts"][0]
            self.assertEqual(row["checked_at"], NOW + 1)
            self.assertEqual(len(calls), 4)
        self.assertEqual(accounts.load_usage("claude")["primary"]["windows"]["seven_day"]["utilization"], 0.9)

    def test_reset_text_and_optional_session(self):
        now = datetime(2026, 12, 31, 22, tzinfo=timezone.utc).timestamp()
        parsed = claude_usage.parse_windows(
            "Current week (all models): 2.5% used · resets Jan 3 at 9am (UTC)\n"
            "Current week (Fable): 0% used\n"
            "Current week (Sonnet): 60% used\n", now)
        self.assertEqual(parsed, {
            "windows": {"seven_day": {"utilization": 0.025,
                                      "resets_at": datetime(2027, 1, 3, 9, tzinfo=timezone.utc).timestamp()}},
            "groups": {"Fable": {"seven_day": {"utilization": 0, "resets_at": None}}},
        })

    def test_old_cli_never_receives_usage_prompt(self):
        self.write_config(accounts=())
        with patch.object(claude_usage.subprocess, "run",
                          return_value=CompletedProcess([], 0, "2.1.117 (Claude Code)", "")) as run:
            row = claude_usage.observation(load_config().runtime("claude"), refresh=True)
        self.assertTrue(row["check_failed"])
        self.assertIn("checked_at", row)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][-1], "--version")

    def test_a_model_turn_backs_off_for_half_an_hour_even_when_forced(self):
        self.write_config(accounts=())
        runtime = load_config().runtime("claude")
        calls = []

        def fake(argv, **kwargs):
            calls.append(argv)
            if argv[-1] == "--version":
                return CompletedProcess(argv, 0, "2.1.332 (Claude Code)\n", "")
            return CompletedProcess(argv, 0, json.dumps({
                "is_error": False, "num_turns": 1, "total_cost_usd": 0.0001, "result": "a model's answer",
                "modelUsage": {"claude-haiku-5-5": {}},
            }), "")

        with (patch.object(claude_usage.subprocess, "run", side_effect=fake),
              patch.object(claude_usage.time, "time", return_value=NOW) as clock):
            record = claude_usage.observation(runtime, refresh=True)
            self.assertTrue(record["check_failed"])
            self.assertTrue(record["model_turn"])
            prompts = lambda: sum(1 for argv in calls if "-p" in argv)
            self.assertEqual(prompts(), 1)
            clock.return_value += claude_usage.RETRY_SECONDS + 1
            claude_usage.observation(runtime, refresh=True, force=True)
            self.assertEqual(prompts(), 1)
            clock.return_value += claude_usage.MODEL_TURN_BACKOFF_SECONDS
            claude_usage.observation(runtime, refresh=True)
            self.assertEqual(prompts(), 2)

    def test_timeout_keeps_the_previous_timestamp_and_retries_with_backoff(self):
        self.write_config(accounts=())
        runtime = load_config().runtime("claude")
        with (patch.object(claude_usage.time, "time", return_value=NOW) as clock,
              patch.object(claude_usage, "_read", side_effect=[
                  claude_usage.parse_windows(FIXTURE, NOW), TimeoutExpired("claude", 7), {},
              ]) as read):
            first = claude_usage.observation(runtime, refresh=True)
            clock.return_value += claude_usage.CACHE_SECONDS
            failed = claude_usage.observation(runtime, refresh=True)
            self.assertTrue(failed["check_failed"])
            self.assertGreater(failed["checked_at"], first["checked_at"])
            self.assertEqual(failed["observed_at"], first["observed_at"])
            self.assertEqual(failed["windows"], first["windows"])
            claude_usage.observation(runtime, refresh=True)
            self.assertEqual(read.call_count, 2)
            clock.return_value += claude_usage.RETRY_SECONDS
            claude_usage.observation(runtime, refresh=True)
            self.assertEqual(read.call_count, 3)
