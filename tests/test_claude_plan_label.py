"""Stale userRateLimitTier must not mask a Team seat's plan label."""

import json

from helpers import TempHome

from cli_subagents import plans


class ClaudePlanLabelTests(TempHome):
    def write_account(self, account):
        (self.primary / ".claude.json").write_text(
            json.dumps({"oauthAccount": account}), encoding="utf-8"
        )

    def test_team_seat_with_stale_personal_tier_returns_team(self):
        self.write_account({
            "userRateLimitTier": "default_claude_max_5x",
            "organizationRateLimitTier": "default_raven",
            "organizationType": "claude_team",
            "seatTier": "team_tier_1",
        })
        self.assertEqual(plans.detect_claude_plan(self.primary), "team")

    def test_personal_max_tier_returns_max_5x(self):
        self.write_account({
            "userRateLimitTier": "default_claude_max_5x",
            "organizationRateLimitTier": "default_claude_max_5x",
        })
        self.assertEqual(plans.detect_claude_plan(self.primary), "max-5x")

    def test_organization_team_tier_beats_stale_user_tier(self):
        self.write_account({
            "userRateLimitTier": "default_claude_max_5x",
            "organizationRateLimitTier": "default_claude_team",
        })
        self.assertEqual(plans.detect_claude_plan(self.primary), "team")

    def test_known_subscription_type_beats_stale_user_tier(self):
        self.write_account({
            "userRateLimitTier": "default_claude_max_5x",
            "subscriptionType": "team",
        })
        self.assertEqual(plans.detect_claude_plan(self.primary), "team")
