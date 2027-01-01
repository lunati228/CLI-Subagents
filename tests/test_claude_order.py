"""Claude's optional weekly reset order, from pick through admission to the leased account."""

import contextlib
import io
import json
import os
import time
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from cli_subagents import accounts, cli, desktop_seat, jobs, limits, tools, usage_view
from cli_subagents.config import load_config, save_config


class ClaudeOrder(TempHome):
    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.write_config(("team", "small"), extra='account_order = "first_reset"\ninclude_primary = true')
        self.path = self.home / "config.toml"
        with self.path.open("a", encoding="utf-8") as file:
            file.write('plan = "pro"\n')
        self.config = load_config()
        self.runtime = self.config.runtime("claude")
        self.pick_path = self.home / "pick.toml"
        self.pick_path.write_text("""
[groups]
home = ["~/projects"]
[tiers.high]
effort = "high"
[pools.claude]
runtime = "claude"
model = "claude-opus-5-6"
accounts = ["primary", "team", "small"]
account_order = "first_reset"
[order.home]
high = ["claude"]
""", encoding="utf-8")
        self.desktop = self.enterContext(patch.object(desktop_seat, "active_account", wraps=desktop_seat.active_account))

    def use(self, name, used, hours, *, age=1, window="seven_day"):
        accounts.update_usage("claude", name, observed_at=self.now - age, windows={
            window: {"utilization": used, "resets_at": self.now + hours * 3600}})

    def options(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["pick", "--tier", "high", "--group", "home", "--json"]), 0)
        return json.loads(out.getvalue())["options"]

    def ranked(self, **kwargs):
        return [account.name for account in accounts.ranked_accounts(self.runtime, now=self.now, **kwargs)[0]]

    def check_first(self, name):
        self.assertEqual(self.options()[0]["account"], name)
        self.assertEqual(limits.admit(self.config, "claude", now=self.now).account, name)
        lease, _, _ = accounts.acquire(self.runtime)
        try:
            self.assertEqual(lease.account.name, name)
        finally:
            if lease:
                lease.release()

    def test_cli_and_mcp_lease_the_earlier_pro_week_despite_less_room(self):
        self.use("primary", .05, 96)
        self.use("team", .21, 48)
        self.use("small", .83, 12)
        self.check_first("small")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["start", "test", "--runtime", "claude", "--access", "read",
                                       "--cwd", str(self.project)]), 0)
        first = json.loads(out.getvalue())["job_id"]
        self.assert_worker(first, "small")
        self.use("team", .68, 6, age=0)
        self.check_first("team")
        request = dict(runtime="claude", cwd=str(self.project), prompt="test", access="read")
        self.assert_worker(tools.call("subagent_start", request)["job_id"], "team")
        self.assert_worker(tools.call("subagent_resume", {"job_id": first})["new_job"]["job_id"], "small")

    def assert_worker(self, job_id, name):
        status = jobs.wait_for(job_id, 30)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual([attempt["account"] for attempt in status["attempts"]], [name])

    def test_band_signal_demotes_the_same_seat_in_a_real_runner(self):
        for name in ("team", "small"):
            home = self.runtime.find(name).home
            home.mkdir(parents=True)
            data = {"oauthAccount": {"accountUuid": "shared", "organizationUuid": name}}
            (home / ".claude.json").write_text(json.dumps(data), encoding="utf-8")
        self.use("primary", .01, 100)
        self.use("team", .45, 50)
        self.use("small", .75, 12)
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DESKTOP_POLL": "1", "CLAUDE_CODE_ACCOUNT_UUID": "shared",
                                     "CLAUDE_CODE_ORGANIZATION_UUID": "small"}):
            desktop_seat.observe()
        self.check_first("team")
        request = dict(runtime="claude", cwd=str(self.project), prompt="test", access="read")
        self.assert_worker(tools.call("subagent_start", request)["job_id"], "team")
        with patch.dict(os.environ, {"CLAUDECODE": "1", "CLAUDE_CODE_ACCOUNT_UUID": "shared",
                                     "CLAUDE_CODE_ORGANIZATION_UUID": "small"}):
            with self.assertRaisesRegex(tools.ToolError, "same account"):
                tools.call("subagent_start", {**request, "account": "small"})

    def test_unpinned_claude_start_skips_the_caller_and_an_incompatible_seat(self):
        for account in self.runtime.worker_accounts():
            account.home.mkdir(parents=True, exist_ok=True)
            data = {"oauthAccount": {"accountUuid": "shared", "organizationUuid": account.name}}
            (account.home / ".claude.json").write_text(json.dumps(data), encoding="utf-8")
        self.runtime.find("team").models = ["claude-haiku-5-5"]
        save_config(self.config)
        self.use("primary", .08, 100)
        self.use("team", .45, 50)
        self.use("small", .75, 12)
        with patch.dict(os.environ, {"CLAUDECODE": "1", "CLAUDE_CODE_ACCOUNT_UUID": "shared",
                                     "CLAUDE_CODE_ORGANIZATION_UUID": "small"}):
            self.assertEqual([(o["account"], o["how"]) for o in self.options()],
                             [("small", "native"), ("primary", "csa run")])
            request = dict(runtime="claude", cwd=str(self.project), prompt="test", access="read",
                           model="claude-opus-5-6", effort="high", strict_pins=True)
            job = tools.call("subagent_start", request)["job_id"]
            self.assert_worker(job, "primary")
            self.assertEqual(jobs.read_spec(job).excluded_accounts, ["small"])
            self.assertEqual(jobs.wait_for(job, 5)["model_check"], "match")

    def test_alias_and_duplicate_describe_one_pro_seat(self):
        self.runtime.find("small").aliases = ["former"]
        save_config(self.config)
        text = self.pick_path.read_text(encoding="utf-8")
        self.pick_path.write_text(text.replace('"small"]', '"former", "small"]'), encoding="utf-8")
        self.use("small", .75, 12)
        self.use("primary", .01, 100)
        self.use("team", .45, 50)
        self.assertEqual([opt["account"] for opt in self.options()], ["small", "team", "primary"])
        self.assertEqual(self.ranked(pinned="former"), ["small"])

    def test_refresh_during_admission_is_current(self):
        self.use("primary", .01, 100)
        self.use("team", .45, 50)

        def refresh(config):
            self.now += 2
            now = time.time()
            accounts.update_usage("claude", "small", observed_at=now, windows={
                "seven_day": {"utilization": .75, "resets_at": now + 3600}})

        with patch.object(time, "time", lambda: self.now), patch.object(usage_view, "refresh_claude", refresh):
            self.assertEqual(limits.admit(self.config, "claude").account, "small")

    def test_desktop_switch_and_five_hour_low_water_mark(self):
        self.use("primary", .3, 80)
        self.use("team", .5, 24)
        self.use("small", .7, 12)
        self.desktop.return_value = "small"
        self.check_first("team")
        self.desktop.return_value = "team"
        self.check_first("small")
        self.use("small", .90, 2, window="five_hour", age=0)
        self.check_first("primary")
        self.use("primary", .93, 2, window="five_hour", age=0)
        self.check_first("team")

    def test_implicit_pool_shows_room_on_the_account_that_will_run(self):
        text = self.pick_path.read_text(encoding="utf-8")
        self.pick_path.write_text(text.replace('accounts = ["primary", "team", "small"]', ''), encoding="utf-8")
        self.use("primary", .15, 80)
        self.use("team", .45, 50)
        self.use("small", .6, 12)
        self.desktop.return_value = "small"
        option, = self.options()
        self.assertIsNone(option["account"])
        self.assertEqual(option["room"]["left_percent"], 55)

    def test_equal_clock_tick_still_counts_as_a_measured_week(self):
        self.use("team", .1, 120)
        with patch.object(time, "time", lambda: self.now):
            self.use("small", .75, 12, age=0)
        data = accounts.load_usage("claude")["small"]
        self.assertNotEqual(data["observed_at"], data["updated"])
        self.check_first("small")

    def test_partial_refresh_does_not_make_an_old_week_fresh(self):
        self.use("primary", .06, 3, age=3600)
        self.use("primary", .15, 2, window="five_hour")
        self.use("team", .09, -1)
        self.use("small", .76, 80)
        self.check_first("small")

    def test_no_reset_preference_from_incomplete_or_invalid_observations(self):
        self.use("small", .7, 24)
        for override in ({"observed_at": None}, {"observed_at": self.now + 1},
                         {"observed_at": self.now - 1801}, {"observed_at": self.now, "updated": self.now},
                         {"resets_at": self.now}, {"resets_at": None}, {"resets_at": float("nan")},
                         {"utilization": -.01}, {"utilization": False}, {"utilization": None}):
            with self.subTest(override=override):
                data = accounts.load_usage("claude")
                data["team"] = {"observed_at": override.get("observed_at", self.now),
                                "updated": override.get("updated"), "windows": {"seven_day": {
                                    "utilization": override.get("utilization", .2),
                                    "resets_at": override.get("resets_at", self.now + 15)}}}
                with patch.object(accounts, "load_usage", return_value=data):
                    self.assertEqual(self.ranked()[0], "small")

    def test_continuations_pins_and_fallback_still_win_over_reset_order(self):
        self.use("primary", .1, 120)
        self.use("team", .7, 48)
        self.use("small", .3, 3)
        self.runtime.find("small").fallback = True
        save_config(self.config)
        self.check_first("team")
        self.assertEqual(self.ranked(pinned="small"), ["small"])
        self.assertEqual(self.ranked(prefer="primary")[0], "primary")
        self.assertEqual(limits.admit(self.config, "claude", continuation="prior").account, "primary")
        self.assertEqual(self.ranked(exclude={"team", "primary"}), ["small"])
        accounts.set_cooldown("claude", "team", self.now + 300, "limited")
        self.check_first("primary")

    def test_account_restrictions_and_paid_positions_are_preserved(self):
        self.use("primary", .01, 100)
        self.use("team", .45, 1)
        self.use("small", .72, 12)
        team = self.runtime.find("team")
        for kind in ("api", "openrouter"):
            team.kind = kind
            self.assertEqual(self.ranked(), ["small", "team", "primary"])
        team.kind = "subscription"
        team.explicit_only = True
        self.assertEqual(self.ranked(), ["small", "primary"])
        self.assertEqual(self.ranked(pinned="team"), ["team"])
        team.enabled = False
        self.assertEqual(self.ranked(pinned="team"), [])
        self.use("small", .97, 3, window="five_hour", age=0)
        self.assertEqual(limits.admit(self.config, "claude").account, "primary")

    def test_strict_high_prefers_later_eligible_week_over_medium(self):
        self.runtime.find("small").max_effort = "medium"
        save_config(self.config)
        self.use("primary", .08, 100)
        self.use("team", .45, 50)
        self.use("small", .75, 12)
        self.assertEqual(self.options()[0]["account"], "team")
        self.assertEqual(limits.admit(self.config, "claude", effort="high").account, "team")
        request = dict(runtime="claude", cwd=str(self.project), prompt="test", access="read",
                       model="claude-opus-5-6", effort="high", strict_pins=True)
        job = tools.call("subagent_start", request)["job_id"]
        self.assert_worker(job, "team")
        self.assertEqual(jobs.wait_for(job, 5)["attempts"][0]["effective_effort"], "high")
        with self.assertRaisesRegex(tools.ToolError, "pinned"):
            tools.call("subagent_start", {**request, "account": "small"})

    def test_busy_pro_stays_at_one_worker_and_the_next_unpinned_job_moves(self):
        self.runtime.find("small").max_jobs = 1
        save_config(self.config)
        self.use("primary", .08, 100)
        self.use("team", .45, 50)
        self.use("small", .75, 12)
        request = dict(runtime="claude", cwd=str(self.project), prompt="test", access="read")
        with patch.dict(os.environ, {"FAKE_CLAUDE_SCENARIO": "slow"}):
            first = tools.call("subagent_start", request)["job_id"]
        try:
            deadline = time.monotonic() + 30
            while jobs.read_status(first)["state"] in ("starting", "queued") and time.monotonic() < deadline:
                jobs.wait_for(first, .25)
            running = jobs.read_status(first)
            self.assertEqual((running["state"], running["account"]), ("running", "small"))
            self.assertEqual(self.options()[0]["account"], "team")
            self.assertEqual(limits.admit(self.config, "claude").account, "team")
            with self.assertRaisesRegex(tools.ToolError, "limit|running|busy"):
                tools.call("subagent_start", {**request, "account": "small", "strict_pins": True})
            self.assert_worker(tools.call("subagent_start", request)["job_id"], "team")
            self.assertEqual(jobs.read_status(first)["state"], "running")
        finally:
            jobs.cancel(first)

    def test_opt_in_and_round_trip(self):
        save_config(self.config)
        self.assertEqual(load_config().runtime("claude").account_order, "first_reset")
        self.write_config()
        self.use("a1", .08, 100)
        self.use("a2", .7, 12)
        self.assertEqual(limits.admit(load_config(), "claude").account, "a1")
        self.desktop.assert_not_called()
        self.write_config(extra='account_order = "first_rest"')
        with self.assertRaisesRegex(ValueError, "account_order"):
            load_config()

    @prop(cases=60)
    def test_reset_order_only_reorders_eligible_subscriptions(self, g):
        names = ["primary", "team", "small"]
        active = self.desktop.return_value = g.choice([None, *names])
        excluded = {g.choice(names)} if g.boolean() else set()
        hours = dict(zip(names, g.shuffled([6, 48, 96])))
        readings = {name: {"observed_at": self.now - 10, "windows": {"seven_day": {
            "utilization": g.integer(0, 89) / 100, "resets_at": self.now + hours[name] * 3600}}}
            for name in names}
        with patch.object(accounts, "load_usage", return_value=readings):
            expected = sorted(set(names) - excluded, key=lambda name: (name == active, hours[name]))
            self.assertEqual(self.ranked(exclude=excluded), expected)
