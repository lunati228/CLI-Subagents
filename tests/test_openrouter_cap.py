"""The soft weekly cap on an account's OpenRouter key: overridable, never touches running jobs."""

import json
import os
from datetime import datetime, timezone
from unittest.mock import patch

from test_spend import SpendHome
from cli_subagents import accounts, jobs, limits, openrouter, usage_view
from cli_subagents.config import Account, load_config, save_config
from cli_subagents.runner import Runner


class OpenRouterCapTests(SpendHome):
    def setUp(self):
        super().setUp()
        self.account.spend_cap_usd = None
        self.account.openrouter_weekly_cap_usd = 20
        save_config(self.config)
        self.account.home.mkdir(parents=True, exist_ok=True)
        (self.account.home / "settings.json").write_text(json.dumps({"env": {
            "ANTHROPIC_BASE_URL": "https://openrouter.ai/api", "ANTHROPIC_AUTH_TOKEN": "sk-or-test"}}), encoding="utf-8")
        self.calls = []

    def fake(self, usage):
        def fetch(key):
            self.calls.append(key)
            if isinstance(usage, Exception):
                raise usage
            return {"usage_weekly": usage}
        return patch.object(openrouter, "_fetch", fetch)

    def admit(self, **words):
        return limits.admit(self.config, "claude", account="paid", **words)

    def test_config_round_trip_and_validation(self):
        self.assertEqual(load_config().runtime("claude").find("paid").openrouter_weekly_cap_usd, 20)
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        self.assertIn("openrouter_weekly_cap_usd = 20", text)
        for bad in ("0", "-1", '"20"'):
            with self.subTest(value=bad):
                (self.home / "config.toml").write_text(
                    f'[[claude.accounts]]\nname = "paid"\nopenrouter_weekly_cap_usd = {bad}\n', encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "openrouter_weekly_cap_usd"):
                    load_config()
        (self.home / "config.toml").write_text(
            '[[codex.accounts]]\nname = "x"\nopenrouter_weekly_cap_usd = 20\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Claude accounts only"):
            load_config()

    def test_under_the_cap_starts(self):
        with self.fake(19.5):
            self.assertEqual(self.admit().account, "paid")
        self.assertEqual(self.calls, ["sk-or-test"])

    def test_runner_skips_an_account_admission_rejected_for_its_soft_cap(self):
        self.runtime.accounts.append(Account("other", self.root / "other", max_jobs=4))
        save_config(self.config)
        with self.fake(20):
            self.assertEqual(limits.admit(self.config, "claude").account, "other")
            job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), start=False)
            self.assertEqual(Runner(job["job_id"]).run(), 0)
        status = jobs.read_status(job["job_id"])
        self.assertEqual([item["account"] for item in status["attempts"]], ["other"])

    def test_execution_rechecks_the_soft_cap_and_override_still_allows_it(self):
        with self.fake(20):
            with self.assertRaisesRegex(limits.LimitError, "soft cap"):
                accounts.acquire(self.runtime, pinned="paid")
            with self.assertRaisesRegex(limits.LimitError, "soft cap"):
                accounts.acquire(self.runtime, pinned="paid", override="user asked for 6 agents")
            lease, _, _ = accounts.acquire(self.runtime, pinned="paid", override_spend="user approved the cost")
            self.assertIsNotNone(lease)
            lease.release()

    def test_at_the_cap_refuses_and_override_lets_one_through(self):
        with self.fake(20.0):
            with self.assertRaisesRegex(limits.LimitError, r"spent \$20.00 this week.*override_spend=<their words>"):
                self.admit()
            for words in ({"override": "6 agents, whatever they cost"}, {"override_model": "spending is fine"}):
                with self.subTest(words=words), self.assertRaisesRegex(limits.LimitError, "override_spend="):
                    self.admit(**words)
            self.assertEqual(self.admit(override_spend="user said it is fine this once").account, "paid")

    def test_unknown_spend_starts_with_a_warning(self):
        with self.fake(OSError("offline")):
            admission = self.admit()
        self.assertEqual(admission.account, "paid")
        self.assertTrue(any("without the soft cap check" in warning for warning in admission.warnings))

    def test_no_openrouter_settings_means_unknown_not_a_network_call(self):
        (self.account.home / "settings.json").write_text(json.dumps({"env": {}}), encoding="utf-8")
        with self.fake(99):
            self.assertEqual(self.admit().account, "paid")
        self.assertEqual(self.calls, [])

    def test_usage_is_cached_briefly(self):
        with self.fake(5):
            self.assertEqual(openrouter.weekly_usage(self.account, now=1000), 5)
            self.assertEqual(openrouter.weekly_usage(self.account, now=1000 + openrouter.CACHE_SECONDS - 1), 5)
            self.assertEqual(len(self.calls), 1)
            openrouter.weekly_usage(self.account, now=1000 + openrouter.CACHE_SECONDS)
            self.assertEqual(len(self.calls), 2)

    def test_cache_is_refreshed_when_the_api_key_changes(self):
        # ACCT-21: a cached figure for the old key must not be served for the new one.
        def fetch(key):
            self.calls.append(key)
            return {"usage_weekly": 5 if key == "sk-or-test" else 7}

        with patch.object(openrouter, "_fetch", fetch):
            self.assertEqual(openrouter.weekly_usage(self.account, now=1000), 5)
            self.assertEqual(openrouter.weekly_usage(self.account, now=1001), 5)
            (self.account.home / "settings.json").write_text(json.dumps({"env": {
                "ANTHROPIC_BASE_URL": "https://openrouter.ai/api", "ANTHROPIC_AUTH_TOKEN": "sk-or-other"}}), encoding="utf-8")
            self.assertEqual(openrouter.weekly_usage(self.account, now=1002), 7)
        self.assertEqual(self.calls, ["sk-or-test", "sk-or-other"])

    def test_legacy_cache_entry_without_fingerprint_is_accepted(self):
        # ACCT-21 migration: pre-fingerprint entries stay usable; fingerprinted
        # entries still miss when the key is gone or different.
        path = openrouter.state_dir() / "openrouter-usage.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"paid": {"at": 1000, "usage_weekly": 3.2}}), encoding="utf-8")
        with patch.object(openrouter, "api_key", return_value=None):
            self.assertEqual(openrouter.weekly_usage(self.account, now=1000), 3.2)
            fingerprinted = {"fingerprint": openrouter._fingerprint("sk-or-other"),
                             "at": 1000, "usage_weekly": 9.9}
            path.write_text(json.dumps({"paid": fingerprinted}), encoding="utf-8")
            self.assertIsNone(openrouter.weekly_usage(self.account, now=1000, cached_only=True))

    def test_month_and_week_share_one_read_and_keep_their_own_periods(self):
        sunday = datetime(2026, 12, 6, 23, 59, 50, tzinfo=timezone.utc).timestamp()
        with (patch.object(openrouter.time, "time", return_value=sunday) as clock,
              patch.object(openrouter, "_fetch", return_value={
                  "usage_weekly": 23, "usage_monthly": 51, "limit": 100, "limit_reset": "monthly",
              }) as fetch):
            self.assertEqual(openrouter.key_usage(self.account, refresh=True),
                             {"weekly": 23, "monthly": 51, "monthly_limit": 100})
            self.assertEqual(openrouter.weekly_usage(self.account, now=sunday), 23)
            self.assertEqual(fetch.call_count, 1)
            clock.return_value += 20
            self.assertEqual(openrouter.key_usage(self.account, refresh=False),
                             {"weekly": None, "monthly": 51, "monthly_limit": 100})
            openrouter.key_usage(self.account, refresh=True)
            self.assertEqual(fetch.call_count, 2)
            clock.return_value = datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp()
            self.assertEqual(openrouter.key_usage(self.account, refresh=False),
                             {"weekly": None, "monthly": None, "monthly_limit": 100})

    def test_manual_refresh_and_nonmonthly_limit(self):
        with patch.object(openrouter, "_fetch", side_effect=[
            {"usage_weekly": 20, "usage_monthly": 80, "limit": 25, "limit_reset": "weekly"},
            {"usage_weekly": 22, "usage_monthly": 82, "limit": 100, "limit_reset": "monthly"},
        ]) as fetch:
            first = usage_view.snapshot(self.config)["spend"]
            second = usage_view.snapshot(self.config, force=True)["spend"]
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual([(row["used_usd"], row["cap_usd"], row["over_cap"]) for row in first],
                         [(80, None, False), (20, 20, True)])
        self.assertEqual([(row["used_usd"], row["cap_usd"], row["over_cap"]) for row in second],
                         [(82, 100, False), (22, 20, True)])

    def test_a_finished_job_reports_openrouters_figure_not_claude_codes_estimate(self):
        from cli_subagents import jobs, tools
        from cli_subagents.runner import Runner

        with self.fake(2.72), patch.dict(os.environ, {"FAKE_CLAUDE_COST": "17.79"}):
            job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), account="paid",
                                  access="read", start=False)
            self.assertEqual(Runner(job["job_id"]).run(), 0)
            status = jobs.read_status(job["job_id"])
            report = tools.summarize(status)
        self.assertIsNone(status.get("cost_usd"))
        self.assertEqual(status["attempts"][0]["claude_code_estimate_usd"], 17.79)
        self.assertNotIn("cost_usd", report)
        self.assertIn("estimated $17.79", report["cost_note"])
        self.assertIn("$2.72 this week", report["cost_note"])

    def test_cost_note_uses_the_openrouter_attempts_account_after_failover(self):
        self.runtime.accounts.append(Account("other", self.root / "other"))
        save_config(self.config)
        job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), start=False)
        runner = Runner(job["job_id"])
        runner.attempts = [{"account": "paid", "claude_code_estimate_usd": 17.79},
                           {"account": "other", "cost_usd": 0.25}]
        with patch.object(openrouter, "weekly_usage", return_value=2.72) as usage:
            note = runner._openrouter_cost_note()
        self.assertEqual(usage.call_args.args[0].name, "paid")
        self.assertIn("paid", note)
        self.assertIn("$2.72 this week", note)

    def test_accounts_report_shows_the_keys_weekly_spend(self):
        from cli_subagents import tools

        with self.fake(2.72):
            report = tools.call("subagent_accounts", {"runtime": "claude"})
        entry = next(item for item in report["runtimes"][0]["accounts"] if item["name"] == "paid")
        self.assertEqual(entry["openrouter_key_week_usd"], 2.72)
        self.assertEqual(entry["openrouter_weekly_cap_usd"], 20)
        self.assertNotIn("spent_usd", entry)

    def test_room_line_shows_the_soft_cap(self):
        with self.fake(7.25):
            line = usage_view.room_line(self.config, ["claude"])
        self.assertIn("OpenRouter key $7.25 / $20.00 this week, soft cap", line)

    def test_non_openrouter_origin_never_exposes_credential(self):
        for bad_url in (
            "https://gateway.example/providers/openrouter.ai",
            "https://evil-openrouter.ai/api",
            "http://openrouter.ai/api",
            "https://openrouter.ai:8443/api",
            "https://user:pass@openrouter.ai/api",
        ):
            with self.subTest(url=bad_url):
                (self.account.home / "settings.json").write_text(
                    json.dumps({"env": {"ANTHROPIC_BASE_URL": bad_url, "ANTHROPIC_AUTH_TOKEN": "company-secret"}}),
                    encoding="utf-8",
                )
                self.assertIsNone(openrouter.api_key(self.account))
        # Valid https://openrouter.ai origin is accepted.
        (self.account.home / "settings.json").write_text(
            json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://openrouter.ai/api", "ANTHROPIC_AUTH_TOKEN": "sk-or-ok"}}),
            encoding="utf-8",
        )
        self.assertEqual(openrouter.api_key(self.account), "sk-or-ok")
        # Redirect handler must strip Authorization / reject cross-origin redirects.
        import urllib.request
        handler = openrouter._SameOriginRedirectHandler()
        req = urllib.request.Request(openrouter.KEY_URL, headers={"Authorization": "Bearer sk-or-ok"})
        with self.assertRaises(urllib.request.HTTPError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://attacker.example/steal")
