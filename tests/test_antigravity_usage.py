import json
import os
from pathlib import Path
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, usage_view
from cli_subagents.config import Account, RuntimeConfig


class AntigravityUsageTests(TempHome):
    def test_group_ranking(self):
        first = Account("a", self.root / "a")
        second = Account("b", self.root / "b")
        runtime = RuntimeConfig("antigravity", self.primary, accounts=[first, second],
                                failover="on-limit", include_primary=False)
        now = 1765000000
        exhausted = {"seven_day": {"utilization": 1, "resets_at": now + 86400}}
        room = {"seven_day": {"utilization": 0.2, "resets_at": now + 86400}}

        def ranked(model):
            return [a.name for a in accounts.ranked_accounts(runtime, model=model, now=now)[0]]

        accounts.update_usage("antigravity", "a", last_used=1)
        accounts.update_usage("antigravity", "b", last_used=2)
        print(f"Before observations: Neon {ranked('gemini-4-neon')}, Opus {ranked('claude-opus-4-7')}")
        accounts.update_usage("antigravity", "a", groups={"Gemini Models": exhausted, "Claude and GPT models": room})
        accounts.update_usage("antigravity", "b", groups={"Gemini Models": room, "Claude and GPT models": exhausted})
        print(f"With observations: Neon {ranked('gemini-4-neon')}, Opus {ranked('claude-opus-4-7')}")
        self.assertEqual(ranked("gemini-4-neon"), ["b", "a"])
        self.assertEqual(ranked("claude-opus-4-7"), ["a", "b"])

    def test_real_json_shape(self):
        from cli_subagents.runtimes.antigravity import quota_windows

        raw = Path(__file__).with_name("fixtures").joinpath("agy-usage.json").read_text(encoding="utf-8")
        groups = quota_windows(json.loads(raw))
        self.assertAlmostEqual(groups["Gemini Models"]["seven_day"]["utilization"], 0.0104460120201111)
        self.assertEqual(groups["Claude and GPT models"]["five_hour"], {"utilization": 0, "resets_at": None})

    def test_refresh_uses_each_account_environment_and_retries_only_failures(self):
        extra = Account("extra", self.root / "extra")
        runtime = RuntimeConfig("antigravity", self.primary, accounts=[extra])
        payload = Path(__file__).with_name("fixtures").joinpath("agy-usage.json").read_bytes()
        primary_calls = 0

        def agy(command, **kwargs):
            nonlocal primary_calls
            if command[-1] == "--version":
                return CompletedProcess(command, 0, "1.5.25", "")
            self.assertEqual(command[-2:], ["usage", "--json"])
            home = kwargs["env"]["USERPROFILE"]
            if home == str(extra.home):
                return CompletedProcess(command, 0, payload)
            self.assertEqual(home, os.environ["USERPROFILE"])
            primary_calls += 1
            return (CompletedProcess(command, 1, b"", b"sign-in required") if primary_calls == 1
                    else CompletedProcess(command, 0, payload))

        with (patch("cli_subagents.runtimes.antigravity.subprocess.run", side_effect=agy) as launch,
              patch("cli_subagents.usage_view.time.time", return_value=2000) as clock):
            usage_view.refresh_antigravity(runtime)
            self.assertFalse(accounts.load_usage("antigravity")["primary"].get("groups"))
            clock.return_value += 59
            usage_view.refresh_antigravity(runtime)
            self.assertEqual(launch.call_count, 3)
            clock.return_value += 2
            usage_view.refresh_antigravity(runtime)
        self.assertEqual(launch.call_count, 5)
        records = accounts.load_usage("antigravity")
        self.assertIn("Gemini Models", records["primary"]["groups"])
        self.assertIn("Gemini Models", records["extra"]["groups"])
        self.assertGreater(records["extra"]["observed_at"], 0)

    def test_failed_refresh_keeps_the_last_successful_observation(self):
        runtime = RuntimeConfig("antigravity", self.primary)
        groups = {"Gemini Models": {"seven_day": {"utilization": 0.1}}}
        accounts.update_usage("antigravity", "primary", checked_at=1000, observed_at=1000, groups=groups)
        with (patch("cli_subagents.usage_view.time.time", return_value=2000),
              patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.usage_command", return_value=["agy"]),
              patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.usage_windows", return_value={})):
            usage_view.refresh_antigravity(runtime)
        record = accounts.load_usage("antigravity")["primary"]
        self.assertEqual(record["groups"], groups)
        self.assertEqual(record["observed_at"], 1000)
        self.assertEqual(record["checked_at"], 2000)


if __name__ == "__main__":
    unittest.main()
