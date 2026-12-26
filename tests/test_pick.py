"""`csa pick`: the order is the user's, and everything csa adds to it (room, account, start line) is checked here."""

import contextlib
import io
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, cli, jobs, pick
from cli_subagents.fsutil import process_start_time

CSA = """
max_depth = 2
[claude]
primary = {primary}
usage_ceiling = 1.0
primary_max_jobs = 2
[[claude.accounts]]
name = "second"
home = {second}
explicit_only = true
[[claude.accounts]]
name = "small"
home = {small}
explicit_only = true
[codex]
primary = {codex}
usage_ceiling = 1.0
max_jobs = 2
[[codex.accounts]]
name = "spare"
home = {spare}
fallback = true
models = ["gpt-small"]
[antigravity]
primary = {agy}
primary_max_jobs = 3
[[antigravity.pools]]
name = "deep"
models = ["gemini-deep-*"]
per_account = 1
"""
PICK = """
fallback = "Ask the user"
[groups]
shop = [{shop}]
hobby = [{hobby}]
[tiers.low]
effort = "high"
agent = "helper-low"
[tiers.high]
effort = "high"
agent = "helper-high"
[tiers.max]
effort = "max"
native = false
note = "Only when the user says so."
[pools.farm]
label = "Build farm"
start = "farm submit --effort {{effort}}"
notes = ["shop work only"]
[pools.opus]
label = "Opus"
runtime = "claude"
accounts = ["primary", "second"]
account_order = "first_reset"
model = "claude-opus-5-6"
[pools.small]
label = "Opus, small plan"
runtime = "claude"
accounts = ["small"]
model = "claude-opus-5-6"
[pools.big]
label = "Big GPT"
runtime = "codex"
accounts = ["primary"]
model = "gpt-big"
keep_below = 15
keep_for = ["debug"]
notes = [{{ date = 2026-10-31, text = "commit every step" }}]
[pools.spare]
label = "Small GPT"
runtime = "codex"
accounts = ["spare"]
model = "gpt-small"
[pools.deep]
label = "Deep"
runtime = "antigravity"
model = "gemini-deep-{{effort}}"
[pools.loop]
label = "Loop"
runtime = "codex"
accounts = ["primary"]
model = "gpt-big"
reserved_for = "main"
[models."gemini-deep-{{effort}}"]
notes = ["short jobs only"]
[order.shop]
low = ["spare", "opus"]
high = ["farm", "opus", "big", "small"]
[order.hobby]
low = ["spare"]
high = ["opus", "big", "deep", "small"]
max = ["big", "opus"]
[[kinds.debug]]
groups = ["hobby"]
first = ["big", "deep"]
[[kinds.debug]]
note = "Follow the row."
[[kinds.ui]]
without = ["farm", "deep"]
[[kinds.research]]
order = ["big"]
access = "read"
fallback = "Search yourself"
[[kinds.orchestrate]]
order = ["loop"]
"""
ACCOUNT = {"primary": "acct-1", "second": "acct-2", "small": "acct-1"}  # one login holds two seats
ORG = {"primary": "org-big", "second": "org-big", "small": "org-small"}


class PickTests(TempHome):
    def setUp(self):
        super().setUp()
        self.homes = {name: self.root / "homes" / name for name in ("second", "small", "codex", "spare", "agy")}
        self.homes["primary"] = self.primary
        for home in self.homes.values():
            home.mkdir(parents=True, exist_ok=True)
        for name, account in ACCOUNT.items():
            (self.homes[name] / ".claude.json").write_text(json.dumps({"oauthAccount": {
                "accountUuid": account, "organizationUuid": ORG[name], "emailAddress": "same@example.com"}}), encoding="utf-8")
        self.shop, self.hobby = self.root / "shop", self.root / "hobby"
        self.shop.mkdir()
        self.hobby.mkdir()
        quoted = {name: json.dumps(str(path)) for name, path in {**self.homes, "shop": self.shop, "hobby": self.hobby}.items()}
        (self.home / "config.toml").write_text(CSA.format(**quoted), encoding="utf-8")
        self.quoted = quoted
        self.write_pick(PICK.format(**quoted))
        os.environ["CLAUDECODE"] = "1"
        self.sign_in("primary")

    def write_pick(self, text):
        (self.home / "pick.toml").write_text(text, encoding="utf-8")

    def sign_in(self, name):
        """What the Claude desktop app passes its session: account and organization of the current sign-in."""
        os.environ.update(CLAUDE_CODE_ACCOUNT_UUID=ACCOUNT[name], CLAUDE_CODE_ORGANIZATION_UUID=ORG[name],
                          CLAUDE_CODE_USER_EMAIL="same@example.com")

    def become(self, app):
        for key in ("CLAUDECODE", "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ORGANIZATION_UUID", "CLAUDE_CODE_USER_EMAIL"):
            os.environ.pop(key, None)
        if app == "codex":
            os.environ.update(CODEX_THREAD_ID="t", CODEX_HOME=str(self.homes["codex"]))
        elif app == "antigravity":
            os.environ["ANTIGRAVITY_AGENT"] = "1"

    def usage(self, runtime, account, used, *, hours=24.0, age=0.0, window="seven_day", **more):
        now = time.time()
        accounts.update_usage(runtime, account, windows={window: {"utilization": used, "resets_at": now + hours * 3600}},
                              observed_at=now - age, **more)

    def run_csa(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["pick", *argv])
        self.assertEqual(err.getvalue(), "")
        return code, out.getvalue()

    def answer(self, tier="high", kind=None, group="hobby", *more):
        code, out = self.run_csa("--tier", tier, "--group", group, "--json", *(["--kind", kind] if kind else []), *more)
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def order(self, *args):
        """Every pool of the answer in order, roomy ones first, with its account."""
        answer = self.answer(*args)
        return [(item["pool"], item["account"]) for item in answer["options"]]

    def pools(self, *args):
        return list(dict.fromkeys(pool for pool, _ in self.order(*args)))

    # Order -------------------------------------------------------------------

    def test_every_group_tier_and_kind_keeps_the_written_order(self):
        rows = {
            ("shop", "low", None): ["spare", "opus"], ("shop", "high", None): ["farm", "opus", "big", "small"],
            ("hobby", "low", None): ["spare"], ("hobby", "high", None): ["opus", "big", "deep", "small"],
            ("hobby", "max", None): ["big", "opus"],
            ("hobby", "high", "debug"): ["big", "deep", "opus", "small"],
            ("shop", "high", "debug"): ["farm", "opus", "big", "small"],
            ("hobby", "high", "ui"): ["opus", "big", "small"], ("shop", "high", "ui"): ["opus", "big", "small"],
            ("hobby", "high", "research"): ["big"], ("shop", "low", "research"): ["big"],
            ("hobby", "high", "orchestrate"): ["loop"],
        }
        for (group, tier, kind), expected in rows.items():
            with self.subTest(group=group, tier=tier, kind=kind):
                self.assertEqual(self.pools(tier, kind, group), expected)

    def test_an_unknown_kind_gives_the_plain_row_and_says_so(self):
        answer = self.answer("high", "poetry")
        self.assertEqual(answer["options"][0]["pool"], "opus")
        self.assertIn("no kind named 'poetry' (known: debug, ui, research, orchestrate)", answer["notes"][-1])
        self.assertIsNone(answer["kind"])

    def test_a_second_kind_cannot_silently_discard_the_first(self):
        code, out = self.run_csa("--tier", "high", "--group", "shop", "--kind", "ui", "--kind", "debug", "--json")
        self.assertEqual(code, 2)
        self.assertIn("only one --kind", json.loads(out)["message"])

    def test_exact_pool_only_even_when_it_has_no_room(self):
        args = ("high", "debug", "hobby", "--pool", "big")
        answer = self.answer(*args)
        self.assertEqual([item["pool"] for item in answer["options"]], ["big"])
        self.assertIn("ask the user before switching pools", answer["next"])
        accounts.set_cooldown("codex", "primary", time.time() + 7200, "limit")
        answer = self.answer(*args)
        self.assertEqual(answer["options"], [])
        self.assertEqual([item["pool"] for item in answer["no_room"]], ["big"])
        self.assertIn("Ask the user before switching pools", answer["next"])
        self.assertNotIn("take the next", pick.render(answer))
        ordinary = self.answer("high", "debug")
        self.assertEqual(ordinary["options"][0]["pool"], "deep")
        self.assertIn("ask before switching", ordinary["next"])
        self.assertIn("Otherwise start 1", ordinary["next"])

    def test_named_pool_cannot_bypass_the_order_or_caller_reservations(self):
        for kind, pool in (("ui", "farm"), ("research", "opus")):
            answer = self.answer("high", kind, "shop", "--pool", pool)
            self.assertEqual((answer["options"], answer["no_room"]), ([], []))
            self.assertIn("isn't offered", answer["next"])
            self.assertNotIn("Search yourself", answer["next"])
        os.environ["CLI_SUBAGENTS_DEPTH"] = "1"
        self.assertEqual(self.pools("high", "orchestrate", "hobby", "--pool", "loop"), [])

    def test_unknown_or_repeated_pool_never_falls_back(self):
        for args in (("--pool", "bigger"), ("--pool", "big", "--pool", "small")):
            code, out = self.run_csa("--tier", "high", "--group", "hobby", "--json", *args)
            self.assertEqual(code, 2)
            self.assertNotIn("options", json.loads(out))

    def test_a_kind_sets_its_access(self):
        answer = self.answer("high", "research")
        self.assertIn("--access read", answer["options"][0]["start"])
        self.assertEqual((answer["access"], answer["access_open"]), ("read", False))
        self.assertNotIn("--access", answer["next"])

    def test_access_is_a_choice_until_someone_says_it(self):
        answer = self.answer("high", "debug")
        self.assertIn(" --access '<read|edit>' ", answer["options"][0]["start"])
        self.assertEqual((answer["access"], answer["access_open"]), (None, True))
        self.assertIn("start 1 with --access read (only reading) or edit (changes files).", answer["next"])
        for kind in ("debug", "research"):  # the caller's word goes before the kind's
            answer = self.answer("high", kind, "hobby", "--access", "edit")
            self.assertIn("--access edit", answer["options"][0]["start"])
            self.assertEqual((answer["access"], answer["access_open"]), ("edit", False))
        self.assertNotIn("--access", self.answer()["next"])  # a native agent takes no access
        with self.assertRaisesRegex(ValueError, "access must be"):
            jobs.create_job(prompt="task", cwd=str(self.project), start=False, runtime="codex", access=pick.OPEN_ACCESS)

    # Seats and account switches ----------------------------------------------

    def test_the_native_agent_follows_the_app_through_every_account(self):
        expected = {
            "primary": {"primary": "native", "second": "csa run", "small": "csa run"},
            "second": {"primary": "csa run", "second": "native", "small": "csa run"},
            "small": {"primary": "csa run", "second": "csa run", "small": "native"},
        }
        for signed_in, how in expected.items():
            with self.subTest(signed_in=signed_in):
                self.sign_in(signed_in)
                options = [item for item in self.answer()["options"] if item["pool"] in ("opus", "small")]
                self.assertEqual({item["account"]: item["how"] for item in options}, how)
                self.assertEqual(options[-1]["account"], "small")  # native or not, it keeps its place

    def test_start_lines_in_claude_code(self):
        starts = {item["account"]: item["start"] for item in self.answer()["options"] if item["pool"] == "opus"}
        self.assertEqual(starts["primary"], "Agent tool: subagent_type=helper-high, model=opus")
        self.assertEqual(starts["second"], "csa run --watch --runtime claude --account second --model claude-opus-5-6 "
                                           "--effort high --access '<read|edit>' --prompt-file TASK_FILE")

    def test_kind_borrowing_a_claude_pool_keeps_its_unique_same_effort_agent(self):
        config = PICK.format(**self.quoted).replace('low = ["spare"]', 'low = ["light", "external"]') + """
[pools.light]
runtime = "claude"
accounts = ["primary"]
model = "claude-haiku-5-5"
[pools.external]
runtime = "claude"
accounts = ["second"]
model = "provider/model"
[[kinds.visual]]
order = ["opus"]
"""
        self.write_pick(config)
        normal = self.answer("low")["options"][0]
        self.assertEqual(normal["arguments"], {"subagent_type": "helper-low", "model": "haiku"})
        first, second = self.answer("low", "visual")["options"]
        self.assertEqual(first["arguments"], {"subagent_type": "helper-high", "model": "opus"})
        self.assertEqual(first["effort"], "high")
        self.assertEqual(second["arguments"]["model"], "claude-opus-5-6")
        self.assertNotIn("subagent_type", second["arguments"])
        for variant in (
            config.replace('effort = "high"', 'effort = "medium"', 1),
            config.replace('low = ["light", "external"]', 'low = ["light", "opus"]'),
            config.replace("claude-haiku-5-5", "claude-opus-5-5"),
            config.replace('[order.hobby]', '[tiers.extra]\neffort = "high"\nagent = "other"\n[order.hobby]\nextra = ["opus"]'),
        ):
            self.write_pick(variant)
            self.assertEqual(self.answer("low", "visual")["options"][0]["arguments"]["subagent_type"], "helper-low")

    def test_the_week_that_resets_first_goes_first_unless_it_is_nearly_used_up(self):
        self.usage("claude", "primary", 0.5, hours=90)
        self.usage("claude", "second", 0.5, hours=20)
        self.assertEqual(self.order()[:2], [("opus", "second"), ("opus", "primary")])
        self.usage("claude", "second", 0.95, hours=20)
        self.assertEqual(self.order()[:2], [("opus", "primary"), ("opus", "second")])

    def test_a_tier_without_a_native_agent(self):
        answer = self.answer("max")
        self.assertIn("--effort max", answer["options"][0]["start"])
        self.assertEqual([item["account"] for item in answer["options"] if item["pool"] == "opus"], ["second"])
        self.assertIn("this session's own account", answer["no_room"][0]["reason"])

    # Callers -----------------------------------------------------------------

    def test_calls_from_codex(self):
        self.become("codex")
        options = {(item["pool"], item["account"]): item for item in self.answer()["options"]}
        self.assertEqual(options["big", "primary"]["start"], "spawn_agent: model=gpt-big, reasoning_effort=high")
        self.assertEqual(options["opus", "primary"]["start"],
                         "subagent_start: runtime=claude, account=primary, model=claude-opus-5-6, effort=high, access=<read|edit>")

    def test_calls_from_antigravity(self):
        self.become("antigravity")
        with patch.object(accounts, "default_primary", lambda name: self.homes["agy"] / "antigravity-cli"):
            deep = [item for item in self.answer()["options"] if item["pool"] == "deep"]
        self.assertEqual([item["how"] for item in deep], ["native"])
        self.assertTrue(deep[0]["start"].startswith("invoke_subagent (it uses this session's model"))
        self.assertIn("gemini-deep-high", deep[0]["start"])

    def test_a_worker_gets_no_main_session_pools_and_no_native_agent(self):
        os.environ.update(CLI_SUBAGENTS_DEPTH="1", CLI_SUBAGENTS_JOB_ID="job")
        self.assertEqual({item["how"] for item in self.answer()["options"]}, {"subagent_start"})
        answer = self.answer("high", "orchestrate")
        self.assertEqual((answer["options"], answer["no_room"]), ([], []))
        self.assertIn("no pool is listed for this.", answer["next"])
        self.assertIn("Ask the user.", answer["next"])
        self.assertIn("(Claude Code, csa worker)", pick.render(answer))

    def test_the_three_callers_get_what_is_kept_for_them(self):
        """Opus is kept for the main session, the farm for the app, the rest is for everybody."""

        text = PICK.format(**self.quoted)
        for pool, whom in (("farm", "app"), ("opus", "main"), ("small", "main"), ("big", "app")):
            text = text.replace(f"[pools.{pool}]\n", f'[pools.{pool}]\nreserved_for = "{whom}"\n')
        self.write_pick(text.replace('high = ["farm", "opus", "big", "small"]', 'high = ["farm", "opus", "big", "small", "deep"]'))

        def got(*flags):
            answer = self.answer("high", None, "shop", *flags)
            self.assertEqual(answer["no_room"], [])
            return [(item["pool"], item["account"], item["how"]) for item in answer["options"]]

        self.assertEqual(got(), [
            ("farm", None, "command"), ("opus", "primary", "native"), ("opus", "second", "csa run"),
            ("big", "primary", "csa run"), ("small", "small", "csa run"), ("deep", None, "csa run")])
        self.assertEqual(got("--subagent"), [
            ("farm", None, "command"), ("opus", "primary", "native"),
            ("big", "primary", "subagent_start"), ("deep", None, "subagent_start")])
        self.sign_in("small")  # the session's own account counts, whichever pool it is in
        self.assertIn(("small", "small", "native"), got("--subagent"))
        self.assertNotIn("opus", [pool for pool, *_ in got("--subagent")])
        os.environ.update(CLI_SUBAGENTS_DEPTH="1", CLI_SUBAGENTS_JOB_ID="job")
        for flags in ((), ("--subagent",)):  # a csa worker stays one, whatever it says
            self.assertEqual(got(*flags), [("deep", None, "subagent_start")])

    def test_a_native_subagent_is_named_and_gets_no_other_main_session_pool(self):
        self.assertEqual(self.pools("high", "orchestrate"), ["loop"])
        answer = self.answer("high", "orchestrate", "hobby", "--subagent")
        self.assertEqual((answer["options"], answer["no_room"], answer["caller"]), ([], [], "subagent"))
        self.assertIn("(Claude Code, subagent)", pick.render(answer))
        starts = [item["start"] for item in self.answer("high", None, "hobby", "--subagent", "--cwd", str(self.hobby))["options"]]
        self.assertTrue(starts[0].startswith("Agent tool: "), starts)
        self.assertIn(f"cwd={self.hobby}", starts[1])
        self.assertFalse([start for start in starts if "csa run" in start])

    def test_a_worker_at_the_depth_limit_does_the_work_itself(self):
        os.environ.update(CLI_SUBAGENTS_DEPTH="2", CLI_SUBAGENTS_JOB_ID="job")
        answer = self.answer()
        self.assertEqual(answer["options"], [])
        self.assertIn("do the work yourself", answer["next"])

    # Room --------------------------------------------------------------------

    def reasons(self, *args):
        return {(item["pool"], item["account"]): item["reason"] for item in self.answer(*args)["no_room"]}

    def test_pools_without_room_come_last_with_reason_and_reset(self):
        self.usage("claude", "second", 1.0, hours=5)
        accounts.set_cooldown("codex", "primary", time.time() + 7200, "limit")
        answer = self.answer()
        self.assertEqual([(item["pool"], item["account"], item["reason"]) for item in answer["no_room"]],
                         [("opus", "second", "week limit used up"), ("big", "primary", "at its usage limit")])
        self.assertAlmostEqual(answer["no_room"][0]["until"], time.time() + 5 * 3600, delta=60)
        self.assertEqual([item["pool"] for item in answer["options"]], ["opus", "deep", "small"])

    def test_nothing_has_room_still_names_a_next_step(self):
        accounts.set_cooldown("codex", "primary", time.time() + 7200, "limit")
        answer = self.answer("high", "research")
        self.assertEqual(answer["options"], [])
        self.assertIn("ask before switching", answer["next"])
        self.assertIn("Search yourself. First to free up: Big GPT, high, primary, ", answer["next"])
        self.assertIn("Next: nothing has room.", pick.render(answer))

    def test_disabled_missing_model_and_unknown_account(self):
        path = self.home / "config.toml"
        path.write_text(path.read_text(encoding="utf-8").replace('name = "second"', 'name = "second"\nenabled = false'), encoding="utf-8")
        self.write_pick(PICK.format(**self.quoted).replace('model = "gpt-small"', 'model = "gpt-other"')
                        .replace('accounts = ["small"]', 'accounts = ["gone"]'))
        self.assertEqual(self.reasons(), {("opus", "second"): "turned off in csa's config",
                                          ("small", "gone"): "csa has no claude account named 'gone'"})
        self.assertEqual(self.reasons("low"), {("spare", "spare"): "the account doesn't offer gpt-other"})

    def busy(self, **spec):
        job = jobs.create_job(prompt="task", cwd=str(self.project), start=False, **spec)["job_id"]
        jobs.update_status(job, state="running", account=spec.get("account"), runner_pid=os.getpid(),
                           runner_started=process_start_time(os.getpid()))

    def test_all_slots_taken(self):
        self.sign_in("second")
        for _ in range(2):
            self.busy(runtime="claude", account="primary")
            self.busy(runtime="codex", account="primary")
        self.busy(runtime="antigravity", account="primary", model="gemini-deep-high")
        self.assertEqual(self.reasons(), {("opus", "primary"): "2 of 2 job slots taken", ("big", "primary"): "2 of 2 Codex jobs taken",
                                          ("deep", None): "1 of 1 deep jobs taken"})

    def test_a_soft_cap_with_little_left_still_has_room(self):
        path = self.home / "config.toml"
        config = path.read_text(encoding="utf-8")
        for soft, left, blocked in (("true", 0.5, False), ("true", 0.0, True), ("false", 0.5, True)):
            with self.subTest(soft=soft, left=left), \
                    patch.object(pick.spend, "snapshot", return_value={"remaining_usd": left}):
                path.write_text(config.replace(
                    'name = "second"', f'name = "second"\nspend_cap_usd = 5\nsoft_spend_caps = {soft}'), encoding="utf-8")
                self.assertEqual(self.reasons().get(("opus", "second")), "its spend cap is reached" if blocked else None)

    def test_a_native_agent_ignores_csa_slots_but_not_the_limit(self):
        for _ in range(2):
            self.busy(runtime="claude", account="primary")
        self.assertIn(("opus", "primary"), self.order())
        self.usage("claude", "primary", 1.0)
        self.assertEqual(self.reasons(), {("opus", "primary"): "week limit used up"})

    def test_unknown_and_stale_numbers_may_have_room(self):
        self.usage("codex", "primary", 0.4, age=5 * 3600)
        text = pick.render(self.answer())
        self.assertIn("Opus, high, this session's account (primary) [may have room, usage unknown]", text)
        self.assertIn("Big GPT, high, primary [may have room: 60% of the week left, read 5 h ago] - commit every step (2026-10-31)", text)

    def test_a_window_that_has_reset_counts_as_unknown(self):
        self.usage("codex", "primary", 1.0, hours=-1, age=9 * 3600)
        big = next(item for item in self.answer()["options"] if item["pool"] == "big")
        self.assertIsNone(big["room"]["left_percent"])

    def test_the_rest_of_a_low_pool_is_kept_for_its_kinds(self):
        self.usage("codex", "primary", 0.95)
        self.assertEqual(self.reasons(), {("big", "primary"): "5% left, kept for debug"})
        self.assertEqual(self.pools("high", "debug")[0], "big")

    # Groups ------------------------------------------------------------------

    def test_the_group_comes_from_the_folder(self):
        inner = self.shop / "app" / "src"
        inner.mkdir(parents=True)
        code, out = self.run_csa("--tier", "high", "--cwd", str(inner), "--json")
        answer = json.loads(out)
        self.assertEqual((code, answer["group"]), (0, "shop"))
        self.assertEqual(answer["options"][1]["arguments"].get("cwd"), None if answer["options"][1]["how"] == "native" else str(inner))

    def test_a_worktree_elsewhere_belongs_to_its_repository(self):
        main, tree = self.shop / "repo", self.root / "elsewhere" / "tree"
        entry = main / ".git" / "worktrees" / "tree"
        entry.mkdir(parents=True)
        tree.mkdir(parents=True)
        (main / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (entry / "commondir").write_text("../..\n", encoding="utf-8")
        (entry / "gitdir").write_text(f"{tree / '.git'}\n", encoding="utf-8")
        (tree / ".git").write_text(f"gitdir: {entry}\n", encoding="utf-8")
        self.assertEqual(pick.group_of(pick.load(self.home / "pick.toml"), tree), "shop")

    def test_a_folder_name_that_only_starts_the_same_is_not_inside(self):
        near = self.root / "shopping"
        near.mkdir()
        self.assertIsNone(pick.group_of(pick.load(self.home / "pick.toml"), near))

    def test_an_unknown_folder_asks_for_the_group(self):
        code, out = self.run_csa("--tier", "high", "--cwd", str(self.project))
        self.assertEqual(code, 2)
        self.assertIn("--group with one of: shop, hobby", out)

    def test_a_missing_or_unknown_tier_lists_the_tiers(self):
        for argv in (("--group", "shop"), ("--group", "shop", "--tier", "max")):
            code, out = self.run_csa(*argv)
            self.assertEqual(code, 2)
            self.assertIn("--tier with one of: low, high", out)

    # Setup, output and log ---------------------------------------------------

    def test_no_config_says_how_to_set_it_up_and_its_example_works(self):
        (self.home / "pick.toml").unlink()
        code, out = self.run_csa("--tier", "high")
        self.assertEqual(code, 2)
        self.assertIn("isn't set up", out)
        self.write_pick("\n".join(line.strip() for line in out.splitlines() if line.startswith("  ")))
        code, out = self.run_csa("--tier", "high", "--group", "personal")
        self.assertEqual(code, 0, out)

    def test_a_pool_lists_an_account_by_any_of_its_names(self):
        before = self.order("high")
        path = self.home / "config.toml"
        text = path.read_text(encoding="utf-8")
        self.assertIn('name = "second"', text)
        path.write_text(text.replace('name = "second"', 'name = "renamed"\naliases = ["second"]'), encoding="utf-8")
        after = self.order("high")
        self.assertEqual(after, [(pool, "renamed" if account == "second" else account) for pool, account in before])
        self.write_pick((self.home / "pick.toml").read_text(encoding="utf-8").replace('"second"', '"second", "renamed"'))
        self.assertEqual(self.order("high"), after, "two names of one account are one option")

    def test_the_documented_example_loads(self):
        text = (Path(__file__).resolve().parents[1] / "docs" / "pick.md").read_text(encoding="utf-8")
        self.write_pick(text.split("```toml\n", 1)[1].split("```", 1)[0])
        config = pick.load(self.home / "pick.toml")
        for group, rows in config.order.items():
            for tier in rows:
                for kind in (None, *config.kinds):
                    self.assertTrue(pick.ordered(config, group, tier, kind)[0], (group, tier, kind))

    def test_wrong_names_are_refused_with_their_place(self):
        good = PICK.format(**self.quoted)
        for old, new, message in (
            ('low = ["spare"]', 'low = ["spair"]', "[order.hobby] low: no pool named 'spair'"),
            ('without = ["farm", "deep"]', 'witout = ["farm"]', "[[kinds.ui]]: unknown keys witout"),
            ('keep_for = ["debug"]', 'keep_for = ["bugs"]', "no kind named 'bugs'"),
            ('groups = ["hobby"]\nfirst', 'groups = ["hobbies"]\nfirst', "no group named 'hobbies'"),
            ('start = "farm submit', 'runtime = "claude"\nstart = "farm submit', "[pools.farm] needs either runtime"),
        ):
            with self.subTest(new=new):
                self.assertIn(old, good)
                self.write_pick(good.replace(old, new, 1))
                code, out = self.run_csa("--tier", "high", "--group", "hobby")
                self.assertEqual(code, 2)
                self.assertIn(message, out)

    def test_the_answer_stays_short_and_says_it_is_advice(self):
        for group, tier, kind in (("shop", "high", None), ("hobby", "high", "debug"), ("hobby", "max", None)):
            text = pick.render(self.answer(tier, kind, group))
            self.assertLessEqual(len(text.splitlines()), 15, text)
            self.assertIn("Advice only: a model or account your user named comes first.", text.splitlines()[0])
            self.assertTrue(text.splitlines()[-1].startswith("Next: "))
        code, out = self.run_csa("--tier", "high", "--group", "shop")
        self.assertIn("Then: Big GPT, high, primary; Opus, small plan, high, small (start lines: --all)", out)
        self.assertNotIn("Then:", self.run_csa("--tier", "high", "--group", "shop", "--all")[1])

    def test_the_log_holds_the_pick_and_nothing_private(self):
        self.run_csa("--tier", "high", "--cwd", str(self.shop), "--kind", "secret words")
        line = json.loads(pick.log_path().read_text(encoding="utf-8"))
        self.assertEqual(line.pop("time")[:2], "20")
        self.assertEqual(line, {"group": "shop", "tier": "high", "kind": "unknown", "app": "claude", "caller": "main",
                                "first": {"pool": "farm", "account": None, "how": "command"}})

    def test_it_asks_no_cli_and_no_network(self):
        with patch("subprocess.run", side_effect=AssertionError("ran a program")), \
                patch("subprocess.Popen", side_effect=AssertionError("started a program")), \
                patch("socket.create_connection", side_effect=AssertionError("used the network")):
            self.assertTrue(self.order())


if __name__ == "__main__":
    unittest.main()
