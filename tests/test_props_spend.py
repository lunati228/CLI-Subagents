"""Properties of money: a cap is never passed, and no dollar is lost, counted twice or re-priced."""

from decimal import Decimal
import json
import time
import unittest

from prop import prop
from test_spend import SpendHome
from cli_subagents import jobs, spend
from cli_subagents.fsutil import write_json
from cli_subagents.job_cost import API_RATES, JobCost
from cli_subagents.runtimes.base import AttemptResult

CENT = Decimal("0.01")


class LedgerProperties(SpendHome):
    """ACCT-2, ACCT-3, ACCT-14, ACCT-15, 54e27c8: spend vanished on a rename, for a job without attempts or
    after a crash, landed in the wrong period, or rounding refused a start the cap still allowed."""

    def reset_ledger(self):
        for folder in jobs.jobs_dir().glob("*"):
            for path in folder.iterdir():
                path.unlink()
            folder.rmdir()
        write_json(spend._path("claude"), {"version": 1, "attempts": {}})

    def old_job(self, status):
        """A finished job's record, as an older csa left it."""

        job_id = jobs.new_job_id()
        folder = jobs.job_dir(job_id)
        folder.mkdir(parents=True)
        write_json(folder / "spec.json", {"runtime": "claude"})
        write_json(folder / "status.json", {"job_id": job_id, "runtime": "claude", "state": "done",
                                            "outcome": "success", "account": "paid", **status})
        return folder

    @prop(cases=30)
    def test_every_dollar_counts_once_and_the_cap_holds(self, g):
        self.reset_ledger()
        self.account.name = "paid"
        cap = g.integer(200, 1500) * CENT
        self.account.spend_cap_usd, self.account.spend_period = float(cap), "total"
        self.account.job_budget_usd = g.choice((None, 0.7, 2.5))
        now = time.time() - 9000
        spent, open_grants, torn = Decimal(0), {}, []
        for step in range(g.integer(2, 7)):
            now += g.integer(1, 900)
            action = g.choice(("reserve", "reserve", "settle", "settle", "crash", "old job", "rename", "tear"))
            left = cap - spent - sum(open_grants.values())
            if action == "reserve":
                try:
                    grant = spend.reserve("claude", self.account, f"job{step}", 0, now=now)
                except spend.SpendLimitError:
                    self.assertLess(left, 1, "refused with a dollar or more left")
                    continue
                self.assertGreaterEqual(left, 1)
                self.assertAlmostEqual(grant, float(min(left, Decimal(str(self.account.job_budget_usd or left)))), 6)
                open_grants[f"job{step}"] = Decimal(str(grant))
            elif action == "settle" and open_grants:
                job = g.choice(sorted(open_grants))
                grant = open_grants.pop(job)
                cost = g.choice((None, g.integer(0, int(grant / CENT)) * CENT))
                result = AttemptResult("success", cost_usd=None if cost is None else float(cost))
                for _ in range(g.integer(1, 2)):
                    spend.settle("claude", self.account, job, 0, result, now=now)
                spent += grant if cost is None else cost  # an unknown cost uses up the whole grant
            elif action == "crash" and open_grants:
                job = g.choice(sorted(open_grants))
                ledger = spend._load("claude")
                ledger["attempts"][f"{job}:0"].update(runner_pid=0, worker_pid=0)
                write_json(spend._path("claude"), ledger)
                spent += open_grants.pop(job)
            elif action == "old job":
                cost = g.integer(0, 300) * CENT
                attempts = [{"account": "paid", "started_at": now - 1, "ended_at": now, "cost_usd": float(cost)}]
                torn.append(self.old_job({"account": self.account.name, "cost_usd": float(cost), "started_at": now - 1,
                                          "finished_at": now, "attempts": g.choice(([], attempts))
                                          if self.account.name == "paid" else []}))
                spent += cost
            elif action == "rename":
                self.account.name = f"paid{step}"
                self.runtime.accounts = [self.account]
            elif action == "tear" and torn:
                (torn.pop() / "status.json").write_text('{"state": "do', encoding="utf-8")
            shown = spend.snapshot(self.runtime, self.account, now=now)
            self.assertAlmostEqual(shown["spent_usd"], float(spent), 6, msg=action)
            self.assertAlmostEqual(shown["reserved_usd"], float(sum(open_grants.values())), 6, msg=action)
            self.assertAlmostEqual(shown["remaining_usd"], float(max(0, cap - spent - sum(open_grants.values()))), 6)

    @prop(cases=30)
    def test_the_last_whole_dollar_can_still_start_a_job(self, g):
        self.reset_ledger()
        self.account.name, self.account.job_budget_usd, self.account.spend_period = "paid", None, "total"
        costs = [g.integer(1, 999) * CENT for _ in range(g.integer(1, 4))]
        left = g.choice((Decimal("0.99"), Decimal(1)))
        self.account.spend_cap_usd = float(sum(costs) + left)
        for cost in costs:
            self.old_job({"cost_usd": float(cost), "started_at": 1000, "finished_at": 2000})
        try:
            grant = spend.reserve("claude", self.account, "job", 0)
        except spend.SpendLimitError:
            grant = None
        self.assertEqual(grant, 1.0 if left == 1 else None, (costs, self.account.spend_cap_usd))

    @prop(cases=30)
    def test_a_job_counts_in_the_period_it_finished_in(self, g):
        self.reset_ledger()
        self.account.name = "paid"
        now = time.time()
        window = f"{g.integer(1, 48)}h"
        self.account.spend_cap_usd, self.account.spend_period = 100.0, window
        expected = 0
        for _ in range(g.integer(1, 4)):
            cost, finished = g.integer(1, 9), now - g.integer(0, 72 * 60) * 60 - 5
            attempts = [{"account": "paid", "started_at": finished - 60, "cost_usd": cost}]  # no ended_at
            self.old_job({"cost_usd": cost, "started_at": finished - 60, "finished_at": finished,
                          "attempts": g.choice(([], attempts))})
            expected += cost if finished > now - int(window[:-1]) * 3600 else 0
        self.assertAlmostEqual(self.snapshot(now)["spent_usd"], expected)


TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


class JobCostProperties(unittest.TestCase):
    """38f88f6, 127427c, c0fc6e1, 98377ac: a job's cost changed with how often it was read, or was missing
    because the model's id was spelled another way."""

    @staticmethod
    def events(g, runtime, model):
        """A job's cost events and what its calls cost, priced one by one."""

        rate, total, rows = API_RATES[model], 0.0, []
        spelled = g.choice(("", {"claude": "anthropic/", "codex": "openai/", "antigravity": "google/"}[runtime])) + model
        spelled += g.choice(("", "-20300102", "[1m]")) if runtime == "claude" else ""
        used = [0, 0, 0]
        for index in range(g.integer(1, 6)):
            read, write, fresh, out = (g.integer(0, 9000) for _ in range(4))
            if runtime == "antigravity":
                write = 0
            total += (fresh * rate.input + out * rate.output + read * rate.cache_read
                      + write * (rate.cache_write or rate.input)) / 1e6
            if runtime == "claude":
                rows += [{"type": "system", "subtype": "init", "model": spelled},
                         {"type": "result", "session_id": "s", "usage": dict(zip(TOKEN_FIELDS, (fresh, out, read, write)))}]
            elif runtime == "codex":
                rows += [{"type": "thread.started", "thread_id": f"t{index}"}, {"type": "turn.completed", "usage": {
                    "input_tokens": fresh + read + write, "output_tokens": out, "cached_input_tokens": read,
                    "cache_write_input_tokens": write}}]
            else:  # agy reports its conversation's running totals
                used = [a + b for a, b in zip(used, (fresh, out, read))]
                rows += [{"event": "init", "init": {"model": f"{spelled}-high"}}, {"event": "result", "result": {
                    "conversation_id": "c", "usage": dict(zip(("input_tokens", "output_tokens", "cache_read_tokens"), used))}}]
        return spelled, rows, total

    @prop(cases=200)
    def test_a_job_costs_the_same_however_often_its_log_is_read(self, g):
        model = g.choice(sorted(API_RATES))
        runtime = {"cl": "claude", "gp": "codex", "ge": "antigravity"}[model[:2]]
        spelled, rows, total = self.events(g, runtime, model)

        def fresh():
            return JobCost(runtime, "a1", spelled, {}, {}, None)

        cost = fresh()
        for row in rows:
            if g.boolean(0.4):  # the pane polls: the count so far travels in its cursor
                saved = json.loads(json.dumps(cost.snapshot()))
                cost.finish()
                cost = fresh()
                self.assertTrue(cost.restore(saved))
            cost.observe(row)
        shown = cost.finish()
        self.assertEqual(shown["kind"], "api_estimate")
        self.assertAlmostEqual(shown["usd"], total, 9)


if __name__ == "__main__":
    unittest.main()
