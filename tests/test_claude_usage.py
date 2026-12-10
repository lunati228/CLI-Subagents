from datetime import datetime, timezone
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch

import threading

from helpers import TempHome
from cli_subagents import accounts, claude_usage, usage_view
from cli_subagents.config import load_config


FIXTURE = Path(__file__).with_name("fixtures").joinpath("claude-usage.txt").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 7, 4, tzinfo=timezone.utc).timestamp()


class ClaudeUsageTests(TempHome):
    def setUp(self):
        super().setUp()
        self._oauth(self.primary, "default_claude_max_5x")

    @staticmethod
    def _oauth(home, tier):
        home.mkdir(parents=True, exist_ok=True)
        (home / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"userRateLimitTier": tier}}), encoding="utf-8")

    @staticmethod
    def _api_settings(home):
        home.mkdir(parents=True, exist_ok=True)
        (home / "settings.json").write_text(json.dumps({"env": {
            "ANTHROPIC_BASE_URL": "https://example.invalid", "ANTHROPIC_API_KEY": "test-key",
        }}), encoding="utf-8")

    def test_subscription_seats_are_read_and_api_accounts_are_not(self):
        self.write_config(accounts=("personal", "api-key", "deepseek", "ember"),
                          extra="include_primary = true")
        personal = self.root / "homes" / "personal"
        self._oauth(personal, "default_claude_pro")
        for name in ("api-key", "deepseek", "ember"):
            home = self.root / "homes" / name
            self._oauth(home, "default_claude_pro")
            self._api_settings(home)
        calls = []

        def fake(argv, **kwargs):
            calls.append((argv, kwargs))
            self.assertLessEqual(kwargs["timeout"], 15)
            if argv[-1] == "--version":
                return CompletedProcess(argv, 0, "2.1.332 (Claude Code)\n", "")
            self.assertEqual(argv[argv.index("--model") + 1], "claude-haiku-5-5")
            self.assertEqual(argv[argv.index("--effort") + 1], "low")
            return CompletedProcess(argv, 0, json.dumps({
                "is_error": False, "num_turns": 0, "total_cost_usd": 0, "result": FIXTURE,
            }), "")

        config = load_config()
        with (patch.object(claude_usage.subprocess, "run", side_effect=fake),
              patch.object(claude_usage.time, "time", return_value=NOW),
              patch.object(usage_view, "refresh_antigravity")):
            rows = {row["account"]: row for row in usage_view.snapshot(config)["accounts"]
                    if row["runtime"] == "claude"}
        homes_read = {kwargs["env"]["CLAUDE_CONFIG_DIR"] for argv, kwargs in calls if "-p" in argv}
        self.assertEqual(homes_read, {str(self.primary), str(personal)})
        for name in ("primary", "personal"):
            self.assertEqual(rows[name]["source"], "claude /usage")
            self.assertEqual((rows[name]["updated_at"], rows[name]["checked_at"]), (NOW, NOW))
            self.assertEqual([(w["group"], w["name"], w["left_percent"]) for w in rows[name]["windows"]],
                             [(None, "5h", 100), (None, "week", 0), ("Fable", "week", 66)])
        self.assertEqual(rows["personal"]["plan"], "pro")
        for name in ("api-key", "deepseek", "ember"):
            self.assertIsNone(rows[name]["source"])
            self.assertEqual(rows[name]["windows"], [])
            self.assertNotIn("checked_at", rows[name])

    def test_a_model_turn_on_one_seat_does_not_back_off_another(self):
        self.write_config(accounts=("personal",))
        personal_home = self.root / "homes" / "personal"
        self._oauth(personal_home, "default_claude_pro")
        runtime = load_config().runtime("claude")
        personal = runtime.find("personal")
        prompts = []

        def fake(argv, **kwargs):
            if argv[-1] == "--version":
                return CompletedProcess(argv, 0, "2.1.332 (Claude Code)\n", "")
            home = kwargs["env"]["CLAUDE_CONFIG_DIR"]
            prompts.append(home)
            if home == str(personal.home):
                return CompletedProcess(argv, 0, json.dumps({
                    "is_error": False, "num_turns": 1, "total_cost_usd": 0.0001,
                    "result": "a model's answer", "modelUsage": {"claude-haiku-5-5": {}},
                }), "")
            return CompletedProcess(argv, 0, json.dumps({
                "is_error": False, "num_turns": 0, "total_cost_usd": 0, "result": FIXTURE,
            }), "")

        with (patch.object(claude_usage.subprocess, "run", side_effect=fake),
              patch.object(claude_usage.time, "time", return_value=NOW)):
            record = claude_usage.observation(runtime, refresh=True, account=personal)
            self.assertTrue(record["model_turn"])
            self.assertTrue(record["check_failed"])
            primary = claude_usage.observation(runtime, refresh=True, force=True)
            self.assertEqual(primary["windows"]["seven_day"]["utilization"], 1.0)
            prompts_so_far = len(prompts)
            claude_usage.observation(runtime, refresh=True, force=True, account=personal)
            self.assertEqual(len(prompts), prompts_so_far)

    def test_seats_read_together_behind_one_version_probe(self):
        self.write_config(accounts=("personal",), extra="include_primary = true")
        self._oauth(self.root / "homes" / "personal", "default_claude_pro")
        runtime = load_config().runtime("claude")
        barrier = threading.Barrier(2)
        versions = []

        def fake(argv, **kwargs):
            if argv[-1] == "--version":
                versions.append(argv)
                return CompletedProcess(argv, 0, "2.1.332 (Claude Code)\n", "")
            # Both seats must be in flight together; a sequential read times out here.
            barrier.wait(timeout=10)
            return CompletedProcess(argv, 0, json.dumps({
                "is_error": False, "num_turns": 0, "total_cost_usd": 0, "result": FIXTURE,
            }), "")

        with (patch.object(claude_usage.subprocess, "run", side_effect=fake),
              patch.object(claude_usage.time, "time", return_value=NOW)):
            readings = claude_usage.observations(runtime, refresh=True)
        self.assertEqual(len(versions), 1)
        self.assertEqual(readings["primary"]["windows"]["seven_day"]["utilization"], 1.0)
        self.assertEqual(readings["personal"]["windows"]["seven_day"]["utilization"], 1.0)

    def test_an_unusable_cli_probes_once_and_reads_no_seat(self):
        self.write_config(accounts=("personal",), extra="include_primary = true")
        self._oauth(self.root / "homes" / "personal", "default_claude_pro")
        runtime = load_config().runtime("claude")
        with patch.object(claude_usage.subprocess, "run",
                          return_value=CompletedProcess([], 0, "2.1.117 (Claude Code)", "")) as run:
            readings = claude_usage.observations(runtime, refresh=True)
        self.assertEqual(run.call_count, 1)
        self.assertEqual({name: row["check_failed"] for name, row in readings.items()},
                         {"primary": True, "personal": True})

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
