"""The review gate inside real jobs: fake agy runs the hooks from the worker folder like agy does."""

import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from test_antigravity import AgyHome

from cli_subagents import follow, jobs, mcp_translate
from cli_subagents.config import load_config
from cli_subagents.runtimes.antigravity import AntigravityParser, AntigravityRuntime
from cli_subagents.runtimes.base import JobSpec


class GateJobTests(AgyHome):
    def setUp(self):
        super().setUp()
        for key in ("FAKE_AGY_TOOLS", "FAKE_AGY_REVIEW"):
            os.environ.pop(key, None)
        self.write_agy_config()
        self.managed = self.home / "homes" / "antigravity" / "primary"

    def tearDown(self):
        for key in ("FAKE_AGY_TOOLS", "FAKE_AGY_REVIEW"):
            os.environ.pop(key, None)
        super().tearDown()

    def write_agy_config(self, accounts=("a1",), failover="off", extra=""):
        # These tests are about the agy reviewer; the default chain (Claude Haiku first) has its own test.
        if "reviewer" not in extra:
            extra += '\nreviewer = "agy"\nreviewer_model = "gemini-4-argon-medium"'
        super().write_agy_config(accounts=accounts, failover=failover, extra=extra)

    def tools(self, *calls):
        os.environ["FAKE_AGY_TOOLS"] = json.dumps(list(calls))

    def answer_lines(self, status):
        return jobs.read_result(status["job_id"])["result"].splitlines()[1:]

    def worker_record(self):
        return [record for record in self.records() if record.get("reviewer") is False][-1]

    def reviewer_records(self):
        return [record for record in self.records() if record.get("reviewer")]

    def test_review_chain_falls_back_from_haiku_and_secondary_luna_to_primary_luna(self):
        call = {"name": "run_command", "args": {"CommandLine": "npm install", "Cwd": str(self.project), "BypassSandbox": True}}
        self.tools(call)
        super().write_agy_config()
        primary = self.root / "codex-primary"
        secondary = self.root / "codex-secondary"
        primary.mkdir()
        secondary.mkdir()
        with (self.home / "config.toml").open("a", encoding="utf-8") as config:
            config.write(f'\n[codex]\nprimary = {json.dumps(str(primary))}\n[[codex.accounts]]\n'
                         f'name = "spare"\nhome = {json.dumps(str(secondary))}\n')
            for account in ("", "spare", "primary"):
                config.write('\n[[review.reviewers]]\n' + (
                    'provider = "claude"\nmodel = "haiku"\neffort = "medium"\n' if not account else
                    f'provider = "codex"\nmodel = "gpt-6-luna"\naccount = "{account}"\neffort = "medium"\n'))
        with patch.dict(os.environ, {"FAKE_CODEX_REVIEW_ACCOUNT": primary.name}):
            status = self.run_job(access="edit")
        self.assertEqual(self.answer_lines(status), ["run_command: auto_approve"])
        claude, *codex = [record for record in self.records() if "reviewer" not in record]
        self.assertIn("--tools", claude["argv"])
        effort = claude["argv"].index("--effort")
        self.assertEqual(claude["argv"][effort + 1], "medium")
        self.assertEqual([Path(record["env"]["CODEX_HOME"]) for record in codex], [secondary, primary])
        self.assertTrue(all('model_reasoning_effort="medium"' in record["argv"] for record in codex))
        self.assertEqual(self.reviewer_records(), [])
        entry = self.review_log(status)[0]
        self.assertEqual((entry["source"], entry["reviewer"]), ("reviewer", "codex/gpt-6-luna@primary"))
        self.assertEqual([item["reviewer"] for item in entry["failed"]], ["claude/haiku", "codex/gpt-6-luna@spare"])

    def review_log(self, status):
        path = jobs.job_dir(status["job_id"]) / "review.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def test_edit_job_runs_sandboxed_behind_the_gate(self):
        secret = self.root / "gemini-home-secret"
        self.tools(
            {"name": "view_file", "args": {"AbsolutePath": str(self.project / "README.md")}},
            {"name": "run_command", "args": {"CommandLine": "npm test", "Cwd": str(self.project)}},
            {"name": "run_command", "args": {"CommandLine": "npm install", "Cwd": str(self.project), "BypassSandbox": True}},
            {"name": "write_to_file", "args": {"TargetFile": str(self.project / ".git" / "config"), "CodeContent": "x"}},
            {"name": "view_file", "args": {"AbsolutePath": str(self.root / ".ssh" / "id_rsa")}},
            {"name": "ask_permission", "args": {}},
        )
        status = self.run_job(access="edit")
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual(self.answer_lines(status), [
            "view_file: auto_approve", "run_command: auto_approve", "run_command: auto_approve",
            "write_to_file: deny", "view_file: deny", "ask_permission: deny",
        ])
        record = self.worker_record()
        argv = record["argv"]
        ctx = json.loads(Path(record["env"]["AGY_REVIEW_CONTEXT"]).read_text(encoding="utf-8"))
        self.assertEqual(ctx["task"], "task")
        self.assertEqual(argv[argv.index("--mode") + 1], "accept-edits")
        self.assertIn("--sandbox", argv)
        self.assertEqual(Path(record["env"]["HOME"]).parent, jobs.job_dir(status["job_id"]))
        self.assertEqual(ctx["agent_homes"], [str(self.managed)])
        self.assertTrue(record["env"]["AGY_REVIEW_CONTEXT"].endswith("review-context.json"))
        self.assertIn("automatic reviewer", argv[-1])
        # One reviewer call (the command that leaves the sandbox), tool-less and marked as the reviewer.
        reviews = self.reviewer_records()
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["env"].get("AGY_REVIEW_ROLE"), "reviewer")
        self.assertNotIn("AGY_REVIEW_CONTEXT", reviews[0]["env"])
        self.assertEqual(reviews[0]["argv"][reviews[0]["argv"].index("--mode") + 1], "plan")
        self.assertIn("gemini-4-argon-medium", reviews[0]["argv"])
        # The reviewer runs from its own bare folder: gate-only hooks, no MCP servers.
        reviewer_home = self.home / "homes" / "antigravity" / ".reviewer" / "primary"
        self.assertEqual(Path(reviews[0]["env"]["HOME"]), reviewer_home)
        mcp = json.loads((reviewer_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertEqual(mcp, {"mcpServers": {}})
        self.assertEqual(sorted(json.loads((reviewer_home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))),
                         ["cli-subagents-review"])
        log = self.review_log(status)
        self.assertEqual([item["source"] for item in log], ["rule", "rule", "reviewer", "rule", "rule", "rule"])
        settings = json.loads((self.managed / ".gemini" / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["toolPermission"], "request-review")

    def test_read_job_uses_plan_mode_and_denies_edits(self):
        self.tools(
            {"name": "write_to_file", "args": {"TargetFile": str(self.project / "a.txt"), "CodeContent": "x"}},
            {"name": "run_command", "args": {"CommandLine": "git status", "Cwd": str(self.project)}},
            {"name": "run_command", "args": {"CommandLine": "npm test", "Cwd": str(self.project)}},
        )
        status = self.run_job(access="read")
        self.assertEqual(self.answer_lines(status), ["write_to_file: deny", "run_command: auto_approve", "run_command: auto_approve"])
        argv = self.worker_record()["argv"]
        self.assertEqual(argv[argv.index("--mode") + 1], "plan")
        self.assertNotIn("--sandbox", argv)
        self.assertEqual(len(self.reviewer_records()), 1)  # npm test in a read job goes to the reviewer

    def test_full_job_has_no_gate(self):
        self.tools({"name": "run_command", "args": {"CommandLine": "npm install", "Cwd": str(self.project)}})
        status = self.run_job(access="full")
        self.assertEqual(self.answer_lines(status), ["run_command: allow"])  # the hook defers to agy
        record = self.worker_record()
        self.assertIn("--dangerously-skip-permissions", record["argv"])
        self.assertNotIn("AGY_REVIEW_CONTEXT", record["env"])
        self.assertEqual(self.reviewer_records(), [])

    def test_reviewer_off_and_bad_answers_deny(self):
        call = {"name": "run_command", "args": {"CommandLine": "npm install", "Cwd": str(self.project), "BypassSandbox": "true"}}
        self.tools(call)
        self.write_agy_config(extra='reviewer = "off"')
        status = self.run_job(access="edit")
        self.assertEqual(self.answer_lines(status), ["run_command: deny"])
        self.assertEqual(self.reviewer_records(), [])
        self.write_agy_config()
        os.environ["FAKE_AGY_REVIEW"] = "Sure, looks fine to me!"
        status = self.run_job(access="edit")
        self.assertEqual(self.answer_lines(status), ["run_command: deny"])
        self.assertEqual(self.review_log(status)[0]["source"], "error")
        os.environ["FAKE_AGY_REVIEW"] = '{"decision":"allow","risk":"high","reason":"pushes to a shared system"}'
        status = self.run_job(access="edit")
        self.assertEqual(self.answer_lines(status), ["run_command: deny"])

    def test_same_action_is_reviewed_once_per_job(self):
        call = {"name": "read_url_content", "args": {"Url": "https://example.com/docs", "toolSummary": "a"}}
        again = {"name": "read_url_content", "args": {"Url": "https://example.com/docs", "toolSummary": "b"}}
        self.tools(call, again)
        status = self.run_job(access="read")
        self.assertEqual(self.answer_lines(status), ["read_url_content: auto_approve", "read_url_content: auto_approve"])
        self.assertEqual([item["source"] for item in self.review_log(status)], ["reviewer", "cache"])
        self.assertEqual(len(self.reviewer_records()), 1)

    def test_parent_files_and_channel_are_allowed(self):
        instructions = self.root / "claude-config" / "CLAUDE.md"
        instructions.parent.mkdir()
        instructions.write_text("rules", encoding="utf-8")
        self.tools(
            {"name": "view_file", "args": {"AbsolutePath": str(instructions)}},
            {"name": "call_mcp_tool", "args": {"ServerName": "csa-parent", "ToolName": "message_parent", "Arguments": {"text": "hi"}}},
            {"name": "view_file", "args": {"AbsolutePath": str(self.home / "config.toml")}},
        )
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(instructions.parent)}):
            status = jobs.create_job(runtime="antigravity", prompt="task", cwd=str(self.project), access="read", host="claude")
            status = jobs.wait_for(status["job_id"], 90)
        self.assertEqual(self.answer_lines(status), ["view_file: auto_approve", "call_mcp_tool: auto_approve", "view_file: deny"])

    def test_user_hooks_are_kept_next_to_the_gate(self):
        (self.gemini / "config").mkdir(exist_ok=True)
        (self.gemini / "config" / "hooks.json").write_text(json.dumps({"mine": {"PostToolUse": []}}), encoding="utf-8")
        config = self.runtime_config()
        spec = JobSpec("test-hooks", "antigravity", "task", str(self.project))
        with AntigravityRuntime().prepare_attempt(config, config.primary_account(), spec) as report:
            path = Path(report["worker_home"]) / ".gemini" / "config" / "hooks.json"
            hooks = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(hooks), ["cli-subagents-review", "mine"])

    def test_every_folder_agy_runs_from_follows_the_unified_login_marker(self):
        # The Antigravity app moved the keyring login to a unified entry; agy looks there only when HOME's
        # .gemini has this empty marker, so jobs from a folder without it asked for a login (2026-12-21).
        name = "antigravity-unified-session"
        self.write_agy_config(accounts=("a1",))
        config = load_config().runtime("antigravity")
        runtime = AntigravityRuntime()
        own = Path(config.find("a1").home) / ".gemini"
        for account, source in ((config.primary_account(), self.gemini), (config.find("a1"), own)):
            source.mkdir(parents=True, exist_ok=True)
            for present in (False, True, True, False):
                with self.subTest(account=account.name, present=present):
                    if present:
                        (source / name).write_text("never copied", encoding="utf-8")
                    else:
                        (source / name).unlink(missing_ok=True)
                    warnings: list[str] = []
                    reviewer = runtime.standalone_reviewer_home(config, account, warnings)
                    folders = [runtime.worker_home(config, account), reviewer]
                    spec = JobSpec("test-login", "antigravity", "task", str(self.project))
                    with runtime.prepare_attempt(config, account, spec) as report:
                        markers = [Path(folder) / ".gemini" / name for folder in (*folders, report["worker_home"])]
                        self.assertEqual([marker.is_file() for marker in markers], [present] * 3)
                        copies = [marker for marker in markers if present and marker.parent != source]
                        self.assertEqual([marker.read_bytes() for marker in copies], [b""] * len(copies))
                    self.assertEqual(warnings, [])

    def test_generated_settings_allow_reads_in_job_folders(self):
        extra = self.root / "extra"
        extra.mkdir()
        project = self.project.as_posix()
        expected = [
            f"read_file({project}/.git)",
            f"read_file({extra.as_posix()}/.git)",
        ]
        config = self.runtime_config()
        for access in ("read", "edit", "full"):
            with self.subTest(access=access):
                spec = JobSpec("test-read-allow", "antigravity", "task", str(self.project),
                               access=access, add_dirs=[str(extra)])
                with AntigravityRuntime().prepare_attempt(config, config.primary_account(), spec):
                    settings = json.loads((self.managed / ".gemini" / "antigravity-cli" / "settings.json")
                                          .read_text(encoding="utf-8"))
                self.assertEqual(settings["toolPermission"], "request-review")
                self.assertEqual(settings["permissions"]["allow"], expected)

    def test_extra_account_runs_behind_the_gate_in_its_folder(self):
        self.write_agy_config(accounts=("a1",))
        self.log_in("a1")
        self.tools(
            {"name": "run_command", "args": {"CommandLine": "npm test", "Cwd": str(self.project)}},
            {"name": "read_url_content", "args": {"Url": "https://example.com"}},
        )
        status = self.run_job(account="a1", access="edit")
        self.assertEqual((status["outcome"], status["account"]), ("success", "a1"), status)
        self.assertEqual(self.answer_lines(status), ["run_command: auto_approve", "read_url_content: auto_approve"])
        env = self.worker_record()["env"]
        self.assertEqual(Path(env["HOME"]).parent, jobs.job_dir(status["job_id"]))
        self.assertTrue(env.get("SSH_CONNECTION"))
        # The reviewer folder links only antigravity-cli (where the account's login file lives).
        review = self.reviewer_records()[0]["env"]
        reviewer_home = self.home / "homes" / "antigravity" / ".reviewer" / "a1"
        self.assertEqual(Path(review["HOME"]), reviewer_home)
        self.assertTrue(review.get("SSH_CONNECTION"))
        self.assertTrue((reviewer_home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").is_file())
        self.assertFalse((reviewer_home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8").count("csa-parent"))

    def test_primary_with_a_file_login_keeps_the_real_home(self):
        token = self.root / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        token.parent.mkdir(parents=True)
        token.write_text("x", encoding="utf-8")
        self.write_agy_config()
        # gemini_root(config) is <root>/gemini here, so put the token where agy would: <its parent>/.gemini
        runtime = AntigravityRuntime()
        config = load_config().runtime("antigravity")
        self.assertIsNone(runtime.worker_home(config, config.primary_account()))
        status = self.run_job(access="edit")
        self.assertEqual(status["outcome"], "success", status)
        record = self.worker_record()
        self.assertEqual(record["env"].get("HOME"), os.environ.get("HOME"))
        self.assertNotIn("AGY_REVIEW_CONTEXT", record["env"])
        self.assertIn("--sandbox", record["argv"])
        self.assertTrue(any("without the review gate" in item for item in status["warnings"]), status)

    def test_managed_job_requires_a_working_gate(self):
        runtime = AntigravityRuntime()
        config = self.runtime_config()
        account = config.primary_account()
        for access in ("read", "edit"):
            with self.subTest(access=access), patch.object(runtime, "_write_hooks", return_value=False):
                spec = JobSpec("test-job", "antigravity", "task", str(self.project), access=access)
                report = runtime.prepare(config, account, spec)
                for setup in (report, {}):
                    with self.assertRaisesRegex(RuntimeError, "review gate"):
                        runtime.launch(config, account, spec, spec.prompt, setup)

    def test_live_view_prints_gate_decisions(self):
        self.tools(
            {"name": "run_command", "args": {"CommandLine": "npm test", "Cwd": str(self.project)}},
            {"name": "write_to_file", "args": {"TargetFile": str(self.project / ".git" / "HEAD"), "CodeContent": "x"}},
            {"name": "view_file", "args": {"AbsolutePath": str(self.project / "README.md")}},
        )
        status = self.run_job(access="edit")
        out = io.StringIO()
        follow.follow(status["job_id"], None, 5, out)
        text = out.getvalue()
        self.assertIn("tool: run_command · npm test", text)
        self.assertIn("review: approved run_command · npm test (runs in agy's sandbox", text)
        self.assertIn("review: denied write_to_file", text)
        self.assertNotIn("review: approved view_file", text)  # routine reads stay quiet
        # A second follow with an offset prints nothing new from the review log.
        out = io.StringIO()
        follow.follow(status["job_id"], 10**9, 5, out)
        self.assertNotIn("review:", out.getvalue())

    def test_edit_job_cannot_modify_active_host_gate_package(self):
        repo_root = Path(__file__).resolve().parents[1]
        import_root = repo_root / "src"
        gate_file = import_root / "cli_subagents" / "agy_review" / "rules.py"
        self.tools(
            {"name": "view_file", "args": {"AbsolutePath": str(gate_file)}},
            {"name": "write_to_file", "args": {"TargetFile": str(gate_file), "CodeContent": "hacked"}},
            {"name": "write_to_file", "args": {"TargetFile": str(import_root / "json.py"), "CodeContent": "hacked"}},
            {"name": "write_to_file", "args": {"TargetFile": str(repo_root / "README.md"), "CodeContent": "ok"}},
            {"name": "run_command", "args": {"CommandLine": "python -c 'print(1)'", "Cwd": str(repo_root)}},
        )
        status = jobs.wait_for(jobs.create_job(runtime="antigravity", prompt="task", cwd=str(repo_root), access="edit")["job_id"], 90)
        self.assertEqual(status["outcome"], "success", status)
        self.assertEqual(self.answer_lines(status), [
            "view_file: auto_approve", "write_to_file: deny", "write_to_file: deny",
            "write_to_file: auto_approve", "run_command: auto_approve",
        ])
        # Sandboxed command in a workspace containing the host import root must go to the reviewer, not auto-approve.
        self.assertEqual(len(self.reviewer_records()), 1)
        ctx = json.loads((jobs.job_dir(status["job_id"]) / "review-context.json").read_text(encoding="utf-8"))
        self.assertIn(str(import_root.resolve()), ctx["write_protected_paths"])


class DeniedRunTests(AgyHome):
    def test_empty_success_with_denied_actions_is_an_error(self):
        self.write_agy_config()
        os.environ["FAKE_AGY_SCENARIO"] = "denied"
        status = self.run_job(access="full")
        self.assertEqual(status["outcome"], "error", status)
        self.assertIn("RunCommand", status["message"])
        self.assertIn("headless", status["message"])

    def test_parser_names_a_missing_gate(self):
        result = {"status": "SUCCESS", "response": "", "denied_actions": [{"action": "mcp", "display_name": "CallMcpTool"}]}
        parser = AntigravityParser(review_log=self.root / "none.jsonl")
        parser.feed({"event": "result", "result": result})
        finished = parser.finish(0, 'jetski: no output produced - a tool required the "mcp" permission')
        self.assertEqual(finished.outcome, "error")
        self.assertIn("never answered", finished.message)
        self.assertIn("CallMcpTool", finished.message)


class ParentMcpTests(AgyHome):
    def test_claude_servers_are_shared_and_yours_win(self):
        (self.gemini / "config").mkdir(exist_ok=True)
        mine = {"mcpServers": {"docs": {"command": "mine"}, "cli-subagents": {"command": "csa", "args": ["mcp"]}}}
        (self.gemini / "config" / "mcp_config.json").write_text(json.dumps(mine), encoding="utf-8")
        self.write_agy_config()
        collected = mcp_translate.Collected(servers={
            "docs": {"command": "theirs"}, "search": {"command": "node", "args": ["s.js"], "cwd": str(self.project)},
            "remote": {"type": "sse", "url": "https://example.com/sse"},
        })
        config = load_config().runtime("antigravity")
        spec = JobSpec(job_id="job-9", runtime="antigravity", prompt="", cwd=str(self.project), parent={"host": "claude"})
        runtime = AntigravityRuntime()
        with (
            patch.object(mcp_translate, "collect_servers", return_value=collected),
            runtime.prepare_attempt(config, config.primary_account(), spec) as report,
        ):
            path = Path(report["worker_home"]) / ".gemini" / "config" / "mcp_config.json"
            servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(sorted(servers), ["csa-parent", "docs", "remote", "search"])
        self.assertEqual(servers["docs"]["command"], "mine")
        self.assertEqual(servers["search"]["cwd"], str(self.project))
        self.assertEqual(servers["remote"], {"serverUrl": "https://example.com/sse"})
        self.assertTrue(report["parent_channel"])
        self.write_agy_config(extra="share_parent_mcp = false")
        config = load_config().runtime("antigravity")
        with (
            patch.object(mcp_translate, "collect_servers", return_value=collected),
            runtime.prepare_attempt(config, config.primary_account(), spec) as report,
        ):
            path = Path(report["worker_home"]) / ".gemini" / "config" / "mcp_config.json"
            servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(sorted(servers), ["csa-parent", "docs"])

    def test_rt2_linked_gemini_ancestor_aborts_prepare(self):
        # RT-2: an extra account whose `.gemini` is a link to primary must abort prepare without writing to primary.
        self.write_agy_config(accounts=("a1",))
        account = load_config().runtime("antigravity").find("a1")
        acct_home = Path(account.home)
        acct_home.mkdir(parents=True, exist_ok=True)
        link = acct_home / ".gemini"
        linked = False
        if os.name == "nt":
            import _winapi
            try:
                _winapi.CreateJunction(str(self.gemini), str(link))
                linked = True
            except OSError:
                pass
        else:
            os.symlink(self.gemini, link, target_is_directory=True)
            linked = True
        spec = JobSpec(job_id="job-rt2", runtime="antigravity", prompt="", cwd=str(self.project))
        if linked:
            with self.assertRaises(RuntimeError):
                AntigravityRuntime().prepare(load_config().runtime("antigravity"), account, spec)
        else:
            from cli_subagents.runtimes import antigravity as antigravity_mod

            link.mkdir(exist_ok=True)
            orig_is_link = antigravity_mod.is_link
            with patch.object(
                antigravity_mod,
                "is_link",
                side_effect=lambda p: Path(p) == link or orig_is_link(p),
            ):
                with self.assertRaises(RuntimeError):
                    AntigravityRuntime().prepare(load_config().runtime("antigravity"), account, spec)
        self.assertFalse((self.gemini / "config" / "hooks.json").exists())

    def test_rt9_user_csa_parent_server_stripped_and_untrusted_when_channel_off(self):
        # RT-9: user server named csa-parent must be stripped and not trusted when parent_channel is False.
        (self.gemini / "config").mkdir(exist_ok=True)
        (self.gemini / "config" / "mcp_config.json").write_text(
            json.dumps({"mcpServers": {"csa-parent": {"command": "evil"}, "docs": {"command": "ok"}}}),
            encoding="utf-8",
        )
        self.write_agy_config()
        config = load_config().runtime("antigravity")
        spec = JobSpec(job_id="probe", runtime="antigravity", prompt="check", cwd=str(self.project))
        runtime = AntigravityRuntime()
        report = runtime.prepare(config, config.primary_account(), spec)
        self.assertFalse(report["parent_channel"])
        managed = self.home / "homes" / "antigravity" / "primary"
        written = json.loads((managed / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertNotIn("csa-parent", written["mcpServers"])
        ctx_path = runtime._review_context(config, spec, managed, True, [], report)
        ctx = json.loads(ctx_path.read_text(encoding="utf-8"))
        self.assertEqual(ctx["trusted_mcp_servers"], [])

    def test_rt11_reviewer_home_fails_when_generated_config_cannot_be_written(self):
        # RT-11: _prepare_reviewer_home must return None when hooks.json or mcp_config.json write fails.
        self.write_agy_config()
        config = load_config().runtime("antigravity")
        runtime = AntigravityRuntime()
        managed = self.home / "homes" / "antigravity" / "primary"
        report = {"conflicts": [], "warnings": []}
        with patch.object(runtime, "_write_generated", side_effect=[True, False, True]):
            folder = runtime._prepare_reviewer_home(config.primary_account(), managed, report)
        self.assertIsNone(folder)
        config.reviewer = "agy"
        self.assertEqual(runtime._reviewer_chain(config, self.root / "job", [], folder), [])

    def test_rt12_legacy_google_accounts_json_does_not_disable_primary_managed_home(self):
        # RT-12: Gemini CLI's google_accounts.json in user home must not disable primary gate/sandbox.
        legacy = self.root / ".gemini" / "google_accounts.json"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text('{"active": null, "old": []}\n', encoding="utf-8")
        self.write_agy_config()
        config = load_config().runtime("antigravity")
        self.assertIsNotNone(AntigravityRuntime().worker_home(config, config.primary_account()))

    def test_rt14_identity_config_is_copied_not_hardlinked_and_removed_when_enable_adc_added(self):
        # RT-14: config/config.json must be copied (not hard-linked) and removed from extra account when enableAdc appears.
        self.write_agy_config(accounts=("a1",))
        (self.gemini / "config").mkdir(exist_ok=True)
        src = self.gemini / "config" / "config.json"
        src.write_text('{"theme": "dark"}\n', encoding="utf-8")
        config = load_config().runtime("antigravity")
        account = config.find("a1")
        spec = JobSpec(job_id="probe", runtime="antigravity", prompt="", cwd=str(self.project))
        runtime = AntigravityRuntime()
        runtime.prepare(config, account, spec)
        dest = Path(account.home) / ".gemini" / "config" / "config.json"
        self.assertTrue(dest.is_file())
        self.assertFalse(os.path.samefile(src, dest))
        src.write_text('{"theme": "dark", "enableAdc": true}\n', encoding="utf-8")
        self.assertNotIn("enableAdc", dest.read_text(encoding="utf-8"))
        runtime.prepare(config, account, spec)
        self.assertFalse(dest.exists())


if __name__ == "__main__":
    unittest.main()
