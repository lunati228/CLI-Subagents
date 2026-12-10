"""Admission control: caps, plan presets, usage ceiling, effort and model limits."""

import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, claude_usage, jobs, limits, plans, spend, tools, usage_view
from cli_subagents.config import dump_config, load_config, save_config


class LimitTests(TempHome):
    def write(self, text: str) -> None:
        (self.home / "config.toml").write_text(text, encoding="utf-8")

    def codex_config(self, primary="", accounts_text="", top="", claude=""):
        self.write(
            f'{top}\n[codex]\nprimary = {json.dumps(str(self.root / "codex"))}\n{primary}\n{accounts_text}\n'
            f'[claude]\nprimary = {json.dumps(str(self.primary))}\n{claude}\n'
        )

    def active(self, runtime="codex", account="primary", state="running"):
        """A job record that counts as running: its runner is this process."""

        job_id = jobs.new_job_id() + f"-{len(list(jobs.jobs_dir().glob('*'))) if jobs.jobs_dir().exists() else 0}"
        folder = jobs.jobs_dir() / job_id
        folder.mkdir(parents=True)
        now = time.time()
        (folder / "status.json").write_text(
            json.dumps({"job_id": job_id, "runtime": runtime, "state": state, "account": account, "created_at": now, "updated_at": now}),
            encoding="utf-8",
        )
        (folder / "spec.json").write_text(json.dumps({"account": None}), encoding="utf-8")
        (folder / "runner.pid").write_text(str(os.getpid()), encoding="utf-8")
        return job_id

    def admit(self, runtime="codex", **kwargs):
        return limits.admit(load_config(), runtime, **kwargs)

    def test_plus_cap_refuses_with_source_and_alternative(self):
        self.codex_config(primary='plan = "plus"')
        for _ in range(3):
            self.active()
        self.assertEqual(self.admit().account, "primary")
        self.active()
        with patch.object(limits, "_available_runtime", side_effect=lambda name: name == "claude"):
            with self.assertRaises(limits.LimitError) as raised:
                self.admit()
        message = str(raised.exception)
        self.assertEqual(raised.exception.outcome, "limit")
        self.assertIn("Codex is at its limit: 4 of 4 subagents running", message)
        self.assertIn("plan preset plus", message)
        self.assertIn("change with max_jobs", message)
        self.assertIn("Start this with runtime claude, or wait for one to finish.", message)

    def test_no_plan_means_no_new_cap(self):
        self.codex_config()
        for _ in range(6):
            self.active()
        self.assertEqual(self.admit().account, "primary")  # max_jobs_per_account only shapes the runner's queue

    def test_wait_hint_when_no_other_runtime_has_room(self):
        self.codex_config(primary='plan = "free"')
        self.active()
        with patch.object(limits, "_available_runtime", return_value=False):
            with self.assertRaises(limits.LimitError) as raised:
                self.admit()
        self.assertIn("Wait for one to finish, then start this again.", str(raised.exception))
        self.assertNotIn("Start this with runtime", str(raised.exception))

    def test_explicit_max_jobs_beats_the_preset(self):
        self.codex_config(primary='plan = "plus"\nprimary_max_jobs = 2')
        self.active()
        self.active()
        with self.assertRaises(limits.LimitError) as raised:
            self.admit()
        self.assertIn("2 of 2", str(raised.exception))
        self.assertIn("max_jobs = 2", str(raised.exception))

    def test_runtime_and_global_caps(self):
        self.codex_config(primary="max_jobs = 2", top="max_jobs = 3")
        self.active()
        self.active()
        with self.assertRaises(limits.LimitError) as raised:
            self.admit()
        self.assertIn("2 of 2 subagents running (max_jobs under [codex])", str(raised.exception))
        self.active(runtime="claude", account="primary")
        with self.assertRaises(limits.LimitError) as raised:
            self.admit("claude")
        self.assertIn("global limit: 3 of 3", str(raised.exception))

    def test_free_plan_lowers_effort_and_filters_models(self):
        self.codex_config(
            primary='include_primary = false\n',
            accounts_text='[[codex.accounts]]\nname = "free"\nhome = ' + json.dumps(str(self.root / "free"))
            + '\nplan = "free"\nfallback = true\nmodels = ["gpt-6-luna"]\n',
        )
        admission = self.admit(effort="xhigh", model="gpt-6-luna")
        self.assertEqual((admission.account, admission.effort), ("free", "high"))
        self.assertIn("effort lowered from xhigh to high", admission.warnings[0])
        self.assertEqual(self.admit(effort="medium", model="gpt-6-luna").warnings, [])
        with self.assertRaises(limits.LimitError) as raised:
            self.admit(model="gpt-6-sol")
        self.assertIn("No codex account allows model 'gpt-6-sol' (allowed: gpt-6-luna", str(raised.exception))
        self.active(account="free")
        with self.assertRaises(limits.LimitError) as raised:
            self.admit(model="gpt-6-luna")
        self.assertIn("1 of 1", str(raised.exception))

    def test_fallback_account_is_used_last(self):
        self.codex_config(
            primary='plan = "plus"\ninclude_primary = true',
            accounts_text='[[codex.accounts]]\nname = "free"\nhome = ' + json.dumps(str(self.root / "free"))
            + '\nplan = "free"\nfallback = true\n',
        )
        self.assertEqual(self.admit().account, "primary")
        for _ in range(4):
            self.active()
        self.assertEqual(self.admit().account, "free")
        self.active(account="free")
        with self.assertRaises(limits.LimitError) as raised:
            self.admit()
        self.assertIn("5 of 5", str(raised.exception))

    def test_pinned_account_cap(self):
        self.codex_config(primary='plan = "free"')
        self.active()
        with self.assertRaises(limits.LimitError) as raised:
            self.admit(account="primary")
        self.assertIn("Codex account 'primary' is at its limit", str(raised.exception))
        self.assertIn("Omit account", str(raised.exception))

    def test_usage_ceiling(self):
        self.codex_config(claude='usage_ceiling = 0.9')
        reset = time.time() + 3600
        accounts.record_rate_limit_event("claude", "primary", {"rateLimitType": "five_hour", "utilization": 0.95, "resetsAt": reset})
        with self.assertRaises(limits.LimitError) as raised:
            self.admit("claude")
        self.assertIn("95% of its usage window (usage_ceiling 90%)", str(raised.exception))
        self.assertIn("Room: Claude primary 5% left (5h, resets", str(raised.exception))
        # A window that has reset since the record was written does not block.
        accounts.record_rate_limit_event("claude", "primary", {"rateLimitType": "five_hour", "utilization": 0.99, "resetsAt": time.time() - 5})
        self.assertEqual(self.admit("claude").account, "primary")
        # Without usage data nothing is guessed.
        (self.home / "state" / "claude-usage.json").unlink()
        self.assertEqual(self.admit("claude").account, "primary")

    def test_cooldown_message(self):
        self.codex_config()
        accounts.set_cooldown("codex", "primary", time.time() + 7200, "limit")
        with self.assertRaises(limits.LimitError) as raised:
            self.admit()
        self.assertIn("Codex is at its usage limit until", str(raised.exception))

    def test_spend_blocked_account_does_not_block_queueing_on_another(self):
        # ACCT-9: a spend-passing but busy account stays queue-eligible.
        self.write(
            '[claude]\nprimary = ' + json.dumps(str(self.primary)) + '\ninclude_primary = false\nwhen_full = "queue"\n'
            '[[claude.accounts]]\nname = "a1"\nhome = ' + json.dumps(str(self.root / "a1")) + '\nspend_cap_usd = 10\n'
            '[[claude.accounts]]\nname = "b1"\nhome = ' + json.dumps(str(self.root / "b1")) + '\nmax_jobs = 1\nspend_cap_usd = 10\n'
        )
        self.active(runtime="claude", account="b1")
        now = time.time()

        def summary(remaining):
            return {"remaining_usd": remaining, "spent_usd": 10 - remaining, "spend_cap_usd": 10.0,
                    "spend_period": "day", "reserved_usd": 0.0, "period_start": now}

        remaining = {"a1": 0.0, "b1": 10.0}
        with patch.object(spend, "snapshot", side_effect=lambda rt, acc, now=None: summary(remaining[acc.name])), \
                patch.object(claude_usage, "observation", return_value={}):
            self.assertIsNotNone(self.admit("claude"))  # queued on b1, not refused for a1's spend
            remaining["b1"] = 0.0
            with self.assertRaises(limits.LimitError) as raised:
                self.admit("claude")
        self.assertIn("spend cap", str(raised.exception))

    def test_queue_mode_one_account_over_ceiling_does_not_refuse(self):
        # ACCT-10 follow-up: unpinned queue job queues on the eligible busy account B,
        # not refused because A is at 99%.
        self.write(
            '[claude]\nprimary = ' + json.dumps(str(self.primary)) + '\ninclude_primary = false\n'
            'when_full = "queue"\nusage_ceiling = 0.9\n'
            '[[claude.accounts]]\nname = "a1"\nhome = ' + json.dumps(str(self.root / "a1")) + '\n'
            '[[claude.accounts]]\nname = "b1"\nhome = ' + json.dumps(str(self.root / "b1")) + '\nmax_jobs = 1\n'
        )
        self.active(runtime="claude", account="b1")
        accounts.record_rate_limit_event("claude", "a1",
                                         {"rateLimitType": "five_hour", "utilization": 0.99, "resetsAt": time.time() + 3600})
        self.assertIsNotNone(self.admit("claude"))  # queued on b1

    def test_lease_skips_account_over_usage_ceiling(self):
        # CORE-8: the runner's lease path honours the ceiling admission applied,
        # unless an explicit override is given.
        self.write(
            '[claude]\nprimary = ' + json.dumps(str(self.primary)) + '\ninclude_primary = false\n'
            'usage_ceiling = 0.9\n'
            '[[claude.accounts]]\nname = "a1"\nhome = ' + json.dumps(str(self.root / "a1")) + '\n'
            '[[claude.accounts]]\nname = "a2"\nhome = ' + json.dumps(str(self.root / "a2")) + '\n'
        )
        runtime = load_config().runtime("claude")
        now = time.time()
        accounts.update_usage("claude", "a1", windows={"five_hour": {"utilization": 0.99, "resets_at": now + 3600}})
        accounts.update_usage("claude", "a2", windows={"five_hour": {"utilization": 0.10, "resets_at": now + 3600}})
        held = accounts.try_lease(runtime, runtime.find("a2"))
        self.assertIsNotNone(held)
        try:
            lease, _earliest, busy = accounts.acquire(runtime)
            leased = lease.account.name if lease is not None else None
            if lease is not None:
                lease.release()
            self.assertIsNone(leased)
            self.assertTrue(busy)  # a2 is eligible but busy, so the runner waits
        finally:
            held.release()
        lease, _earliest, _busy = accounts.acquire(runtime)
        leased = lease.account.name if lease is not None else None
        if lease is not None:
            lease.release()
        self.assertEqual(leased, "a2")
        lease, _earliest, busy = accounts.acquire(runtime, pinned="a1")
        leased = lease.account.name if lease is not None else None
        if lease is not None:
            lease.release()
        self.assertIsNone(leased)
        self.assertFalse(busy)  # pinned at the ceiling: nothing to wait for
        lease, _earliest, _busy = accounts.acquire(runtime, pinned="a1", override="a1")
        leased = lease.account.name if lease is not None else None
        if lease is not None:
            lease.release()
        self.assertEqual(leased, "a1")
        later = time.time()
        accounts.update_usage("claude", "a2", windows={"five_hour": {"utilization": 0.99, "resets_at": later + 3600}},
                              observed_at=later)
        lease, _earliest, busy = accounts.acquire(runtime)
        leased = lease.account.name if lease is not None else None
        if lease is not None:
            lease.release()
        self.assertIsNone(leased)
        self.assertFalse(busy)

    def test_lease_falls_through_ceiling_regular_to_free_fallback(self):
        # CORE-8: a free fallback under the ceiling is leased over a regular at it.
        self.write(
            '[claude]\nprimary = ' + json.dumps(str(self.primary)) + '\ninclude_primary = false\n'
            'usage_ceiling = 0.9\n'
            '[[claude.accounts]]\nname = "a1"\nhome = ' + json.dumps(str(self.root / "a1")) + '\n'
            '[[claude.accounts]]\nname = "a2"\nhome = ' + json.dumps(str(self.root / "a2")) + '\nfallback = true\n'
        )
        runtime = load_config().runtime("claude")
        now = time.time()
        accounts.update_usage("claude", "a1", windows={"five_hour": {"utilization": 0.99, "resets_at": now + 3600}})
        accounts.update_usage("claude", "a2", windows={"five_hour": {"utilization": 0.10, "resets_at": now + 3600}})
        lease, _earliest, _busy = accounts.acquire(runtime)
        leased = lease.account.name if lease is not None else None
        if lease is not None:
            lease.release()
        self.assertEqual(leased, "a2")

    def test_stale_observation_never_overwrites_newer_stored_windows(self):
        # X-1 race: the newer-figure guard lives inside update_usage's lock.
        now = time.time()
        accounts.update_usage("claude", "primary",
                              windows={"five_hour": {"utilization": 0.99, "resets_at": now + 3600}}, observed_at=now + 100)
        accounts.update_usage("claude", "primary",
                              windows={"five_hour": {"utilization": 0.10, "resets_at": now + 3600}}, observed_at=now)
        stored = accounts.load_usage("claude")["primary"]
        self.assertEqual(stored["windows"]["five_hour"]["utilization"], 0.99)
        self.assertEqual(stored["observed_at"], now + 100)
        accounts.update_usage("claude", "primary",
                              windows={"five_hour": {"utilization": 0.50, "resets_at": now + 3600}}, observed_at=now + 200)
        self.assertEqual(accounts.load_usage("claude")["primary"]["windows"]["five_hour"]["utilization"], 0.50)

    def test_windows_without_observed_at_keep_newer_stored_window(self):
        # An incoming windows update with no observed_at must not overwrite a stored
        # window that has one; with neither stamped, the old overwrite behaviour stays.
        now = time.time()
        accounts.update_usage("claude", "primary",
                              windows={"five_hour": {"utilization": 0.99, "resets_at": now + 3600}}, observed_at=now + 100)
        accounts.update_usage("claude", "primary", windows={"five_hour": {"utilization": 0.10, "resets_at": now + 3600}})
        self.assertEqual(accounts.load_usage("claude")["primary"]["windows"]["five_hour"]["utilization"], 0.99)
        accounts.update_usage("claude", "a2", windows={"five_hour": {"utilization": 0.50, "resets_at": now + 3600}})
        accounts.update_usage("claude", "a2", windows={"five_hour": {"utilization": 0.60, "resets_at": now + 3600}})
        self.assertEqual(accounts.load_usage("claude")["a2"]["windows"]["five_hour"]["utilization"], 0.60)

    def test_antigravity_suffix_rewrite_only_for_plausible_levels(self):
        # ACCT-6 follow-up: minimal/xhigh suffix rewrites could name nonexistent models.
        self.assertEqual(plans.replace_effort_suffix("gemini-4-hydrogen-high", "minimal"), "gemini-4-hydrogen-high")
        self.assertEqual(plans.replace_effort_suffix("gemini-4-hydrogen-high", "xhigh"), "gemini-4-hydrogen-high")
        self.assertEqual(plans.replace_effort_suffix("gemini-4-hydrogen-high", "medium"), "gemini-4-hydrogen-medium")
        self.assertTrue(plans.suffix_cap_problem("gemini-4-hydrogen-high", "minimal"))
        self.assertTrue(plans.suffix_cap_problem("gemini-4-hydrogen-max", "xhigh"))
        self.assertFalse(plans.suffix_cap_problem("gemini-4-hydrogen-high", "low"))

    def _antigravity_account(self, extra):
        self.write(
            '[antigravity]\nprimary = ' + json.dumps(str(self.root / "agy")) + '\ninclude_primary = false\n'
            '[[antigravity.accounts]]\nname = "capped"\nhome = ' + json.dumps(str(self.root / "capped")) + '\n' + extra
        )

    def test_antigravity_fixed_effort_above_unrewritable_cap_refuses(self):
        # ACCT-6 follow-up: cap minimal (or xhigh below a -max suffix) cannot be served.
        self._antigravity_account('max_effort = "minimal"\n')
        with self.assertRaises(limits.LimitError) as raised:
            self.admit("antigravity", model="gemini-4-hydrogen-high")
        self.assertIn("fixed effort", str(raised.exception))
        self._antigravity_account('max_effort = "xhigh"\n')
        with self.assertRaises(limits.LimitError) as raised:
            self.admit("antigravity", model="gemini-4-hydrogen-max")
        self.assertIn("fixed effort", str(raised.exception))

    def test_antigravity_rewritten_suffix_must_be_allowed(self):
        # ACCT-6 follow-up: the rewritten model id is re-checked against the account's models.
        self._antigravity_account('max_effort = "low"\nmodels = ["gemini-4-hydrogen-high"]\n')
        with self.assertRaises(limits.LimitError) as raised:
            self.admit("antigravity", model="gemini-4-hydrogen-high")
        self.assertIn("gemini-4-hydrogen-low", str(raised.exception))

    def test_continuation_ceiling_refusal_beats_the_capacity_wait(self):
        # ACCT-10: cap full + account over ceiling → refused, not queued.
        self.codex_config(top="max_jobs = 1", claude='usage_ceiling = 0.9')
        self.active()
        accounts.record_rate_limit_event("claude", "primary",
                                         {"rateLimitType": "five_hour", "utilization": 0.99, "resetsAt": time.time() + 3600})
        with patch.object(claude_usage, "observation", return_value={}):
            with self.assertRaises(limits.LimitError) as raised:
                self.admit("claude", continuation="job-1")
        self.assertIn("99% of its usage window", str(raised.exception))

    def test_ranking_ignores_expired_windows(self):
        # ACCT-24: an expired 99% must not outrank the preferred account's live window.
        self.write(
            '[claude]\nprimary = ' + json.dumps(str(self.primary)) + '\ninclude_primary = false\n'
            '[[claude.accounts]]\nname = "owner"\nhome = ' + json.dumps(str(self.root / "owner")) + '\n'
            '[[claude.accounts]]\nname = "other"\nhome = ' + json.dumps(str(self.root / "other")) + '\n'
        )
        now = time.time()
        accounts.update_usage("claude", "owner", windows={"five_hour": {"utilization": 0.99, "resets_at": now - 10}})
        accounts.update_usage("claude", "other", windows={"five_hour": {"utilization": 0.90, "resets_at": now + 3600}})
        ranked, _ = accounts.ranked_accounts(load_config().runtime("claude"), prefer="owner", now=now)
        self.assertEqual([account.name for account in ranked], ["owner", "other"])

    def test_admission_does_not_persist_the_predicted_accounts_effort_cap(self):
        # ACCT-22: the predicted account (lowcap) never runs the job; spec keeps the request.
        self.codex_config(
            primary='include_primary = false\n',
            accounts_text=(
                '[[codex.accounts]]\nname = "lowcap"\nhome = ' + json.dumps(str(self.root / "lowcap")) + '\nmax_effort = "low"\n'
                '[[codex.accounts]]\nname = "highcap"\nhome = ' + json.dumps(str(self.root / "highcap")) + '\n'
            ),
        )
        with patch.object(jobs, "spawn_detached", return_value=999999):
            status = jobs.create_job(runtime="codex", prompt="x", cwd=str(self.project), effort="high")
        spec = json.loads((jobs.jobs_dir() / status["job_id"] / "spec.json").read_text(encoding="utf-8"))
        self.assertEqual(spec["effort"], "high")
        self.assertEqual(status["assigned_account"], "lowcap")

    def test_antigravity_model_suffix_is_the_requested_effort(self):
        # ACCT-6
        self.assertEqual(plans.normalize_model("antigravity", "gemini-4-hydrogen-high"),
                         ("gemini-4-hydrogen-high", "high"))
        self.assertEqual(plans.normalize_model("antigravity", "gemini-4-hydrogen-high", "low"),
                         ("gemini-4-hydrogen-high", "low"))
        self.assertEqual(plans.normalize_model("antigravity", "gemini-4-hydrogen"), ("gemini-4-hydrogen", None))
        self.assertEqual(plans.normalize_model("codex", "gpt-5-high"), ("gpt-5-high", None))
        self.assertEqual(plans.replace_effort_suffix("gemini-4-hydrogen-high", "low"), "gemini-4-hydrogen-low")
        self.assertEqual(plans.replace_effort_suffix("gemini-4-hydrogen", "low"), "gemini-4-hydrogen")

    def test_antigravity_suffix_effort_is_capped_at_admission(self):
        # ACCT-6
        self.write(
            '[antigravity]\nprimary = ' + json.dumps(str(self.root / "agy")) + '\ninclude_primary = false\n'
            '[[antigravity.accounts]]\nname = "lowcap"\nhome = ' + json.dumps(str(self.root / "lowcap")) + '\nmax_effort = "low"\n'
        )
        admission = self.admit("antigravity", model="gemini-4-hydrogen-high")
        self.assertEqual(admission.effort, "low")
        self.assertIn("effort lowered from high to low", admission.warnings[0])

    def test_execution_slots_are_recorded_before_any_cap_exists(self):
        # ACCT-12: a later-enabled cap must see workers started without one.
        from cli_subagents.fsutil import unlock

        self.codex_config()
        config = load_config()
        first = limits.acquire_execution_slots(config, "codex")
        self.assertTrue(first)
        try:
            config.max_jobs = 1
            self.assertIsNone(limits.acquire_execution_slots(config, "codex"))
        finally:
            for handle, _ in first:
                unlock(handle)

    def test_claude_admission_refreshes_the_stored_figure(self):
        # X-1: a fresh /usage observation replaces the stale stored figure before admission.
        self.codex_config(claude='usage_ceiling = 0.9')
        accounts.record_rate_limit_event("claude", "primary",
                                         {"rateLimitType": "five_hour", "utilization": 0.10, "resetsAt": time.time() + 3600})
        fresh = {"windows": {"five_hour": {"utilization": 0.99, "resets_at": time.time() + 3600}},
                 "observed_at": time.time() + 30, "checked_at": time.time()}
        with patch.object(usage_view, "refresh_claude", self._real_refresh_claude), \
                patch.object(claude_usage, "observation", return_value=fresh):
            with self.assertRaises(limits.LimitError) as raised:
                self.admit("claude")
        self.assertIn("99% of its usage window", str(raised.exception))
        stored = accounts.load_usage("claude")["primary"]
        self.assertEqual(stored["windows"]["five_hour"]["utilization"], 0.99)

    def test_queue_mode_never_refuses_for_capacity(self):
        self.codex_config(primary='plan = "free"\nwhen_full = "queue"')
        self.active()
        self.assertIsNone(self.admit().account)

    def test_create_job_refuses_before_writing_a_record(self):
        self.codex_config(primary='plan = "free"')
        self.active()
        before = set(jobs.jobs_dir().iterdir())
        with self.assertRaises(limits.LimitError):
            jobs.create_job(runtime="codex", prompt="x", cwd=str(self.project))
        self.assertEqual(set(jobs.jobs_dir().iterdir()), before)
        with self.assertRaises(tools.ToolError) as raised:
            tools.call("subagent_start", {"runtime": "codex", "prompt": "x", "cwd": str(self.project)})
        self.assertIn("Codex is at its limit", str(raised.exception))

    def test_jobs_without_a_runner_and_dead_runners_do_not_count(self):
        self.codex_config(primary='plan = "free"')
        job = self.active()
        (jobs.jobs_dir() / job / "runner.pid").unlink()
        self.assertEqual(self.admit().account, "primary")
        (jobs.jobs_dir() / job / "runner.pid").write_text("99999999")
        status_path = jobs.jobs_dir() / job / "status.json"
        data = json.loads(status_path.read_text())
        data["updated_at"] = time.time() - 120
        status_path.write_text(json.dumps(data))
        self.assertEqual(self.admit().account, "primary")

    def test_effort_note_reaches_the_summary(self):
        self.codex_config(primary='plan = "free"')
        status = jobs.create_job(runtime="codex", prompt="x", cwd=str(self.project), effort="max", start=False)
        self.assertEqual(status["limit_notes"], [])  # start=False skips admission
        data = {"job_id": "j", "limit_notes": ["effort lowered from max to high (primary: plan preset free)"], "warnings": ["w"]}
        self.assertEqual(len(tools.summarize(data)["warnings"]), 2)

    def test_config_round_trip(self):
        self.codex_config(
            primary='plan = "plus"\nprimary_max_jobs = 3\nusage_ceiling = 0.9\nwhen_full = "queue"\nmax_jobs = 6',
            accounts_text='[[codex.accounts]]\nname = "free"\nhome = ' + json.dumps(str(self.root / "free"))
            + '\nplan = "free"\nfallback = true\nmodels = ["gpt-6-luna"]\nmax_effort = "medium"\n',
            top="max_jobs = 9",
        )
        save_config(load_config())
        again = load_config()
        codex = again.runtime("codex")
        self.assertEqual((again.max_jobs, codex.plan, codex.primary_max_jobs, codex.max_jobs), (9, "plus", 3, 6))
        self.assertEqual((codex.usage_ceiling, codex.when_full), (0.9, "queue"))
        free = codex.accounts[0]
        self.assertEqual((free.plan, free.models, free.max_effort, free.fallback), ("free", ["gpt-6-luna"], "medium", True))

    def test_accounts_report_shows_limits_and_sources(self):
        self.codex_config(primary='plan = "plus"')
        self.active()
        with patch.dict(os.environ, {"CLI_SUBAGENTS_CODEX_COMMAND": json.dumps([sys.executable, "-c", "pass"])}):
            entry = tools.account_report("codex")["accounts"][0]
        self.assertEqual(entry["running_jobs"], 1)
        self.assertEqual(entry["limits"]["max_jobs"], 4)
        self.assertEqual(entry["limits"]["max_jobs_from"], "plan preset plus")
        self.assertEqual(entry["limits"]["plan"], "plus")

    def test_claude_plan_detection_reads_two_fields_and_only_applies_when_asked(self):
        (self.primary / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"userRateLimitTier": "default_claude_max_5x", "accessToken": "secret"}}), encoding="utf-8"
        )
        self.assertEqual(plans.detect_claude_plan(self.primary), "max-5x")
        self.codex_config()
        entry = tools.account_report("claude")["accounts"][0]
        self.assertIn("max-5x", entry["limits"]["suggested_plan"])
        self.assertNotIn("plan", entry["limits"])
        self.assertEqual(entry["limits"]["max_jobs_from"], "max_jobs_per_account")
        self.codex_config(claude='plan = "auto"')
        entry = tools.account_report("claude")["accounts"][0]
        self.assertEqual(entry["limits"]["max_jobs"], 4)
        self.assertIn("auto-detected", entry["limits"]["max_jobs_from"])

    def test_claude_plan_detection_prefers_the_sibling_file_for_the_default_account(self):
        # ACCT-30: without CLAUDE_CONFIG_DIR the worker uses ~/.claude.json next to
        # ~/.claude, so that file wins over a stale inner one; extra accounts keep theirs.
        default_home = self.user_home / ".claude"
        default_home.mkdir()
        (default_home / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"userRateLimitTier": "default_claude_max_20x"}}), encoding="utf-8")
        (self.user_home / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"userRateLimitTier": "default_claude_pro"}}), encoding="utf-8")
        self.assertEqual(plans.detect_claude_plan(default_home), "pro")
        extra = self.root / "extra-claude"
        extra.mkdir()
        (extra / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"userRateLimitTier": "default_claude_max_5x"}}), encoding="utf-8")
        self.assertEqual(plans.detect_claude_plan(extra), "max-5x")


class UsageViewTests(TempHome):
    def rollout(self, home: Path, used: float, day="16"):
        folder = home / "sessions" / "2026" / "10" / day
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"rollout-2026-10-{day}T01-19-57-thread{day}.jsonl"
        snapshot = {"primary": {"used_percent": used, "window_minutes": 300, "resets_at": time.time() + 3600}}
        path.write_text(
            json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "private"}}) + "\n"
            + json.dumps({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": snapshot}}) + "\n",
            encoding="utf-8",
        )
        return path

    def test_codex_usage_is_read_from_the_newest_rollout_and_shown_in_one_line(self):
        codex_home = self.root / "codex"
        (self.home / "config.toml").write_text(f'[codex]\nprimary = {json.dumps(str(codex_home))}\n', encoding="utf-8")
        self.rollout(codex_home, 20.0, day="15")
        self.rollout(codex_home, 92.0, day="16")
        config = load_config()
        usage_view.refresh_codex(config)
        self.assertAlmostEqual(accounts.load_usage("codex")["primary"]["windows"]["five_hour"]["utilization"], 0.92)
        line = usage_view.room_line(config, ["codex"])
        self.assertTrue(line.startswith("Room: Codex primary 8% left (5h, resets "), line)
        self.assertNotIn("private", line)

    def test_accounts_list_shows_when_each_window_resets(self):
        codex_home = self.root / "codex"
        (self.home / "config.toml").write_text(f'[codex]\nprimary = {json.dumps(str(codex_home))}\n', encoding="utf-8")
        self.rollout(codex_home, 85.0)
        with patch.dict(os.environ, {"CLI_SUBAGENTS_CODEX_COMMAND": json.dumps([sys.executable, "-c", "pass"])}):
            entry = tools.account_report("codex")["accounts"][0]
        self.assertEqual(entry["usage"], {"five_hour": 85})
        self.assertRegex(entry["usage_resets"]["five_hour"], r"^\d{4}-\d\d-\d\d \d\d:\d\d \(in (1 h 0 min|59 min)\)$")

    def test_reset_text_counts_down_and_marks_passed_windows(self):
        now = 1_000_000.0
        self.assertTrue(usage_view.reset_text(now + 4 * 3600 + 15 * 60, now).endswith("(in 4 h 15 min)"))
        self.assertTrue(usage_view.reset_text(now + 4 * 86400 + 18 * 3600, now).endswith("(in 4 d 18 h)"))
        self.assertTrue(usage_view.reset_text(now + 20 * 60, now).endswith("(in 20 min)"))
        self.assertIn("passed", usage_view.reset_text(now - 60, now))

    def test_usage_age_ignores_the_updated_fallback(self):
        # ACCT-31: no observed_at means the age is unknown, however fresh `updated` is.
        now = time.time()
        self.assertIsNone(usage_view._age({"updated": now}, now))
        self.assertAlmostEqual(
            usage_view._age({"observed_at": now - 7200, "updated": now}, now), 7200)

    def test_snapshot_updated_at_comes_from_the_observation_only(self):
        # Ship-gate defect 2 (completes ACCT-31): the feed's updated_at is the
        # observed_at, never the `updated` write time.
        (self.home / "config.toml").write_text(
            f'[claude]\nprimary = {json.dumps(str(self.primary))}\n[[claude.accounts]]\nname = "a2"\nhome = {json.dumps(str(self.root / "a2"))}\n',
            encoding="utf-8",
        )
        accounts.record_rate_limit_event("claude", "a2", {"rateLimitType": "five_hour", "utilization": 0.4, "resetsAt": time.time() + 600})
        data = accounts.load_usage("claude")
        observed = time.time() - 7200
        del data["a2"]["observed_at"]  # legacy record: `updated` only (L5 backfills it once on load)
        (self.home / "state" / "claude-usage.json").write_text(json.dumps(data), encoding="utf-8")

        def row():
            with patch.object(usage_view, "refresh_antigravity", lambda *args, **kwargs: None):
                return next(item for item in usage_view.snapshot(load_config())["accounts"] if item["account"] == "a2")

        self.assertEqual(row()["updated_at"], int(data["a2"]["updated"]))  # backfilled observed_at, not a fresh fallback
        data["a2"]["observed_at"] = observed
        (self.home / "state" / "claude-usage.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(row()["updated_at"], int(observed))  # _epoch truncates to whole seconds

    def test_legacy_usage_records_are_backfilled_with_observed_at_once(self):
        # L5: a record written before observed_at existed (`updated` only) gets
        # observed_at := updated, persisted once on load. Records that already
        # have an observed_at keep it; a record with neither stays unknown.
        (self.home / "config.toml").write_text(
            f'[claude]\nprimary = {json.dumps(str(self.primary))}\n[[claude.accounts]]\nname = "a2"\nhome = {json.dumps(str(self.root / "a2"))}\n'
            f'[[claude.accounts]]\nname = "a3"\nhome = {json.dumps(str(self.root / "a3"))}\n'
            f'[[claude.accounts]]\nname = "a4"\nhome = {json.dumps(str(self.root / "a4"))}\n',
            encoding="utf-8",
        )
        now = time.time()
        legacy_at, observed_at, fresh_at = now - 7200, now - 3600, now - 60
        window = {"five_hour": {"utilization": 0.4, "resets_at": now + 3600}}
        path = self.home / "state" / "claude-usage.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "a2": {"windows": window, "updated": legacy_at},
            "a3": {"windows": window, "updated": fresh_at, "observed_at": observed_at},
            "a4": {"windows": window},
        }), encoding="utf-8")

        loaded = accounts.load_usage("claude")
        self.assertEqual(loaded["a2"]["observed_at"], legacy_at)
        self.assertEqual(loaded["a3"]["observed_at"], observed_at)  # untouched, not the newer updated
        self.assertNotIn("observed_at", loaded["a4"])
        # Persisted once: the file itself carries the backfill, `updated` unmoved.
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(stored["a2"]["observed_at"], legacy_at)
        self.assertEqual(stored["a2"]["updated"], legacy_at)
        # A second load changes nothing.
        self.assertEqual(accounts.load_usage("claude")["a2"]["observed_at"], legacy_at)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["a2"]["updated"], legacy_at)
        # _age uses the backfilled observation; the snapshot shows figures again.
        self.assertAlmostEqual(usage_view._age(loaded["a2"], now), 7200, delta=1)
        with patch.object(usage_view, "refresh_antigravity", lambda *args, **kwargs: None), \
                patch.object(usage_view, "refresh_codex", lambda *args, **kwargs: None):
            rows = {item["account"]: item for item in usage_view.snapshot(load_config(), refresh=True)["accounts"]}
        self.assertEqual(rows["a2"]["updated_at"], int(legacy_at))
        self.assertEqual(rows["a2"]["windows"][0]["left_percent"], 60.0)
        self.assertIsNone(rows["a4"]["updated_at"])
        self.assertIsNone(rows["a4"]["windows"][0]["left_percent"])

    def test_count_active_falls_back_to_status_runner_pid(self):
        # ACCT-23: no runner.pid file, but status.json names a live runner.
        from cli_subagents.fsutil import process_start_time

        folder = jobs.jobs_dir() / "fallback-job"
        folder.mkdir(parents=True)
        now = time.time()
        (folder / "status.json").write_text(json.dumps({
            "job_id": "fallback-job", "runtime": "codex", "state": "running", "account": "primary",
            "created_at": now, "updated_at": now - 3600,  # stale: the alive check must run
            "runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid()),
        }), encoding="utf-8")
        (folder / "spec.json").write_text("{}", encoding="utf-8")
        counts = limits.count_active(now)
        self.assertEqual(counts.total, 1)
        self.assertEqual(counts.on_account("codex", "primary"), 1)

    def test_codex_refresh_applies_changed_content_at_same_mtime(self):
        # ACCT-20: equal observed_at with different windows is not discarded.
        codex_home = self.root / "codex"
        (self.home / "config.toml").write_text(f'[codex]\nprimary = {json.dumps(str(codex_home))}\n', encoding="utf-8")
        path = self.rollout(codex_home, 20.0, day="16")
        stamp = 1_700_000_000.0
        os.utime(path, (stamp, stamp))
        config = load_config()
        usage_view.refresh_codex(config)
        record = accounts.load_usage("codex")["primary"]
        self.assertAlmostEqual(record["windows"]["five_hour"]["utilization"], 0.20)
        self.rollout(codex_home, 80.0, day="16")  # same path, different content
        os.utime(path, (stamp, stamp))
        usage_view.refresh_codex(config)
        record = accounts.load_usage("codex")["primary"]
        self.assertAlmostEqual(record["windows"]["five_hour"]["utilization"], 0.80)

    def test_codex_refresh_retries_when_rollout_changes_during_read(self):
        # ACCT-20: stat before reading, re-stat after; a change retries once
        # and observed_at binds to the content actually read.
        from cli_subagents.runtimes.codex import last_rate_limits as real_last_rate_limits

        codex_home = self.root / "codex"
        (self.home / "config.toml").write_text(f'[codex]\nprimary = {json.dumps(str(codex_home))}\n', encoding="utf-8")
        path = self.rollout(codex_home, 20.0, day="16")
        stamp = 1_700_000_000.0
        os.utime(path, (stamp, stamp))
        calls = []

        def flaky(p):
            calls.append(p)
            if len(calls) == 1:
                with open(p, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
                        "primary": {"used_percent": 80.0, "window_minutes": 300,
                                    "resets_at": time.time() + 3600}}}}) + "\n")
                os.utime(p, (stamp + 100, stamp + 100))
                return {"primary": {"used_percent": 20.0, "window_minutes": 300,
                                     "resets_at": time.time() + 3600}}
            return real_last_rate_limits(p)

        with patch("cli_subagents.runtimes.codex.last_rate_limits", flaky):
            usage_view.refresh_codex(load_config())
        self.assertEqual(len(calls), 2)
        record = accounts.load_usage("codex")["primary"]
        self.assertAlmostEqual(record["windows"]["five_hour"]["utilization"], 0.80)
        self.assertAlmostEqual(record["observed_at"], stamp + 100, delta=1)

    def test_stale_data_shows_its_age_and_unknown_accounts_are_left_out(self):
        (self.home / "config.toml").write_text(
            f'[claude]\nprimary = {json.dumps(str(self.primary))}\n[[claude.accounts]]\nname = "a2"\nhome = {json.dumps(str(self.root / "a2"))}\n'
            f'[[claude.accounts]]\nname = "spare"\nhome = {json.dumps(str(self.root / "spare"))}\nfallback = true\n',
            encoding="utf-8",
        )
        accounts.record_rate_limit_event("claude", "a2", {"rateLimitType": "five_hour", "utilization": 0.4, "resetsAt": time.time() + 600})
        data = accounts.load_usage("claude")
        data["a2"]["observed_at"] = time.time() - 7200
        (self.home / "state" / "claude-usage.json").write_text(json.dumps(data), encoding="utf-8")
        line = usage_view.room_line(load_config(), ["claude"])
        self.assertIn("a2 60% left", line)
        self.assertIn("as of 2 h ago", line)
        self.assertIn("spare fallback", line)
        self.assertNotIn("primary", line)

    def test_runtime_without_usage_says_so(self):
        (self.home / "config.toml").write_text(f'[claude]\nprimary = {json.dumps(str(self.primary))}\n', encoding="utf-8")
        self.assertEqual(usage_view.room_line(load_config(), ["claude"]), "Room: Claude 1 account (no usage data)")

    def test_start_result_carries_the_room_line(self):
        (self.home / "config.toml").write_text(f'[claude]\nprimary = {json.dumps(str(self.primary))}\n', encoding="utf-8")
        result = tools.call("subagent_start", {"runtime": "claude", "prompt": "x", "cwd": str(self.project)})
        self.assertIn("Room: Claude", result["room"])
        jobs.wait_for(result["job_id"], 60)


if __name__ == "__main__":
    unittest.main()
