import json
import os
import time
from pathlib import Path
from subprocess import CompletedProcess
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, limits, usage_view
from cli_subagents.config import Account, QuotaPool, RuntimeConfig, load_config, save_config
from cli_subagents.runtimes.base import clear_probe_cache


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

        # The version probe is cached on the real monotonic clock (60s TTL), so fake
        # it in step with time.time: the +61s step below must really expire the TTL
        # and re-spawn the probe, as a real 61s wait would.
        probe_now = [1000.0]
        clear_probe_cache()
        with (patch("cli_subagents.runtimes.antigravity.subprocess.run", side_effect=agy) as launch,
              patch("cli_subagents.usage_view.time.time", return_value=2000) as clock,
              patch("cli_subagents.runtimes.base.time.monotonic", side_effect=lambda: probe_now[0])):
            usage_view.refresh_antigravity(runtime)
            self.assertFalse(accounts.load_usage("antigravity")["primary"].get("groups"))
            clock.return_value += 59
            probe_now[0] += 59
            usage_view.refresh_antigravity(runtime)
            self.assertEqual(launch.call_count, 3)
            clock.return_value += 2
            probe_now[0] += 2
            usage_view.refresh_antigravity(runtime)
        self.assertEqual(launch.call_count, 5)
        records = accounts.load_usage("antigravity")
        self.assertIn("Gemini Models", records["primary"]["groups"])
        self.assertIn("Gemini Models", records["extra"]["groups"])
        self.assertGreater(records["extra"]["observed_at"], 0)

    def test_opus_pool_cooldown_refuses_only_opus(self):
        # Snapshot-shaped state through the limits admission path: both accounts
        # hold Gemini quota, but the opus pool is cooling down on both.
        # Real-clock based: the room line drops usage older than a day by the real clock,
        # so a fixed timestamp turns this test red a day later.
        now = int(time.time())
        until = now + 97232
        config = load_config()
        item = config.runtime("antigravity")
        item.primary = self.root / "agy-primary"
        item.accounts = [Account("gemini-2", self.root / "gemini-2")]
        item.include_primary = True
        item.failover = "on-limit"
        item.max_jobs_per_account = 10
        item.pools = [QuotaPool("opus", ["claude-opus-*"]), QuotaPool("neon", ["gemini-4-neon-*"]),
                      QuotaPool("hydrogen", ["gemini-4-hydrogen-*"]), QuotaPool("flash", ["gemini-4-flash-*"])]
        save_config(config)
        groups = {"Gemini Models": {"seven_day": {"utilization": 0.237, "resets_at": now + 86400}},
                  "Claude and GPT models": {"seven_day": {"utilization": 1.0, "resets_at": now + 86400}}}
        for name in ("primary", "gemini-2"):
            accounts.update_usage("antigravity", name, groups=groups,
                                  observed_at=now, checked_at=now)
            accounts.set_pool_cooldown("antigravity", name, "opus", until, "quota")

        def admit(model):
            with patch("cli_subagents.limits._available_runtime", side_effect=lambda name: name == "claude"):
                return limits.admit(load_config(), "antigravity", model=model, now=now)

        for model in ("gemini-4-neon-high", "gemini-4-hydrogen-high", "gemini-4-flash"):
            self.assertIn(admit(model).account, ("primary", "gemini-2"), model)
        with self.assertRaises(limits.LimitError) as raised:
            admit("claude-opus-4-7")
        message = str(raised.exception)
        self.assertIn("pool opus", message.splitlines()[0])
        self.assertIn("usage limit until", message)
        self.assertIn("0% left (Claude and GPT models week", message)
        self.assertLess(message.index("0% left (Claude and GPT models"),
                        message.index("Gemini Models week 76% left"))

    def test_opus_refusal_headlines_claude_group_even_when_gemini_is_spent(self):
        # Gemini is nearly spent (3% left) and Claude/GPT has half left, so a
        # max-utilization headline would lead Gemini; an opus refusal must not.
        now = int(time.time())
        config = load_config()
        item = config.runtime("antigravity")
        item.primary = self.root / "agy-primary"
        item.accounts = [Account("gemini-2", self.root / "gemini-2")]
        item.include_primary = True
        item.failover = "on-limit"
        item.max_jobs_per_account = 10
        item.pools = [QuotaPool("opus", ["claude-opus-*"]), QuotaPool("neon", ["gemini-4-neon-*"])]
        save_config(config)
        groups = {"Gemini Models": {"seven_day": {"utilization": 0.97, "resets_at": now + 86400}},
                  "Claude and GPT models": {"seven_day": {"utilization": 0.5, "resets_at": now + 86400}}}
        for name in ("primary", "gemini-2"):
            accounts.update_usage("antigravity", name, groups=groups,
                                  observed_at=now, checked_at=now)
            accounts.set_pool_cooldown("antigravity", name, "opus", now + 100000, "quota")

        def admit(model):
            with patch("cli_subagents.limits._available_runtime", side_effect=lambda name: name == "claude"):
                return limits.admit(load_config(), "antigravity", model=model, now=now)

        with self.assertRaises(limits.LimitError) as raised:
            admit("claude-opus-4-7")
        agy_section = str(raised.exception).rsplit("Antigravity ", 1)[1].split(" · ")[0]
        self.assertTrue(agy_section.startswith("primary 50% left (Claude and GPT models week"), agy_section)
        self.assertIn("Gemini Models week 3% left", agy_section)

        # Conversely a Gemini model headlines Gemini, even though Claude/GPT
        # has far more room here.
        neon = usage_view.room_line(load_config(), ["antigravity"], now, model="gemini-4-neon-high")
        neon_section = neon.split("Antigravity ", 1)[1].split(" · ")[0]
        self.assertTrue(neon_section.startswith("primary 3% left (Gemini Models week"), neon_section)

    def test_failed_refresh_stores_the_check_error(self):
        runtime = RuntimeConfig("antigravity", self.primary)
        with (patch("cli_subagents.usage_view.time.time", return_value=2000),
              patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.usage_command", return_value=["agy"]),
              patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.usage_windows",
                    side_effect=KeyError("seven_day"))):
            usage_view.refresh_antigravity(runtime)
        record = accounts.load_usage("antigravity")["primary"]
        self.assertTrue(record["check_failed"])
        self.assertEqual(record["checked_at"], 2000)
        self.assertIn("seven_day", record["check_error"])

    def test_failed_refresh_error_redacts_paths_and_commands(self):
        runtime = RuntimeConfig("antigravity", self.primary)
        leak = ("agy usage exited 1: C:\\Users\\fake\\secret\\agy.exe usage --json "
                f"in relative/path/secret {{\"args\": [\"--json\"]}} --token abc123 failed for {self.home}")
        with (patch("cli_subagents.usage_view.time.time", return_value=2000),
              patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.usage_command", return_value=["agy"]),
              patch("cli_subagents.runtimes.antigravity.AntigravityRuntime.usage_windows",
                    side_effect=RuntimeError(leak))):
            usage_view.refresh_antigravity(runtime)
        record = accounts.load_usage("antigravity")["primary"]
        self.assertTrue(record["check_failed"])
        self.assertIn("RuntimeError", record["check_error"])
        self.assertNotIn("fake", record["check_error"])
        self.assertNotIn("secret", record["check_error"])
        self.assertNotIn("agy.exe", record["check_error"])
        self.assertNotIn("--json", record["check_error"])
        self.assertNotIn("relative/path/secret", record["check_error"])
        self.assertNotIn("abc123", record["check_error"])
        self.assertNotIn(str(self.home), record["check_error"])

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
