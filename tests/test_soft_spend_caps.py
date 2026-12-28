"""soft_spend_caps: a cap refuses new starts, never ends a running job, and the user's override_spend passes it."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import time
from unittest.mock import patch

from test_spend import SpendHome
from cli_subagents import accounts, jobs, limits, messages, openrouter, spend, tools, usage_view
from cli_subagents.config import Account, SpendCap, load_config, save_config
from cli_subagents.runner import Runner
from cli_subagents.runtimes.base import AttemptResult

WORDS = "user said to go over the spend cap tonight"
MORE_JOBS = "start 4 more but don't spend too much"


class SoftCapHome(SpendHome):
    def setUp(self):
        super().setUp()
        self.account.soft_spend_caps = True
        save_config(self.config)

    def create(self, prompt="task", **options):
        return jobs.create_job(**{"runtime": "claude", "prompt": prompt, "cwd": str(self.project), "account": "paid",
                                  "access": "read", **options})["job_id"]

    def run_job(self, **options):
        """Run a job in this process, past admission."""

        job = self.create(start=False, **options)
        Runner(job).run()
        return jobs.read_status(job)

    def wait_until_running(self, job):
        deadline = time.monotonic() + 30
        while jobs.read_status(job).get("state") != "running" or not self.records():
            self.assertLess(time.monotonic(), deadline, jobs.read_status(job))
            time.sleep(0.05)

    def reserve(self, job, **options):
        return spend.reserve("claude", self.account, job, 0, **options)

    def settle(self, job, cost):
        spend.settle("claude", self.account, job, 0, AttemptResult("success" if cost else "cancelled", cost_usd=cost))


class SoftCapStartTests(SoftCapHome):
    def test_config_round_trip_and_validation(self):
        self.assertTrue(load_config().runtime("claude").find("paid").soft_spend_caps)
        path = self.home / "config.toml"
        self.assertIn("soft_spend_caps = true", path.read_text(encoding="utf-8"))
        path.write_text('[[claude.accounts]]\nname = "paid"\nspend_cap_usd = 10\n', encoding="utf-8")
        self.assertFalse(load_config().runtime("claude").find("paid").soft_spend_caps)
        for text, message in (('[[claude.accounts]]\nname = "paid"\nsoft_spend_caps = "yes"\n', "soft_spend_caps must be"),
                              ('[[codex.accounts]]\nname = "x"\nsoft_spend_caps = true\n', "Claude accounts only")):
            path.write_text(text, encoding="utf-8")
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                load_config()

    def test_at_the_cap_a_start_is_refused_and_says_how_to_go_on(self):
        self.history(cost=10)
        for when_full in ("refuse", "queue"):
            self.runtime.when_full = when_full
            save_config(self.config)
            with self.subTest(when_full=when_full), self.assertRaises(ValueError) as raised:
                self.create()
            for detail in ("'paid' is at its spend cap for month, so no new job starts there", "$10.00 / $10.00",
                           "Running jobs finish", "override_spend=<their words> (flag --override-spend)"):
                self.assertIn(detail, str(raised.exception))
        self.assertEqual(self.records(), [])

    def test_every_soft_cap_must_have_room(self):
        self.account.spend_cap_usd = None
        self.account.spend_caps = [SpendCap(10, "24h"), SpendCap(12, "7d")]
        save_config(self.config)
        self.history(cost=6, at=time.time() - 2 * 86400)
        self.history(cost=6)
        with self.assertRaisesRegex(ValueError, "spend cap for 7d"):
            self.create()

    def test_under_the_cap_a_job_starts_without_a_budget_even_with_cents_left(self):
        self.history(cost=9.75)
        status = self.run_job()
        self.assertEqual(status["outcome"], "success", status)
        self.assertNotIn("--max-budget-usd", self.records()[0]["argv"])
        self.assertNotIn("budget_usd", status["attempts"][0])

    def test_override_starts_past_the_cap_and_is_recorded(self):
        self.history(cost=10)
        job = self.create(override_spend=WORDS)
        status = jobs.wait_for(job, 60)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual((jobs.read_spec(job).override_spend, status["override_spend"]), (WORDS, WORDS))
        self.assertNotIn("--max-budget-usd", self.records()[0]["argv"])
        self.assertAlmostEqual(self.snapshot()["spent_usd"], 10.01)
        with self.assertRaises(ValueError):  # the words cover that job, not the next one
            self.create()

    def test_words_about_more_jobs_pass_the_job_cap_and_not_the_spend_cap(self):
        self.account.max_jobs = 1
        save_config(self.config)
        self.assertEqual(limits.admit(self.config, "claude", account="paid", override=MORE_JOBS).account, "paid")
        waiting = self.create(start=False, override=MORE_JOBS)
        self.history(cost=10)
        with self.assertRaisesRegex(ValueError, "at its spend cap.*override_spend="):
            self.create(override=MORE_JOBS)
        self.assertEqual(Runner(waiting).run(), 1)  # the cap filled up while it waited: checked again, same rule
        self.assertEqual(jobs.read_status(waiting)["outcome"], "budget")
        self.assertEqual(self.records(), [])

    def test_only_override_spend_lifts_the_cap_and_it_lifts_no_job_cap(self):
        self.account.max_jobs = 1
        save_config(self.config)
        self.history(cost=10)
        with self.assertRaisesRegex(ValueError, "at its spend cap"):
            self.create(override_model="spend whatever it costs")
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()):
            self.create(override_spend="fine")
            with self.assertRaisesRegex(ValueError, "1 of 1 subagents running.*start again with override=<their words>"):
                self.create(override_spend="spend whatever it costs")

    def test_a_job_stored_with_only_an_override_goes_on_with_its_job_cap_words(self):
        """Jobs from before the options were split: their words lift the number of jobs, whatever they say."""

        first = self.run_job(override=WORDS)["job_id"]
        path = jobs.job_dir(first) / "spec.json"
        old = {key: value for key, value in json.loads(path.read_text(encoding="utf-8")).items()
               if key not in ("override_spend", "override_model")}
        path.write_text(json.dumps(old), encoding="utf-8")
        self.account.max_jobs = 1
        save_config(self.config)
        again = self.create(resume_job=first, start=False)
        self.assertEqual((jobs.read_spec(again).override, jobs.read_spec(again).override_spend), (WORDS, None))
        self.history(cost=10)
        with self.assertRaisesRegex(ValueError, "at its spend cap"):
            self.create(resume_job=again if jobs.read_status(again).get("session_id") else first)

    def test_a_continuation_needs_room_or_an_override_and_keeps_the_original_one(self):
        first = self.run_job()["job_id"]
        self.history(cost=10)
        with self.assertRaisesRegex(ValueError, "at its spend cap.*override_spend=<their words>.*continue it later"):
            self.create(resume_job=first)
        allowed = self.create(resume_job=first, override_spend=WORDS)
        self.assertEqual(jobs.wait_for(allowed, 60)["outcome"], "success")
        again = self.create(resume_job=allowed)
        self.assertEqual(jobs.wait_for(again, 60)["outcome"], "success")
        self.assertEqual(jobs.read_spec(again).override_spend, WORDS)

    def test_a_helper_is_a_new_start(self):
        self.config.max_depth = 2
        save_config(self.config)
        parent = self.run_job(override_spend=WORDS)["job_id"]
        self.history(cost=10)
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent}):
            with self.assertRaisesRegex(ValueError, "at its spend cap"):
                self.create()

    def test_a_cap_reached_while_the_job_waited_is_named_in_the_result(self):
        job = self.create(start=False)  # admitted, then the cap filled up before its runner got a slot
        self.history(cost=10)
        self.assertEqual(Runner(job).run(), 1)
        status = jobs.read_status(job)
        self.assertEqual(status["outcome"], "budget")
        self.assertIn("at its spend cap", status["message"])
        self.assertEqual(self.records(), [])

    def test_without_the_setting_caps_stay_hard(self):
        self.account.soft_spend_caps = False
        save_config(self.config)
        self.history(cost=2.5)
        self.assertEqual(self.reserve("first", passes_soft=True), 7.5)
        with self.assertRaisesRegex(spend.SpendLimitError, "No override lifts this cap"):
            self.reserve("second", passes_soft=True)
        with self.assertRaisesRegex(ValueError, "No override lifts this cap"):
            self.create(override_spend=WORDS)


class SoftCapRunningJobTests(SoftCapHome):
    def test_a_running_job_passes_the_cap_and_finishes(self):
        self.history(cost=9)
        with patch.dict(os.environ, {"FAKE_CLAUDE_DELAY": "3", "FAKE_CLAUDE_COST": "6"}):
            job = self.create()
        self.wait_until_running(job)
        self.history(cost=5)  # the account passes its cap while the job runs
        with self.assertRaisesRegex(ValueError, "at its spend cap"):
            self.create()
        status = jobs.wait_for(job, 60)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual(status["cost_usd"], 6)
        self.assertEqual(self.snapshot()["spent_usd"], 20)
        self.assertEqual(len(self.records()), 1)

    def follow_up_at_the_cap(self):
        """A job that gets a follow-up while it runs, on an account that is at its cap by then."""

        job = self.create(start=False)
        runner = Runner(job)
        execute = runner._execute_attempt

        def first_turn(*args, **kwargs):
            result = execute(*args, **kwargs)
            if len(runner.attempts) == 1:
                self.reach_cap()
                self.assertIsNotNone(messages.queue_for_worker(job, "one more thing"))
            return result

        with patch.object(runner, "_execute_attempt", first_turn):
            runner.run()
        status = jobs.read_status(job)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual([attempt["outcome"] for attempt in status["attempts"]], ["success", "success"])

    def reach_cap(self):
        self.history(cost=10)

    def test_further_turns_of_a_running_job_go_on_at_the_cap(self):
        self.follow_up_at_the_cap()

    def test_further_turns_go_on_at_the_openrouter_soft_cap_too(self):
        self.account.soft_spend_caps, self.account.spend_cap_usd = False, None
        self.account.openrouter_weekly_cap_usd = 20
        save_config(self.config)
        used = [5.0]
        with patch.object(openrouter, "weekly_usage", lambda account, now=None: used[0]):
            self.reach_cap = lambda: used.__setitem__(0, 25.0)
            self.follow_up_at_the_cap()
            with self.assertRaisesRegex(ValueError, "soft cap"):
                self.create()

    def test_failover_skips_an_account_at_its_cap(self):
        self.runtime.accounts.insert(0, Account("first", self.root / "first"))
        save_config(self.config)
        self.history(cost=10)
        with patch.dict(os.environ, {"FAKE_CLAUDE_LIMITED": "first"}):
            status = self.run_job(account=None)
            self.assertEqual([attempt["account"] for attempt in status["attempts"]], ["first"])
            self.assertIn("at its spend cap", status["message"])
            accounts.clear_cooldown("claude", "first")
            status = self.run_job(account=None, override_spend=WORDS)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual(status["attempts"][-1]["account"], "paid")

    def test_a_damaged_ledger_refuses_starts_but_not_an_override_or_a_running_job(self):
        path = spend._path("claude")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{bad", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "repair it"):
            self.create()
        status = self.run_job(override_spend=WORDS)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual(path.read_text(encoding="utf-8"), "{bad")


class SoftCapAccountingTests(SoftCapHome):
    def start_together(self, count):
        barrier = threading.Barrier(count)

        def start(index):
            barrier.wait(timeout=10)
            try:
                return self.reserve(f"job{index}")
            except spend.SpendLimitError:
                return "refused"

        with ThreadPoolExecutor(max_workers=count) as pool:
            return list(pool.map(start, range(count)))

    def test_jobs_started_together_under_the_cap_all_run_and_each_adds_its_cost(self):
        self.history(cost=9.5)
        self.assertEqual(self.start_together(4), [None] * 4)
        self.assertEqual(self.snapshot()["reserved_usd"], 0)
        for index in range(4):
            self.settle(f"job{index}", 3)
        self.assertEqual(self.snapshot()["spent_usd"], 21.5)
        with self.assertRaises(spend.SpendLimitError):
            self.reserve("late")

    def test_a_job_budget_bounds_the_overshoot_of_jobs_started_together(self):
        self.account.job_budget_usd = 2
        self.history(cost=5)
        results = self.start_together(6)
        # 5 + 2 + 2 leaves 1, so one more full budget starts: at most one budget over the cap.
        self.assertCountEqual(results, [2, 2, 2, "refused", "refused", "refused"])
        self.assertEqual(self.snapshot()["reserved_usd"], 6)
        self.assertEqual(self.reserve("wanted", passes_soft=True), 2)

    def test_an_unknown_cost_counts_as_the_average_attempt_and_at_least_a_dollar(self):
        self.reserve("cancelled")
        self.settle("cancelled", None)
        self.assertEqual(self.snapshot()["spent_usd"], 1)
        for job, cost in (("a", 2), ("b", 4)):
            self.reserve(job)
            self.settle(job, cost)
        self.assertEqual(self.snapshot()["spent_usd"], 9)
        self.account.job_budget_usd = 1.5  # a job can't have spent more than its own budget
        self.reserve("small")
        self.settle("small", None)
        self.assertEqual(self.snapshot()["spent_usd"], 10.5)

    def test_a_crashed_worker_does_not_use_up_the_cap(self):
        with patch.dict(os.environ, {"FAKE_CLAUDE_SCENARIO": "crash"}):
            status = self.run_job()
        self.assertEqual(status["outcome"], "error", status)
        self.assertEqual(self.snapshot()["spent_usd"], 1)

    def test_grants_from_hard_caps_do_not_block_after_the_switch(self):
        self.account.soft_spend_caps = False
        self.assertEqual(self.reserve("cancelled"), 10)
        self.settle("cancelled", None)
        self.assertEqual(self.snapshot()["remaining_usd"], 0)
        self.account.soft_spend_caps = True
        self.assertEqual(self.snapshot()["remaining_usd"], 9)
        self.account.soft_spend_caps, self.account.spend_cap_usd = False, 20
        self.assertEqual(self.reserve("running"), 10)
        self.account.soft_spend_caps = True
        self.assertEqual(self.snapshot()["reserved_usd"], 0)

    def test_listings_say_soft_cap(self):
        self.history(cost=12)
        shown = "$12.00 / $10.00 month, $0.00 remaining, soft cap"
        self.assertIn(f"[{shown}]", usage_view.room_line(self.config, ["claude"]))
        report = tools.call("subagent_accounts", {"runtime": "claude"})
        entry = next(item for item in report["runtimes"][0]["accounts"] if item["name"] == "paid")
        self.assertEqual(spend.describe(entry), shown)
        usage = usage_view.snapshot(self.config, refresh=False)
        row = usage["spend"][0]
        self.assertEqual((row["used_usd"], row["cap_usd"], row["over_cap"], row["soft"]), (12, 10, True, True))
        self.assertIn("$12.00 used / $10.00 soft cap", usage_view.render(usage))
        self.account.soft_spend_caps = False
        self.assertNotIn("soft", usage_view.room_line(self.config, ["claude"]))
        self.assertNotIn("soft", json.dumps(usage_view.snapshot(self.config, refresh=False)["spend"]))
