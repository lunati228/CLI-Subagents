import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, tools, usage_view
from cli_subagents.config import Account, QuotaPool, load_config, save_config

NOW = 1797000000  # ~27 h before the Opus pool cooldown below ends
OPUS_UNTIL = 1797097232  # 2026-12-12 18:40 UTC
OLD = NOW - 12 * 86400  # primary's last successful observation / check


def agy_groups(gemini_used: float) -> dict:
    """Snapshot-shaped antigravity groups: Gemini has room, Claude/GPT is spent."""
    return {
        "Gemini Models": {"seven_day": {"utilization": gemini_used, "resets_at": NOW + 4 * 86400}},
        "Claude and GPT models": {"seven_day": {"utilization": 1.0, "resets_at": NOW + 2 * 86400}},
    }


class RenderTests(unittest.TestCase):
    def test_a_claude_usage_row_prints_when_it_was_observed(self):
        snapshot = {
            "generated_at": 1_765_000_000,
            "accounts": [{
                "runtime": "claude", "account": "primary", "plan": "max", "state": "ready",
                "running_jobs": 0, "max_jobs": 4, "cooldown_until": None, "check_failed": False,
                "updated_at": 1_765_000_000, "source": "claude /usage", "windows": [],
            }],
            "spend": [],
        }
        text = usage_view.render(snapshot)
        self.assertIn("observed 2025-12-06T05:46:40+00:00", text)


class AntigravitySnapshotTests(TempHome):
    """Both accounts have Gemini quota; only the opus pool is cooling down."""

    def configure_agy(self):
        config = load_config()
        item = config.runtime("antigravity")
        item.primary = self.root / "agy-primary"
        item.accounts = [Account("gemini-2", self.root / "homes" / "gemini-2")]
        item.include_primary = True
        item.pools = [QuotaPool("opus", ["claude-opus-*"]), QuotaPool("neon", ["gemini-4-neon-*"]),
                      QuotaPool("hydrogen", ["gemini-4-hydrogen-*"]), QuotaPool("flash", ["gemini-4-flash-*"])]
        save_config(config)
        accounts.update_usage("antigravity", "primary", groups=agy_groups(0.237),
                              observed_at=OLD, checked_at=OLD, check_failed=True,
                              check_error="sign-in required")
        accounts.update_usage("antigravity", "gemini-2", groups=agy_groups(0.025),
                              observed_at=NOW, checked_at=NOW, check_failed=False)
        accounts.set_pool_cooldown("antigravity", "primary", "opus", OPUS_UNTIL, "quota")
        accounts.set_pool_cooldown("antigravity", "gemini-2", "opus", OPUS_UNTIL + 0.866, "quota")
        return load_config()

    def snapshot_rows(self, config):
        with patch.object(usage_view, "refresh_antigravity", lambda *args, **kwargs: None), \
                patch.object(usage_view.time, "time", return_value=NOW):
            return {row["account"]: row for row in usage_view.snapshot(config, refresh=False)["accounts"]
                    if row["runtime"] == "antigravity"}

    def test_pool_cooldown_is_not_an_account_cooldown(self):
        rows = self.snapshot_rows(self.configure_agy())
        primary = rows["primary"]
        self.assertEqual(primary["state"], "ok")
        self.assertIsNone(primary["cooldown_until"])
        self.assertEqual(primary["pool_cooldowns"], {"opus": OPUS_UNTIL})
        self.assertEqual(rows["gemini-2"]["pool_cooldowns"], {"opus": OPUS_UNTIL})

        text = usage_view.render({"generated_at": NOW, "accounts": list(rows.values()), "spend": []})
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(OPUS_UNTIL))
        self.assertIn(f"Opus cooling down until {when}", text)
        self.assertNotIn("cooldown until", text)
        self.assertIn("Gemini Models week  76.3% left", text)

    def test_check_failed_figures_are_labelled_stale_with_when(self):
        rows = self.snapshot_rows(self.configure_agy())
        primary = rows["primary"]
        self.assertTrue(primary["check_failed"])
        self.assertEqual(primary["checked_at"], OLD)
        self.assertTrue(primary["usage_stale"])

        text = usage_view.render({"generated_at": NOW, "accounts": [primary], "spend": []})
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(OLD))
        self.assertIn("usage check failed", text)
        self.assertIn(f"figures stale since {when}", text)
        self.assertIn("76.3% left", text)
        self.assertIn("(stale)", text)

    def test_room_headline_follows_the_requested_model_group(self):
        config = self.configure_agy()

        def section(line):
            return line.split("Antigravity ", 1)[1].split(" · ")[0]

        opus = usage_view.room_line(config, ["antigravity"], NOW, model="claude-opus-4-7")
        self.assertTrue(section(opus).startswith("primary 0% left (Claude and GPT models week"), section(opus))
        self.assertIn("Gemini Models week 76% left", opus)
        self.assertIn("Opus: 0 running, cooling down until", opus)

        neon = usage_view.room_line(config, ["antigravity"], NOW, model="gemini-4-neon-high")
        self.assertTrue(section(neon).startswith("primary 76% left (Gemini Models week"), section(neon))
        self.assertIn("Claude and GPT models week 0% left", neon)

        unnamed = usage_view.room_line(config, ["antigravity"], NOW)
        self.assertTrue(section(unnamed).startswith("primary 76% left (Gemini Models week"), section(unnamed))
        self.assertIn("Claude and GPT models week 0% left", unnamed)

    def test_all_runtimes_room_foreign_model_does_not_steer_antigravity(self):
        config = self.configure_agy()

        def section(line):
            return line.split("Antigravity ", 1)[1].split(" · ")[0]

        plain = usage_view.room_line(config, None, NOW)
        self.assertTrue(section(plain).startswith("primary 76% left (Gemini Models week"), section(plain))
        # A model from another runtime's job must not steer the Antigravity section.
        self.assertEqual(usage_view.room_line(config, None, NOW, model="gpt-5-codex"), plain)
        steered = usage_view.room_line(config, None, NOW, model="claude-opus-4-7",
                                       model_runtime="antigravity")
        self.assertTrue(section(steered).startswith("primary 0% left (Claude and GPT models week"),
                        section(steered))

    def test_unknown_model_prefix_on_antigravity_leads_with_gemini(self):
        config = self.configure_agy()
        line = usage_view.room_line(config, ["antigravity"], NOW, model="some-unknown-model")
        self.assertIn("primary 76% left (Gemini Models week", line)
        self.assertLess(line.index("primary 76% left"), line.index("Claude and GPT models week 0% left"))

    def test_non_antigravity_room_ignores_an_antigravity_model(self):
        config = self.configure_agy()
        codex = config.runtime("codex")
        codex.max_jobs_by_room = [[75, 4], [50, 3], [25, 2], [5, 1], [0, 0]]
        codex.default_model = "gpt-5-codex"
        codex.primary_models = ["gpt-5-codex"]
        save_config(config)
        accounts.update_usage("codex", "primary",
                              windows={"five_hour": {"utilization": 0.72, "resets_at": NOW + 1000}},
                              observed_at=NOW)
        plain = usage_view.room_line(load_config(), ["codex"], NOW)
        self.assertIn("28% left (5h", plain)
        self.assertIn("2 jobs at a time (max_jobs_by_room, 28% left", plain)
        self.assertEqual(usage_view.room_line(load_config(), ["codex"], NOW, model="claude-opus-4-7"), plain)

    def test_room_labels_failed_checks(self):
        line = usage_view.room_line(self.configure_agy(), ["antigravity"], NOW)
        self.assertIn("check failed", line)
        self.assertIn("stale", line)

    def test_account_report_surfaces_freshness_and_pool_cooldown(self):
        self.configure_agy()
        with patch.object(usage_view, "refresh_antigravity", lambda *args, **kwargs: None), \
                patch.object(tools.time, "time", return_value=NOW):
            report = tools.account_report("antigravity")
        entry = next(item for item in report["accounts"] if item["name"] == "primary")
        self.assertTrue(entry["check_failed"])
        self.assertTrue(entry["usage_stale"])
        self.assertEqual(entry["usage_checked_at"], OLD)
        self.assertEqual(entry["usage_observed_at"], OLD)
        pools = {pool["name"]: pool for pool in entry["pools"]}
        self.assertEqual(pools["opus"]["cooldown_until"], OPUS_UNTIL)


if __name__ == "__main__":
    unittest.main()
