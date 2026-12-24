"""Account aliases: after a rename, everything stored under the old name still counts for the account."""

import contextlib
import io
import json
import os
import shutil
import time
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import accounts, cli, jobs, limits, openrouter, peek, quota, spend, tools, usage_view
from cli_subagents.config import load_config, save_config
from cli_subagents.fsutil import process_start_time, read_json, write_json


class AliasHome(TempHome):
    def configure(self, main="", extra='name = "work"', runtime=""):
        """`main`: lines for the main login. `extra`: the name lines of the one extra account."""

        (self.home / "config.toml").write_text("\n".join([
            "[claude]", f"primary = {json.dumps(str(self.primary))}", 'failover = "on-limit"', main, runtime,
            "[[claude.pools]]", 'name = "opus"', 'models = ["claude-opus-*"]', "weekly_jobs = 5",
            "[[claude.accounts]]", extra, f"home = {json.dumps(str(self.root / 'homes' / 'work'))}",
            "spend_cap_usd = 10", "",
        ]), encoding="utf-8")
        return load_config().runtime("claude")

    def renamed(self):
        return self.configure('primary_name = "main-seat"', 'name = "office"\naliases = ["work"]')

    def undone(self):
        return self.configure('primary_aliases = ["main-seat"]', 'name = "work"\naliases = ["office"]')

    def old_job(self, account, *, state="running", cost=None, session=None):
        """A job as an earlier csa left it, on `account`."""

        job, now = jobs.new_job_id(), time.time()
        folder = jobs.job_dir(job)
        folder.mkdir(parents=True)
        write_json(folder / "spec.json", {
            "job_id": job, "runtime": "claude", "account": account, "model": "claude-opus-5-6", "prompt": "go",
            "cwd": str(self.project), "access": "edit"})
        write_json(folder / "status.json", {
            "job_id": job, "runtime": "claude", "account": account, "assigned_account": account, "state": state,
            "cwd": str(self.project), "session_id": session, "pool": "opus", "created_at": now, "started_at": now,
            "outcome": None if state == "running" else "failed", "updated_at": now,
            "runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid()),
            "attempts": [{"account": account, "started_at": now, "ended_at": None if state == "running" else now,
                          "outcome": None if state == "running" else "failed", "session_id": session, "cost_usd": cost,
                          "before_start": False, "pool": "opus"}]})
        return job


class ConfigTests(AliasHome):
    def test_every_name_finds_the_account_and_the_config_round_trips(self):
        config = self.renamed()
        self.assertEqual(config.find("work").name, "office")
        self.assertEqual(config.find("office").aliases, ["work"])
        for name in ("primary", "main-seat"):
            self.assertTrue(config.find(name).is_primary)
            self.assertEqual(config.find(name).name, "main-seat")
        self.assertIsNone(config.find("other"))
        save_config(load_config())
        again = load_config().runtime("claude")
        self.assertEqual((again.primary_name, again.primary_aliases), ("main-seat", []))
        self.assertEqual(again.find("work"), config.find("work"))

    def test_without_aliases_the_config_file_does_not_mention_them(self):
        self.configure()
        save_config(load_config())
        text = (self.home / "config.toml").read_text(encoding="utf-8")
        self.assertNotIn("alias", text)
        self.assertNotIn("primary_name", text)

    def test_a_name_used_twice_is_refused(self):
        for main, extra, twice in (
            ('primary_name = "work"', 'name = "work"', "work"),
            ('primary_aliases = ["work"]', 'name = "work"', "work"),
            ("", 'name = "work"\naliases = ["work"]', "work"),
            ("", 'name = "work"\naliases = ["primary"]', "primary"),
            ("", 'name = "work"\naliases = ["b"]\nhome = "x"\n[[claude.accounts]]\nname = "b"', "b"),
        ):
            with self.subTest(extra=extra, main=main), self.assertRaisesRegex(ValueError, f"'{twice}' is used twice"):
                self.configure(main, extra)
        for bad in ('aliases = "work"', 'aliases = ["not simple"]', "aliases = [1]"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "aliases must be a list of simple names"):
                self.configure("", f'name = "office"\n{bad}')

    def test_an_account_without_a_home_line_keeps_the_folder_of_its_old_name(self):
        path = self.home / "config.toml"
        path.write_text('[[claude.accounts]]\nname = "work"\n', encoding="utf-8")
        before = load_config().runtime("claude").find("work").home
        before.mkdir(parents=True)
        path.write_text('[[claude.accounts]]\nname = "office"\naliases = ["work"]\n', encoding="utf-8")
        self.assertEqual(load_config().runtime("claude").find("office").home, before)


class RecordTests(AliasHome):
    def each_rename(self):
        """(name in the records, the account's name now, config now) after a rename, then after undoing one."""

        yield "work", "office", self.renamed()
        yield "primary", "main-seat", self.renamed()
        yield "office", "work", self.undone()
        yield "main-seat", "primary", self.undone()

    def test_cooldowns_and_usage_survive(self):
        until = time.time() + 5000
        for old, new, config in self.each_rename():
            with self.subTest(old=old):
                write_json(self.home / "state" / "claude-usage.json", {old: {
                    "cooldown_until": until, "cooldown_reason": "limit", "observed_at": 5, "updated": 5,
                    "windows": {"five_hour": {"utilization": 0.4}}, "pools": {"opus": {"cooldown_until": until}}}})
                record = accounts.load_usage("claude")[new]
                self.assertEqual(accounts.cooldown_until(record), until)
                self.assertEqual(accounts.pool_cooldown_until(record, "opus"), until)
                ranked, _ = accounts.ranked_accounts(config)
                self.assertNotIn(new, [account.name for account in ranked])
                # A runner from before the rename writes the old name: it lands on the same record.
                accounts.update_usage("claude", old, windows={"five_hour": {"utilization": 0.5}})
                stored = read_json(self.home / "state" / "claude-usage.json")
                self.assertEqual(list(stored), [new])
                self.assertEqual(stored[new]["cooldown_until"], until)
                self.assertTrue(accounts.clear_cooldown("claude", old))
                self.assertIsNone(accounts.cooldown_until(accounts.load_usage("claude").get(old)))

    def test_two_records_of_one_account_keep_the_newest_figures_and_the_longest_cooldown(self):
        now = time.time()
        self.renamed()
        old = {"observed_at": now - 50, "updated": now - 50, "cooldown_until": now + 900, "cooldown_reason": "week",
               "windows": {"five_hour": {"utilization": 0.9}, "seven_day": {"utilization": 0.3}},
               "pools": {"opus": {"cooldown_until": now + 10}}}
        new = {"observed_at": now - 5, "updated": now - 5, "cooldown_until": now + 60, "cooldown_probe_at": now,
               "windows": {"five_hour": {"utilization": 0.1}}, "pools": {"opus": {"cooldown_until": now + 70}}}
        for data in ({"work": old, "office": new}, {"office": new, "work": old}):
            write_json(self.home / "state" / "claude-usage.json", data)
            self.assertEqual(dict(accounts.load_usage("claude")), {"office": {
                "observed_at": now - 5, "updated": now - 5, "cooldown_until": now + 900, "cooldown_reason": "week",
                "windows": {"five_hour": {"utilization": 0.1}, "seven_day": {"utilization": 0.3}},
                "pools": {"opus": {"cooldown_until": now + 70}}}})

    def test_running_jobs_weekly_starts_and_the_shown_account_survive(self):
        for old, new, config in self.each_rename():
            with self.subTest(old=old):
                job = self.old_job(old)
                counts = limits.count_active()
                self.assertEqual(counts.on_account("claude", new), 1)
                self.assertEqual(counts.on_account("claude", old), 1)
                self.assertEqual(quota.pool_state(config, counts, time.time()).budget_used(new, "opus"), 1)
                self.assertEqual(jobs.read_status(job)["account"], new)
                self.assertEqual(jobs.read_spec(job).account, new)
                self.assertEqual([row["account"] for row in jobs.list_jobs(1)], [new])
                self.assertEqual([row["account"] for row in peek.job_feed(1)["jobs"]], [new])
                self.assertIn(f"account {new} (", peek.peek(job))
                status = read_json(jobs.job_dir(job) / "status.json")
                self.assertEqual(status["account"], old, "reading a job must not rewrite it")
                shutil.rmtree(jobs.job_dir(job))

    def test_spend_survives_with_and_without_an_account_id(self):
        config = self.configure()
        account = config.find("work")
        self.old_job("work", state="done", cost=3.0)  # imported below: the ledger gets the account's id
        self.assertEqual(spend.snapshot(config, account)["spent_usd"], 3.0)
        ledger = read_json(self.home / "state" / "claude-spend.json")
        now = time.time()
        ledger["attempts"]["legacy:0"] = {"account": "work", "state": "settled", "started_at": now, "ended_at": now,
                                          "cost_usd": 2.0, "budget_usd": None, "before_start": False}
        write_json(self.home / "state" / "claude-spend.json", ledger)
        renamed = self.renamed()
        self.assertEqual(spend.snapshot(renamed, renamed.find("office"))["spent_usd"], 5.0)
        # A job that ran before the rename and is only imported now.
        self.old_job("work", state="done", cost=1.5)
        self.assertEqual(spend.snapshot(renamed, renamed.find("office"))["spent_usd"], 6.5)
        undone = self.undone()
        self.assertEqual(spend.snapshot(undone, undone.find("work"))["spent_usd"], 6.5)

    def test_the_openrouter_figure_survives(self):
        config = self.renamed()
        now = time.time()
        write_json(self.home / "state" / "openrouter-usage.json", {"work": {
            "week": openrouter._period_start(now, "weekly"), "at": now, "usage_weekly": 12.5}})
        self.assertEqual(openrouter.weekly_usage(config.find("office"), now, cached_only=True), 12.5)

    def test_a_config_that_stops_loading_keeps_the_names_read_before(self):
        self.renamed()
        job = self.old_job("work")
        self.assertEqual(jobs.read_status(job)["account"], "office")
        (self.home / "config.toml").write_text("[claude", encoding="utf-8")
        self.assertEqual(jobs.read_status(job)["account"], "office")


class CallerTests(AliasHome):
    def test_a_job_started_with_an_alias_runs_on_the_account(self):
        self.configure("include_primary = true")
        before = jobs.create_job(runtime="claude", prompt="go", cwd=str(self.project), account="primary")["job_id"]
        self.assertEqual(jobs.wait_for(before, 60)["account"], "primary")
        self.configure('primary_name = "main-seat"\ninclude_primary = true')
        after = jobs.create_job(runtime="claude", prompt="go on", cwd=str(self.project), account="primary", resume_job=before)
        done = jobs.wait_for(after["job_id"], 60)
        self.assertEqual((done["outcome"], done["account"]), ("success", "main-seat"))
        self.assertEqual(done["session_id"], jobs.read_status(before)["session_id"])
        self.assertIn("main-seat", accounts.load_usage("claude"))

    def test_a_start_and_a_resume_take_an_alias_and_store_the_own_name(self):
        self.configure()
        first = self.old_job("work", state="done", session="s-1")
        self.renamed()
        for name in ("work", "office"):
            job = jobs.create_job(runtime="claude", prompt="go", cwd=str(self.project), account=name, start=False)["job_id"]
            spec = read_json(jobs.job_dir(job) / "spec.json")
            self.assertEqual(spec["account"], "office")
            job = jobs.create_job(runtime="claude", prompt="go", cwd=str(self.project), account=name, resume_job=first,
                                  start=False)["job_id"]
            spec = read_json(jobs.job_dir(job) / "spec.json")
            self.assertEqual((spec["account"], spec["resume_account"], spec["resume_session"]), ("office", "office", "s-1"))

    def test_a_message_moves_the_conversation_to_an_alias(self):
        first = self.old_job("primary", state="done", session="s-1")
        self.renamed()
        with patch.object(jobs, "create_job", side_effect=ValueError("stop here")) as create:
            with self.assertRaisesRegex(ValueError, "stop here"):
                tools.continue_job(first, "go on", account="work")
        self.assertEqual(create.call_args.kwargs["account"], "office")

    def test_the_accounts_command_takes_an_alias_and_leaves_the_main_login_alone(self):
        def run(*words):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                return cli.main(["accounts", *words]), out.getvalue()

        self.renamed()
        self.assertEqual(run("disable", "work"), (0, "office: disabled\n"))
        self.assertFalse(load_config().runtime("claude").find("office").enabled)
        self.assertIn("already exists", run("add", "work", "--no-login")[1])
        self.assertIn("claude account 'main-seat': had no cooldown", run("reset", "primary")[1])
        for action in ("disable", "remove", "login"):
            code, text = run(action, "main-seat")
            self.assertEqual(code, 2)
            self.assertIn("'main-seat', is reserved", text)
        code, text = run("remove", "work")
        self.assertIn("Removed 'office'", text)
        self.assertEqual(load_config().runtime("claude").accounts, [])

    def test_the_usage_view_marks_the_main_login_and_uses_its_name(self):
        listed = "include_primary = true"
        self.configure(f'primary_name = "main-seat"\n{listed}', 'name = "office"\naliases = ["work"]')
        rows = {row["account"]: row for row in usage_view.snapshot(load_config(), refresh=False)["accounts"] if row["runtime"] == "claude"}
        self.assertEqual((rows["main-seat"]["label"], rows["main-seat"]["primary"]), ("main-seat", True))
        self.assertNotIn("primary", rows["office"])
        self.configure(listed)
        rows = {row["account"]: row for row in usage_view.snapshot(load_config(), refresh=False)["accounts"] if row["runtime"] == "claude"}
        self.assertEqual(rows["primary"]["label"], "CLI seat")
