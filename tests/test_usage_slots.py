"""Display subscription slots held by workers without a local job record."""

from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, usage_view
from cli_subagents.config import load_config


class UsageSlots(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config(accounts=("fixture",), extra="max_jobs_per_account = 3")
        self.config = load_config()
        self.runtime = self.config.runtime("claude")
        self.seat = self.runtime.find("fixture")

    def read_slot_count(self):
        rows = usage_view.snapshot(self.config, refresh=False)["accounts"]
        return next(r for r in rows if r["runtime"] == "claude" and r["account"] == "fixture")

    def test_remote_and_local_slots_overlap(self):
        self.assertEqual(self.read_slot_count()["running_jobs"], 0)
        local = accounts.try_lease(self.runtime, self.seat)
        self.addCleanup(local.release)
        with patch("cli_subagents.limits.count_active") as counts:
            counts.return_value.on_account.return_value = 1
            self.assertEqual(self.read_slot_count()["running_jobs"], 1)
            remote = accounts.try_lease(self.runtime, self.seat)
            self.addCleanup(remote.release)
            self.assertEqual(self.read_slot_count()["running_jobs"], 2)
            third = accounts.try_lease(self.runtime, self.seat)
            try:
                row = self.read_slot_count()
                self.assertEqual((row["running_jobs"], row["state"]), (3, "full"))
                self.assertIsNone(accounts.try_lease(self.runtime, self.seat))
            finally:
                third.release()
            self.assertEqual(self.read_slot_count()["running_jobs"], 2)

    def test_without_slot_access(self):
        with patch.object(accounts, "busy_slots", side_effect=PermissionError):
            self.assertEqual(self.read_slot_count()["running_jobs"], 0)

    def test_cache_only_miss_skips_maintenance(self):
        with patch.object(usage_view, "snapshot", side_effect=AssertionError):
            self.assertIsNone(usage_view.cached_snapshot())
        self.assertFalse((self.home / "state" / "usage-snapshot.json").exists())
