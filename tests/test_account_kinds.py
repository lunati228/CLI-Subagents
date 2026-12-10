"""Accounts describe themselves in config (kind, label, section); no account name is special."""

import json
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import accounts, claude_usage, usage_view
from cli_subagents.config import (
    DEFAULT_REVIEWERS, Account, RuntimeConfig, account_kind, load_config, save_config,
)
from cli_subagents.job_cost import JobCost


def _settings(home, **settings):
    home.mkdir(parents=True, exist_ok=True)
    (home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")


def _oauth(home):
    home.mkdir(parents=True, exist_ok=True)
    (home / ".claude.json").write_text(json.dumps({"oauthAccount": {"userRateLimitTier": "default_claude_pro"}}),
                                       encoding="utf-8")


class AccountKindTests(TempHome):
    def account(self, name, **fields):
        return Account(name, self.root / "homes" / name, **fields)

    def test_config_reads_and_writes_kind_label_and_section(self):
        self.write_config(accounts=())
        path = self.home / "config.toml"
        path.write_text(path.read_text(encoding="utf-8") + "\n".join([
            "[[claude.accounts]]", 'name = "router"', 'kind = "openrouter"', 'label = "Router key"',
            'section = "My OpenRouter key"', "",
        ]), encoding="utf-8")
        router = load_config().runtime("claude").find("router")
        self.assertEqual((router.kind, router.label, router.section), ("openrouter", "Router key", "My OpenRouter key"))
        config = load_config()
        save_config(config)
        again = load_config().runtime("claude").find("router")
        self.assertEqual((again.kind, again.label, again.section), ("openrouter", "Router key", "My OpenRouter key"))

    def test_config_refuses_an_unknown_kind(self):
        self.write_config(accounts=())
        path = self.home / "config.toml"
        path.write_text(path.read_text(encoding="utf-8") + '[[claude.accounts]]\nname = "x"\nkind = "bank"\n',
                        encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "kind"):
            load_config()

    def test_kind_is_detected_from_the_account_settings_when_not_set(self):
        router, keyed, helper, seat = (self.account(n) for n in ("a", "b", "c", "d"))
        _settings(router.home, env={"ANTHROPIC_BASE_URL": "https://openrouter.ai/api", "ANTHROPIC_AUTH_TOKEN": "t"})
        _settings(keyed.home, env={"ANTHROPIC_API_KEY": "k"})
        _settings(helper.home, apiKeyHelper="echo k")
        self.assertEqual([account_kind(a) for a in (router, keyed, helper, seat)],
                         ["openrouter", "api", "api", "subscription"])
        seat.kind = "api"
        self.assertEqual(account_kind(seat), "api")

    def test_names_alone_decide_nothing(self):
        # An account named like an API account but signed in to a subscription is a subscription.
        named = self.account("api-key")
        _oauth(named.home)
        self.assertTrue(claude_usage.is_subscription(named))
        keyed = self.account("my-key", kind="api")
        _oauth(keyed.home)
        self.assertFalse(claude_usage.is_subscription(keyed))

    def test_caller_matching_skips_api_kinds_by_kind_not_by_name(self):
        runtime = RuntimeConfig("claude", self.primary)
        same = [Account("deepseek", self.primary), Account("router", self.primary, kind="openrouter")]
        with (patch.object(accounts, "default_primary", return_value=self.primary),
              patch.object(accounts, "claude_caller_id", return_value=None),
              patch.object(accounts, "claude_account_id", return_value=None)):
            self.assertEqual(accounts.caller_accounts(runtime, same), {"deepseek"})

    def test_job_cost_prices_openrouter_accounts_as_billed_whatever_their_name(self):
        runtime = RuntimeConfig("claude", self.primary, accounts=[
            Account("router", self.root / "homes" / "router", kind="openrouter"),
            Account("key", self.root / "homes" / "key", kind="api"),
            Account("deepseek", self.root / "homes" / "deepseek", kind="subscription"),
        ])
        usage = {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 4000,
                 "cache_creation_input_tokens": 2000}
        result = {"type": "result", "usage": usage, "total_cost_usd": 0.14}

        def cost(account, model):
            job = JobCost("claude", account, model, {}, {}, runtime)
            job.observe(result)
            return job.finish()

        router = cost("router", "deepseek/deepseek-v4.1-flash-1017")
        self.assertEqual(router["kind"], "billed")
        self.assertAlmostEqual(router["usd"], 0.00036456)
        self.assertEqual(cost("key", "claude-sonnet-5-5")["kind"], "billed")
        self.assertEqual(cost("deepseek", "claude-sonnet-5-5")["kind"], "api_estimate")

    def test_feed_uses_config_label_kind_and_section(self):
        self.write_config(accounts=())
        path = self.home / "config.toml"
        path.write_text(path.read_text(encoding="utf-8") + "\n".join([
            "[[claude.accounts]]", 'name = "router"', 'kind = "openrouter"', 'section = "Router (OpenRouter)"', "",
            "[codex]", "[[codex.accounts]]", 'name = "spare"', 'label = "spare · Luna"', "",
        ]), encoding="utf-8")
        account = load_config().runtime("claude").find("router")
        row = usage_view._spend_row(account, "month", 1.0, 100.0, source="openrouter")
        self.assertEqual((row["label"], row["section"]), ("Router (OpenRouter) · this month", "Router (OpenRouter)"))
        local = usage_view._spend_row(account, "week", 1.0, 2.0)
        self.assertEqual(local["label"], "router · this week")
        self.assertNotIn("section", local)
        with (patch.object(usage_view, "refresh_antigravity"), patch.object(usage_view, "refresh_codex"),
              patch.object(claude_usage, "observations", return_value={})):
            rows = {(r["runtime"], r["account"]): r for r in usage_view.snapshot(load_config(), refresh=False)["accounts"]}
        self.assertEqual(rows["codex", "spare"]["label"], "spare · Luna")
        self.assertEqual(rows["claude", "router"]["kind"], "openrouter")

    def test_default_review_chain_names_no_personal_account(self):
        self.assertTrue(all(entry.account in (None, "primary") for entry in DEFAULT_REVIEWERS))
