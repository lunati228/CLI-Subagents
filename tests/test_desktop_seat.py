"""Claude Desktop seat observations are short lived and never used as authorization."""

import json
import os
import time
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import desktop_seat
from cli_subagents.config import load_config
from cli_subagents.fsutil import write_json


class DesktopSeatTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config(accounts=("one", "two", "three"), failover="off")
        self.runtime = load_config().runtime("claude")
        self.path = self.home / "state" / "claude-desktop.json"
        for seat, user, org in (("one", "shared", "team"), ("two", "shared", "personal"), ("three", "other", "team")):
            self.identity(seat, user, org)
        os.environ.update(CLAUDE_CODE_ACCOUNT_UUID="SHARED", CLAUDE_CODE_ORGANIZATION_UUID="PERSONAL",
                          CLI_SUBAGENTS_DESKTOP_POLL="1")

    def identity(self, seat, user, org):
        write_json(self.runtime.find(seat).home / ".claude.json",
                   {"oauthAccount": {"accountUuid": user, "organizationUuid": org}})

    def test_exact_workspace_and_login_change(self):
        self.assertIsNone(desktop_seat.active_account(self.runtime))
        desktop_seat.observe()
        self.assertEqual(desktop_seat.active_account(self.runtime), "two")
        self.assertNotIn("personal", self.path.read_text().lower())
        self.assertNotIn("shared", self.path.read_text().lower())
        os.environ["CLAUDE_CODE_ORGANIZATION_UUID"] = "team"
        os.environ["CLAUDE_CODE_HOST_SESSION_ID"] = "desktop"
        self.assertEqual(desktop_seat.active_account(self.runtime), "one")
        desktop_seat.observe()
        del os.environ["CLAUDE_CODE_HOST_SESSION_ID"]
        self.assertEqual(desktop_seat.active_account(self.runtime), "one")
        self.identity("one", "different", "team")
        self.assertIsNone(desktop_seat.active_account(self.runtime))

    def test_missing_ambiguous_disabled_and_expired(self):
        desktop_seat.observe()
        self.identity("three", "shared", "personal")
        self.assertIsNone(desktop_seat.active_account(self.runtime))
        self.runtime.find("three").enabled = False
        self.assertEqual(desktop_seat.active_account(self.runtime), "two")
        data = json.loads(self.path.read_text())
        for stamp in (time.time() - 181, time.time() + 60, True, None, "1", 10 ** 400):
            write_json(self.path, {**data, "at": stamp})
            self.assertIsNone(desktop_seat.active_account(self.runtime))
        self.path.write_text("{", encoding="utf-8")
        self.assertIsNone(desktop_seat.active_account(self.runtime))
        os.environ.pop("CLAUDE_CODE_ORGANIZATION_UUID")
        desktop_seat.observe()
        self.assertIsNone(desktop_seat.active_account(self.runtime))

    def test_only_desktop_main_session_publishes(self):
        for env in ({"CLI_SUBAGENTS_DESKTOP_POLL": ""}, {"CLI_SUBAGENTS_JOB_ID": "child"},
                    {"CLI_SUBAGENTS_DEPTH": "1"}):
            with patch.dict(os.environ, env):
                desktop_seat.observe()
                self.assertFalse(self.path.exists())
        with patch.object(desktop_seat, "write_json", side_effect=PermissionError):
            desktop_seat.observe()
        self.assertFalse(self.path.exists())

    def test_scoped_cli_poll_and_default_opt_out(self):
        from cli_subagents import cli

        with patch.object(cli, "_print"):
            cli.main(["jobs", "--json", "--all", "--session", "sample"])
            self.assertFalse(self.path.exists())
            self.write_config(accounts=("one", "two", "three"), extra='account_order = "first_reset"')
            cli.main(["jobs", "--json", "--all"])
            self.assertFalse(self.path.exists())
            cli.main(["jobs", "--json", "--all", "--session", "sample"])
        self.assertEqual(desktop_seat.active_account(self.runtime), "two")

    def test_explicit_primary_matches_even_outside_unpinned_workers(self):
        self.runtime.include_primary = False
        self.identity("primary", "desktop", "team")
        os.environ.update(CLAUDE_CODE_ACCOUNT_UUID="desktop", CLAUDE_CODE_ORGANIZATION_UUID="team")
        desktop_seat.observe()
        self.assertNotIn("primary", [a.name for a in self.runtime.worker_accounts()])
        self.assertEqual(desktop_seat.active_account(self.runtime), "primary")
