"""[[model_rules]] and soft_model_limits: a wrong model and effort pair is refused before the start, with the right one
in the message; the user's words let it through; what an account offers stays hard; without rules nothing changes."""

import os
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import cli, jobs, limits, model_rules, pick, tools
from cli_subagents.config import Account, load_config, save_config
from cli_subagents.fsutil import read_json
from cli_subagents.runner import Runner

WORDS = "user said: sonnet, fable, opus, haiku and vendor/two may run at high and max"
RULES = """
[[model_rules]]
models = ["sonnet"]
efforts = ["medium"]
instead = "opus at high"

[[model_rules]]
models = ["opus"]
efforts = ["medium", "high"]

[[model_rules]]
models = ["haiku"]

[[model_rules]]
models = ["fable"]
efforts = []
instead = "opus at high"

[[model_rules]]
models = ["*"]
efforts = ["low", "medium", "high"]
"""


class RulesHome(TempHome):
    """Real admission; the runner isn't spawned, so no worker runs unless a test runs it."""

    rules = RULES

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(limits, "_available_runtime", return_value=False))
        self.spawn = self.enterContext(patch.object(jobs, "spawn_detached", return_value=os.getpid()))
        self.enterContext(patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.primary)}))
        self.configure(self.rules)

    def configure(self, text, change=None):
        (self.home / "config.toml").write_text(text, encoding="utf-8")
        config = load_config()
        for name, runtime in config.runtimes.items():
            runtime.primary = self.primary if name == "claude" else self.root / name
            runtime.primary.mkdir(exist_ok=True)
            runtime.include_primary = True
            runtime.max_jobs_per_account = 50
        if change:
            change(config)
        save_config(config)

    def start(self, model=None, effort=None, runtime="claude", **options):
        status = jobs.create_job(runtime=runtime, prompt="task", cwd=str(self.project), model=model, effort=effort,
                                 access="read", **options)
        spec = jobs.read_spec(status["job_id"])
        return status, (spec.model, spec.effort)

    def refused(self, model=None, effort=None, runtime="claude", error=model_rules.ModelRuleError, **options):
        before = len(list((self.home / "jobs").glob("*")))
        with self.assertRaises(error) as caught:
            self.start(model, effort, runtime, **options)
        self.assertEqual(len(list((self.home / "jobs").glob("*"))), before, "a refused start leaves no job")
        return str(caught.exception)

    def stop(self, job, session="11111111-1111-4111-8111-111111111111", account="primary"):
        jobs.update_status(job, state="done", outcome="success", account=account, session_id=session,
                           attempts=[{"account": account, "session_id": session}])
        (jobs.job_dir(job) / "runner.pid").unlink(missing_ok=True)


class PairTests(RulesHome):
    def test_right_pairs_start(self):
        for runtime, model, effort in (
            ("claude", "sonnet", "medium"), ("claude", "claude-sonnet-5-6", "medium"), ("claude", "opus", "medium"),
            ("claude", "opus[1m]", "high"), ("claude", "claude-opus-5-6", "HIGH"), ("claude", "haiku", None),
            ("claude", "haiku", "max"), ("claude", "vendor/some-model", "high"), ("codex", "gpt-6-luna", "low"),
            ("antigravity", "gemini-4-neon-high", None), ("antigravity", "claude-opus-5-5-high", None),
        ):
            with self.subTest(model=model, effort=effort):
                status, pair = self.start(model, effort, runtime)
                self.assertEqual(pair[0], model)
                self.assertEqual(status["limit_notes"], [])

    def test_wrong_pairs_are_refused_with_the_right_one(self):
        for runtime, model, effort, *expected in (
            ("claude", "sonnet", "high", "don't run sonnet at high", "Use effort medium.", "Or use opus at high."),
            ("claude", "us.anthropic.claude-sonnet-5-6-v1:0", "low", "at low", "effort medium"),
            ("claude", "opus", "low", "Use effort medium or high."),
            ("claude", "claude-opus-5-6[1m]", "xhigh", "at xhigh"),
            ("claude", "fable", "high", "for starts they ask for themselves", "Use opus at high."),
            ("claude", "claude-fable-5-1", None, "for starts they ask for themselves"),
            ("codex", "gpt-6.3-astra", "max", "at max", "low, medium or high"),
            ("antigravity", "claude-opus-5-5-low", None, "at low",
             "Use model claude-opus-5-5-medium or claude-opus-5-5-high."),
            ("antigravity", "claude-sonnet-4-6", "medium", "an effort of its own"),
            ("antigravity", "claude-sonnet-4-6", None, "an effort of its own"),
        ):
            with self.subTest(model=model, effort=effort):
                message = self.refused(model, effort, runtime)
                for text in (*expected, "override_model=<their words>"):
                    self.assertIn(text, message)
                self.assertLess(len(message), 330)

    def test_antigravity_is_judged_by_the_effort_it_would_run_at(self):
        # csa rewrites the ID to a named lower effort, and can't rewrite it to xhigh.
        self.assertIn("at low", self.refused("claude-opus-5-5-high", "low", "antigravity"))
        self.start("claude-opus-5-5-high", "xhigh", "antigravity")

    def test_missing_parts_are_filled_in_or_asked_for(self):
        self.assertEqual(self.start("sonnet")[1], ("sonnet", "medium"))
        for arguments, expected in ((("opus", None), "Name the effort"), ((None, "high"), "names no model"),
                                    (("default", "high"), "says only default"), (("best", None), "Name the model")):
            with self.subTest(arguments=arguments):
                message = self.refused(*arguments)
                self.assertIn(expected, message)
                self.assertIn("No override replaces that", message)
        self.configure(RULES, lambda config: setattr(config.runtime("claude"), "default_model", "sonnet"))
        self.assertEqual(self.start()[1], ("sonnet", "medium"))
        self.assertIn("don't run sonnet at high", self.refused(None, "high"))
        self.configure('[[model_rules]]\nmodels = ["opus"]\nefforts = ["medium", "high"]\ndefault = "high"\n')
        self.assertEqual(self.start("opus")[1], ("opus", "high"))

    def test_the_most_specific_kind_of_name_wins(self):
        self.configure('[[model_rules]]\nmodels = ["*"]\nefforts = ["low"]\n'
                       '[[model_rules]]\nmodels = ["claude-opus-5-5"]\nefforts = []\n'
                       '[[model_rules]]\nmodels = ["claude-opus-5-6"]\nefforts = ["high"]\n')
        self.assertIn("ask for themselves", self.refused("claude-opus-5-5", "low"))
        self.start("claude-opus-5-6", "high")
        self.assertIn("at high", self.refused("sonnet", "high"))
        # An alias never slips past the rules written for its IDs; the first of them decides.
        self.assertIn("ask for themselves", self.refused("opus", "low"))

    def test_every_way_in_is_checked(self):
        for client, runtime, model in (("claude-code", "codex", "gpt-6-luna"), ("codex", "claude", "sonnet"),
                                       ("antigravity", "claude", "sonnet"), ("other", "opencode", "vendor/m#max")):
            with self.subTest(client=client), self.assertRaisesRegex(ValueError, f"don't run {model.partition('#')[0]} at max"), \
                    patch("cli_subagents.runtimes.opencode.OpenCodeRuntime.find_binary", return_value=["opencode"]):
                tools._call("subagent_start", {"prompt": "x", "cwd": str(self.project), "runtime": runtime, "model": model,
                                               "effort": "max", "access": "read"}, client=client)
        with patch("sys.stderr") as stderr:
            self.assertNotEqual(cli.main(["start", "--cwd", str(self.project), "--model", "sonnet", "--effort", "high",
                                          "task"]), 0)
        self.assertIn("Use effort medium", "".join(str(call.args[0]) for call in stderr.write.call_args_list))

    def test_without_rules_nothing_changes(self):
        for text in ("", 'job_retention_days = 7\n'):
            self.configure(text)
            for model, effort in ((None, None), (None, "max"), ("sonnet", "high"), ("fable", "xhigh"), ("opus", None)):
                with self.subTest(model=model, effort=effort):
                    status, pair = self.start(model, effort)
                    self.assertEqual((pair, status["limit_notes"]), ((model, effort), []))


class OverrideTests(RulesHome):
    def test_the_users_words_let_a_start_through_and_are_recorded(self):
        for model, effort in (("sonnet", "high"), ("fable", "max"), ("fable", None)):
            with self.subTest(model=model, effort=effort):
                status, pair = self.start(model, effort, override_model=WORDS)
                self.assertEqual(pair, (model, effort))
                self.assertEqual(read_json(jobs.job_dir(status["job_id"]) / "spec.json")["override_model"], WORDS)
                self.assertIn("outside the user's model rules; override_model let it through", status["limit_notes"][0])
        with self.assertRaisesRegex(ValueError, "override_model must be"):
            self.start("sonnet", "high", override_model="  ")

    def test_the_other_options_never_lift_a_rule_whatever_they_say(self):
        for words in ({"override": "start 4 more, but never use Opus at max"}, {"override": "opus at max for this"},
                      {"override_spend": "opus at max, whatever it costs"}):
            with self.subTest(words=words):
                self.assertIn("override_model=<their words> (flag --override-model)", self.refused("opus", "max", **words))
        self.start("opus", "max", override_model="yes, that one")

    def test_words_dont_replace_naming_the_model_and_effort(self):
        for model, effort in (("opus", None), (None, "max")):
            self.assertIn("Name the", self.refused(model, effort, override_model=WORDS))

    def test_only_override_model_lifts_an_accounts_own_model_list(self):
        self.account(models=["vendor/one"], soft_model_limits=True)
        for words in ({"override": "vendor/two at high"}, {"override_spend": "vendor/two at high"}):
            message = self.refused("vendor/two", "high", account="other", error=limits.LimitError, **words)
            self.assertIn("override_model=<their words>", message)

    def test_override_model_lifts_no_job_cap(self):
        self.configure(RULES, lambda config: setattr(config, "max_jobs", 1))
        self.start("opus", "high")
        message = self.refused("opus", "max", override_model="opus at max for this", error=limits.LimitError)
        self.assertIn("start again with override=<their words>", message)
        self.start("opus", "max", override_model="opus at max for this", override="and start one more")

    def test_an_override_for_a_right_pair_adds_no_note(self):
        self.assertEqual(self.start("sonnet", "medium", override_model=WORDS)[0]["limit_notes"], [])

    def account(self, **values):
        def change(config):
            config.runtime("claude").accounts.append(Account("other", self.root / "other", explicit_only=True, **values))
        self.configure(RULES, change)

    def test_what_the_account_offers_stays_hard(self):
        self.account(models=["sonnet"], max_effort="medium")
        for model, effort in (("fable", "high"), ("sonnet", "high")):
            message = self.refused(model, effort, account="other")
            self.assertIn("No override lifts this", message)
            self.assertNotIn("=<their words>", message)
        message = self.refused("fable", "high", account="other", override_model=WORDS, error=limits.LimitError)
        self.assertIn("allows model 'fable'", message)
        self.assertIn("No override lifts this", message)
        status, _ = self.start("sonnet", "high", account="other", override_model=WORDS)
        self.assertEqual(status["assigned_effort"], "medium")

    def test_a_plan_preset_stays_hard_also_on_a_soft_account(self):
        self.account(plan="free", max_effort="low", soft_model_limits=True)
        self.assertEqual(self.start("haiku", "max", account="other")[0]["assigned_effort"], "low")
        self.assertEqual(self.start("haiku", "max", account="other", override="one more", override_model=WORDS)[0]["assigned_effort"], "medium")
        self.account(plan="free", max_effort="high", soft_model_limits=True)
        self.assertEqual(self.start("haiku", "max", account="other", override="one more", override_model=WORDS)[0]["assigned_effort"], "high")

    def test_the_users_own_account_limits_can_be_lifted(self):
        self.account(models=["vendor/one"], max_effort="high", soft_model_limits=True)
        message = self.refused("vendor/two", "high", account="other", error=limits.LimitError)
        self.assertIn("allowed: vendor/one", message)
        self.assertIn("your user's own rule", message)
        status, pair = self.start("vendor/two", "max", account="other", override_model=WORDS)
        self.assertEqual((pair, status["assigned_effort"]), (("vendor/two", "max"), "max"))
        runner = Runner(status["job_id"])
        runner.run()
        done = jobs.read_status(status["job_id"])
        self.assertEqual(done["outcome"], "success", done)
        self.assertEqual(done["attempts"][-1]["effective_effort"], "max")

    def test_an_account_with_one_model_and_one_effort_fills_in_both(self):
        def change(config):
            config.runtime("claude").accounts.append(
                Account("other", self.root / "other", explicit_only=True, models=["vendor/one"], soft_model_limits=True))
        self.configure('[[model_rules]]\nmodels = ["vendor/*"]\nefforts = ["high"]\n', change)
        self.assertEqual(self.start(account="other")[1], ("vendor/one", "high"))
        self.assertIn("at max", self.refused(None, "max", account="other"))
        # The same list on an account that doesn't opt in, with no rules, keeps its old behaviour.
        self.configure("", lambda config: config.runtime("claude").accounts.append(
            Account("other", self.root / "other", explicit_only=True, models=["vendor/one"])))
        self.assertEqual(self.start(account="other")[1], (None, None))


class ContinuationTests(RulesHome):
    def continued(self, job, **options):
        self.stop(job)
        return self.start(options.pop("model", None), options.pop("effort", None), resume_job=job, **options)

    def test_a_conversation_keeps_its_pair_also_when_a_rule_came_later(self):
        self.configure("")
        first, _ = self.start("sonnet", "high")
        unnamed, _ = self.start()
        self.configure(RULES)
        status, pair = self.continued(first["job_id"])
        self.assertEqual((pair, status["override_model"]), (("sonnet", "high"), None))
        self.assertEqual(self.continued(unnamed["job_id"])[1], (None, None))
        self.stop(status["job_id"])
        reply = tools.continue_job(status["job_id"], "go on")
        self.assertEqual(jobs.read_spec(reply["new_job"]["job_id"]).effort, "high")

    def test_a_changed_pair_needs_its_own_words(self):
        first, _ = self.start("sonnet", "high", override_model=WORDS)
        self.stop(first["job_id"])
        self.assertIn("at max", self.refused("sonnet", "max", resume_job=first["job_id"]))
        self.assertIn("ask for themselves", self.refused("fable", None, resume_job=first["job_id"]))
        self.assertEqual(self.start("sonnet", "medium", resume_job=first["job_id"])[1], ("sonnet", "medium"))

    def test_words_on_the_continuation_allow_the_change(self):
        first, _ = self.start("sonnet", "medium")
        status, pair = self.continued(first["job_id"], effort="max", override_model=WORDS)
        self.assertEqual((pair, status["override_model"]), (("sonnet", "max"), WORDS))

    def test_inherited_words_cover_only_the_pair_the_user_asked_for(self):
        def change(config):
            config.runtime("claude").accounts.append(Account(
                "other", self.root / "other", explicit_only=True, models=["vendor/one"], soft_model_limits=True))
        self.configure("", change)  # no rules: only the account's own list decides
        first, _ = self.start("vendor/two", "high", account="other", override_model=WORDS)
        self.stop(first["job_id"], account="other")
        options = {"account": "other", "resume_job": first["job_id"]}
        self.assertIn("allows model 'vendor/three'",
                      self.refused("vendor/three", "high", error=limits.LimitError, **options))
        status, pair = self.start(**options)
        self.assertEqual((pair, status["override_model"]), (("vendor/two", "high"), WORDS))

    def test_an_antigravity_job_continues_and_a_wrong_new_model_is_refused(self):
        first, _ = self.start("claude-opus-5-5-high", None, "antigravity")
        self.stop(first["job_id"])
        self.assertIn("at low", self.refused("claude-opus-5-5-low", None, "antigravity", resume_job=first["job_id"]))
        self.assertEqual(self.start(None, None, "antigravity", resume_job=first["job_id"])[1],
                         ("claude-opus-5-5-high", "high"))


class FailoverTests(RulesHome):
    """The effort cap of the account a job lands on must not turn an allowed pair into a refused one."""

    def configure_two(self, **second):
        def change(config):
            runtime = config.runtime("claude")
            runtime.include_primary = False
            runtime.accounts = [Account("a1", self.root / "a1"), Account("a2", self.root / "a2", **second)]
        self.configure('[[model_rules]]\nmodels = ["opus"]\nefforts = ["high"]\n'
                       '[[model_rules]]\nmodels = ["sonnet"]\nefforts = ["medium", "high"]\n', change)

    def run_limited(self, model, **options):
        with patch.dict(os.environ, {"FAKE_CLAUDE_LIMITED": "a1"}):
            status, _ = self.start(model, "high", **options)
            Runner(status["job_id"]).run()
        return jobs.read_status(status["job_id"])

    def test_failover_skips_an_account_whose_cap_breaks_the_rule(self):
        self.configure_two(max_effort="medium")
        done = self.run_limited("opus")
        self.assertNotEqual(done["outcome"], "success", done)
        self.assertTrue(any("model rules don't allow that" in (attempt.get("message") or "")
                            for attempt in done["attempts"]), done["attempts"])
        self.assertFalse(any(attempt["account"] == "a2" and not attempt.get("before_start") for attempt in done["attempts"]))

    def test_failover_goes_on_where_the_lowered_effort_is_allowed(self):
        self.configure_two(max_effort="medium")
        done = self.run_limited("sonnet")
        self.assertEqual((done["outcome"], done["account"]), ("success", "a2"), done)

    def test_admission_passes_over_such_an_account_and_refuses_when_pinned(self):
        self.configure_two(max_effort="medium")
        self.assertIn("runs opus at medium at most", self.refused("opus", "high", account="a2", error=limits.LimitError))
        status, _ = self.start("opus", "high", account="a2", override_model=WORDS)
        self.assertEqual(status["assigned_effort"], "medium")

    def test_codex_running_max_lower_is_checked_too(self):
        self.configure('[[model_rules]]\nmodels = ["gpt-*"]\nefforts = ["high", "max"]\n')
        lowered = patch("cli_subagents.runtimes.codex.CodexRuntime.fit_effort", return_value=("xhigh", "lowered"))
        with lowered:
            self.assertIn("at xhigh at most", self.refused("gpt-6-luna", "max", "codex"))


class HelperTests(RulesHome):
    def test_a_helper_is_checked_and_does_not_inherit_the_words(self):
        self.configure("max_depth = 2\n" + RULES)
        parent, _ = self.start("sonnet", "high", override_model=WORDS)
        jobs.update_status(parent["job_id"], state="running")
        with patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent["job_id"]}):
            self.assertIn("at high", self.refused("sonnet", "high"))
            self.assertEqual(self.start("sonnet")[1], ("sonnet", "medium"))


    def as_helper(self):
        parent, _ = self.start("haiku", "high")
        jobs.update_status(parent["job_id"], state="running")
        return patch.dict(os.environ, {"CLI_SUBAGENTS_DEPTH": "1", "CLI_SUBAGENTS_JOB_ID": parent["job_id"]})

    def test_a_job_may_not_start_a_model_kept_from_helpers(self):
        rules = RULES.replace('models = ["opus"]\n', 'models = ["opus"]\nhelpers = false\n')
        self.configure("max_depth = 2\n" + rules)
        self.assertEqual([rule.helpers for rule in load_config().model_rules], [True, False, True, True, True])
        self.start("opus", "high")  # the main session may
        with self.as_helper():
            for effort in ("high", "max", None):
                message = self.refused("opus", effort)
                for text in ("don't let a job that csa started start opus itself", "Start another model, do the work yourself, "
                             "or report that it needs opus", "override_model=<their words> (flag --override-model)"):
                    self.assertIn(text, message)
            self.refused("opus", "high", override="opus at high", override_spend="opus at high")
            self.assertIn("Name the effort", self.refused("opus", override_model="user said: Opus may help here"))
            status, pair = self.start("opus", "high", override_model="user said: Opus may help here")
            self.assertIn("override_model let it through", status["limit_notes"][0])
            self.start("sonnet", "medium")
            # Its own helper, once allowed, goes on.
            self.stop(status["job_id"])
            self.assertEqual(self.start(resume_job=status["job_id"])[1], pair)

    def test_a_rule_for_everything_else_can_keep_all_other_models_from_helpers(self):
        self.configure('max_depth = 2\n[[model_rules]]\nmodels = ["haiku"]\n[[model_rules]]\nmodels = ["*"]\nhelpers = false\n')
        self.start("opus", "max")
        with self.as_helper():
            self.start("haiku", "low")
            self.assertIn("start vendor/one itself", self.refused("vendor/one", "low"))


class ConfigTests(RulesHome):
    def test_typos_are_errors(self):
        for text, message in (
            ('[[model_rules]]\nefforts = ["high"]\n', "needs models"),
            ('[[model_rules]]\nmodels = []\n', "needs models"),
            ('[[model_rules]]\nmodels = "opus"\n', "models must be a list"),
            ('[[model_rules]]\nmodels = ["opus"]\neffort = ["high"]\n', "unknown keys effort"),
            ('[[model_rules]]\nmodels = ["opus"]\nefforts = ["hihg"]\n', "no effort named 'hihg'"),
            ('[[model_rules]]\nmodels = ["opus"]\nefforts = ["high"]\ndefault = "low"\n', "isn't one of its efforts"),
            ('[[model_rules]]\nmodels = ["opus"]\ninstead = 3\n', "instead must be text"),
            ('[[model_rules]]\nmodels = ["opus"]\nhelpers = "no"\n', "helpers must be true or false"),
            ('[model_rules]\nmodels = ["opus"]\n', "must be a list of tables"),
            ('[[claude.accounts]]\nname = "x"\nsoft_model_limits = "yes"\n', "soft_model_limits must be true or false"),
        ):
            (self.home / "config.toml").write_text(text, encoding="utf-8")
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                load_config()


class PickTests(RulesHome):
    def test_pick_says_when_a_pair_needs_the_users_words(self):
        path = self.root / "pick.toml"
        path.write_text('[groups]\nall = ["/nowhere"]\n[tiers.high]\neffort = "high"\n[tiers.max]\neffort = "max"\n'
                        '[pools.opus]\nruntime = "claude"\nmodel = "opus"\n[order.all]\nhigh = ["opus"]\nmax = ["opus"]\n',
                        encoding="utf-8")
        chosen = {tier: pick.choose(pick.load(path), load_config(), group="all", tier=tier, kind=None,
                                    caller=pick.Caller("codex")) for tier in ("high", "max")}
        self.assertEqual(chosen["high"]["options"][0]["notes"], [])
        option = chosen["max"]["options"][0]
        self.assertIn("don't run opus at max", option["notes"][0])
        self.assertNotIn("override", option["start"])
        self.configure('max_depth = 2\n[[model_rules]]\nmodels = ["opus"]\nhelpers = false\n')
        notes = {who: pick.choose(pick.load(path), load_config(), group="all", tier="high", kind=None,
                                  caller=pick.Caller("codex", **given))["options"][0]["notes"]
                 for who, given in {"main": {}, "subagent": {"subagent": True}, "worker": {"worker": True, "depth": 1}}.items()}
        self.assertEqual((notes["main"], notes["subagent"]), ([], []))
        self.assertIn("don't let a job that csa started start opus", notes["worker"][0])


if __name__ == "__main__":
    import unittest

    unittest.main()
