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

    def test_refresh_uses_each_account_environment_and_caches_failures(self):
        extra = Account("extra", self.root / "extra")
        runtime = RuntimeConfig("antigravity", self.primary, accounts=[extra])
        payload = Path(__file__).with_name("fixtures").joinpath("agy-usage.json").read_bytes()

        def agy(command, **kwargs):
            if command[-1] == "--version":
                return CompletedProcess(command, 0, "1.5.25", "")
            self.assertEqual(command[-2:], ["usage", "--json"])
            home = kwargs["env"]["USERPROFILE"]
            if home == str(extra.home):
                return CompletedProcess(command, 0, payload)
            self.assertEqual(home, os.environ["USERPROFILE"])
            return CompletedProcess(command, 1, b"", b"sign-in required")

        with patch("cli_subagents.runtimes.antigravity.subprocess.run", side_effect=agy) as launch:
            usage_view.refresh_antigravity(runtime)
            usage_view.refresh_antigravity(runtime)
        self.assertEqual(launch.call_count, 3)
        records = accounts.load_usage("antigravity")
        self.assertEqual(records["primary"]["groups"], {})
        self.assertIn("Gemini Models", records["extra"]["groups"])
        self.assertGreater(records["extra"]["observed_at"], 0)


if __name__ == "__main__":
    unittest.main()
