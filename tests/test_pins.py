"""The account a user pinned holds on every way to start a worker, and only for that session.

Every refusal is checked together with its effect: no job folder, no runner, no fake CLI call. Each
group has a positive control, so a guard that refuses everything fails too.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from test_cloud_backend import CloudTests
from test_codespace import Manager
from test_pick import PickTests as PickFixture
from cli_subagents import cli, hooks, jobs, mcp_server, native_guard, pins, tools
from cli_subagents.config import load_config
from cli_subagents.fsutil import write_json

ROOT = Path(__file__).resolve().parents[1]
WORDS = "put the workers on b"
AGY_ROOT, AGY_CHILD = "11111111-aaaa", "22222222-bbbb"


class PinHome(TempHome):
    """Two accounts per runtime. Claude: the Desktop login is a1's, the CLI login cached in ~/.claude is a2's."""

    def setUp(self):
        super().setUp()
        lines = [f"[claude]\nprimary = {json.dumps(str(self.primary))}\nfailover = \"on-limit\"\ninclude_primary = false"]
        for name in ("a1", "a2"):
            home = self.root / "homes" / name
            write_json(home / ".claude.json", {"oauthAccount": {"accountUuid": "same-person", "organizationUuid": f"org-{name}"}})
            lines.append(f'[[claude.accounts]]\nname = "{name}"\naliases = ["old-{name}"]\nhome = {json.dumps(str(home))}')
        self.codex = self.root / "codex-config"
        self.agy = self.user_home / ".gemini" / "antigravity-cli"
        for folder in (self.codex, self.agy, self.root / "codex-2", self.root / "agy-2"):
            folder.mkdir(parents=True)
        lines.append(f"[codex]\nprimary = {json.dumps(str(self.codex))}\ninclude_primary = true\n"
                     f'[[codex.accounts]]\nname = "second"\nhome = {json.dumps(str(self.root / "codex-2"))}')
        lines.append(f"[antigravity]\nprimary = {json.dumps(str(self.agy))}\ninclude_primary = true\n"
                     f'[[antigravity.accounts]]\nname = "second"\nhome = {json.dumps(str(self.root / "agy-2"))}')
        (self.home / "config.toml").write_text("max_depth = 2\n" + "\n".join(lines) + "\n", encoding="utf-8")
        write_json(Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".claude.json",
                   {"oauthAccount": {"accountUuid": "same-person", "organizationUuid": "org-a2"}})
        self.spawned = self.enterContext(patch.object(jobs, "spawn_detached", return_value=os.getpid()))
        self.desktop("chat-1")

    def session(self, **env):
        for key in [key for key in os.environ if key.startswith(("CLAUDE_CODE", "CLAUDECODE", "CODEX_SESSION", "CODEX_THREAD",
                                                                 "ANTIGRAVITY_", "CLI_SUBAGENTS_JOB", "CLI_SUBAGENTS_DEPTH"))]:
            del os.environ[key]
        os.environ.update(env)

    def desktop(self, chat, seat="a1", session=None):
        self.session(CLAUDECODE="1", CLAUDE_CODE_HOST_SESSION_ID=chat, CLAUDE_CODE_SESSION_ID=session or f"s-{chat}",
                     CLAUDE_CODE_ENTRYPOINT="claude-desktop", CLAUDE_CODE_ACCOUNT_UUID="same-person",
                     CLAUDE_CODE_ORGANIZATION_UUID=f"org-{seat}")

    def csa(self, *argv, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            got = cli.main(list(argv))
        self.assertEqual(got, code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def pin(self, *targets, code=0):
        return self.csa("pin", "set", *targets, "--words", WORDS, code=code)

    def pin_files(self):
        return {str(path): path.read_bytes() for path in (self.home / "state" / "pins").rglob("*.json")}

    def folders(self):
        return {path.name for path in (self.home / "jobs").glob("*")}

    def start(self, runtime="claude", **options):
        return jobs.create_job(runtime=runtime, prompt="task", cwd=str(self.project), **options)

    def finished(self, status, account, session="conv"):
        jobs.update_status(status["job_id"], state="done", outcome="success", session_id=session, account=account,
                           attempts=[{"account": account, "session_id": session}], finished_at=time.time())
        return status["job_id"]

    @contextlib.contextmanager
    def nothing_starts(self, pattern):
        before, calls = self.folders(), self.spawned.call_count
        with self.assertRaisesRegex(ValueError, pattern):
            yield
        self.assertEqual((self.folders(), self.spawned.call_count), (before, calls))

    @contextlib.contextmanager
    def worker(self, job):
        """The environment a worker's own csa calls run in."""
        with self.worker_env(job, jobs.read_spec(job).depth):
            yield

    @contextlib.contextmanager
    def worker_env(self, job, depth):
        with patch.dict(os.environ):
            self.session(CLI_SUBAGENTS_JOB_ID=job, CLI_SUBAGENTS_DEPTH=str(depth), CLAUDECODE="1",
                         CLAUDE_CODE_SESSION_ID="the-workers-own-session")
            yield


class StartTests(PinHome):
    def test_every_account_is_refused_except_the_pinned_one(self):
        self.pin("claude:old-a2", "codex:second", "antigravity:second")
        for runtime, pinned, other in (("claude", "a2", "a1"), ("codex", "second", "primary"), ("antigravity", "second", "primary")):
            with self.subTest(runtime=runtime):
                with self.nothing_starts(f"pinned this task's {runtime} workers to '{pinned}'"):
                    self.start(runtime, account=other)
                for named in (None, pinned):
                    status = self.start(runtime, account=named)
                    spec = jobs.read_spec(status["job_id"])
                    self.assertEqual((spec.account, spec.account_pinned), (pinned, True))
                    jobs.update_status(status["job_id"], state="done")

    def test_a_busy_account_is_not_replaced(self):
        self.pin("claude:a2")
        busy = self.start()
        config = load_config()
        limit = config.runtime("claude").find("a2")
        limit.max_jobs = 1
        with patch.object(jobs, "load_config", return_value=config), self.nothing_starts("don't take another account") as _:
            self.start()
        jobs.update_status(busy["job_id"], state="done")

    def test_unpinned_sessions_and_runtimes_are_as_before(self):
        self.pin("claude:a2")
        self.assertIsNone(jobs.read_spec(self.start("codex")["job_id"]).account)
        self.desktop("chat-2")
        spec = jobs.read_spec(self.start(account="a2")["job_id"])
        self.assertFalse(spec.account_pinned)

    def test_only_also_refuses_other_runtimes(self):
        self.csa("pin", "set", "claude:a2", "--only", "--words", WORDS)
        with self.nothing_starts("no codex worker may start"):
            self.start("codex")
        self.pin("codex:second")  # the user adds one: now it may
        self.assertEqual(jobs.read_spec(self.start("codex")["job_id"]).account, "second")
        with self.nothing_starts("no antigravity worker"):
            self.start("antigravity")

    def test_the_sessions_own_account_still_needs_the_native_tool(self):
        self.pin("claude:a1")
        with self.nothing_starts("Agent tool"):
            self.start()

    def test_clear_needs_words_and_lifts_it(self):
        self.pin("claude:a2", "codex:second")
        self.csa("pin", "clear", "--words", " ", code=2)
        self.csa("pin", "clear", "codex", "--words", "codex may use any")
        self.assertIsNone(jobs.read_spec(self.start("codex")["job_id"]).account)
        with self.nothing_starts("pinned"):
            self.start(account="a1")
        self.assertIn("No account pin", self.csa("pin", "clear", "--words", "any account again"))
        self.assertEqual(self.pin_files(), {})
        self.pin("claude:a2")
        self.desktop("chat-1", session="after-a-restart")
        self.csa("pin", "clear", "--words", "any account again")
        self.assertEqual(self.pin_files(), {})
        self.assertIsNone(jobs.read_spec(self.start()["job_id"]).account)

    def test_set_refuses_what_it_cannot_hold(self):
        for target in ("claude", "claude:", "claude:nobody", "other:a1"):
            self.pin(target, code=2)
        self.pin("claude:a1", "claude:a2", code=2)
        self.session()
        self.assertIn("names no", self.pin("claude:a2", code=2))
        self.assertFalse((self.home / "state" / "pins").exists())

    def test_damaged_pin_and_changed_login_stop_the_start(self):
        self.pin("claude:a2")
        write_json(self.root / "homes" / "a2" / ".claude.json",
                   {"oauthAccount": {"accountUuid": "same-person", "organizationUuid": "org-new"}})
        with self.nothing_starts("still the login"):
            self.start()
        (self.root / "homes" / "a2" / ".claude.json").unlink()  # nothing left to compare with
        with self.nothing_starts("still the login"):
            self.start()
        path = self.home / "state" / "pins" / f"{pins.env_keys()[0]}.json"
        for text in ("{", "[]", '{"pins": {}}', '{"pins": {"claude": "a2"}}'):
            path.write_text(text, encoding="utf-8")
            with self.nothing_starts("can't be read|damaged"):
                self.start()
        self.pin("claude:a2")  # the user says it again
        self.start()

    def test_a_name_that_moved_to_another_folder_is_not_the_pinned_account(self):
        self.pin("codex:second")
        path = self.home / "config.toml"
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace('name = "second"\nhome = ' + json.dumps(str(self.root / "codex-2")),
                                     'name = "new"\naliases = ["second"]\nhome = ' + json.dumps(str(self.root / "codex-3"))),
                        encoding="utf-8")
        self.assertNotEqual(text, path.read_text(encoding="utf-8"))
        with self.nothing_starts("still the login"):
            self.start("codex")

    def test_pinning_and_starting_leave_the_apps_own_files_alone(self):
        for folder in (self.codex, self.user_home / ".gemini" / "config", self.root / "codex-2"):
            folder.mkdir(exist_ok=True)
            (folder / "hooks.json").write_text('{"hooks": {}}', encoding="utf-8")

        def files():
            return {str(path): path.read_bytes() for root in (self.codex, self.user_home, self.root / "homes", self.root / "codex-2",
                    self.root / "agy-2", self.root / "claude-config", self.primary) for path in root.rglob("*") if path.is_file()}

        before = files()
        self.pin("claude:a2", "codex:second")
        self.start()
        self.start("codex")
        self.csa("pin", "show")
        self.csa("pin", "hooks", "--status")
        self.csa("pin", "clear", "--words", "lifted")
        self.assertEqual(files(), before)

    def test_the_file_holds_no_login_details(self):
        self.pin("claude:a2")
        text = "".join(path.read_text(encoding="utf-8") for path in (self.home / "state" / "pins").iterdir())
        for secret in ("same-person", "org-a2", "chat-1", "s-chat-1", self.root.name):
            self.assertNotIn(secret, text)


class HelperTests(PinHome):
    def test_helpers_follow_the_manager_even_when_the_pin_comes_later(self):
        for early in (True, False):
            with self.subTest(early=early):
                self.desktop(f"chat-{early}")
                if early:
                    self.pin("claude:a2", "codex:second")
                job = self.start(account="a2")["job_id"]
                jobs.update_status(job, state="running", account="a2")
                if not early:
                    self.pin("claude:a2", "codex:second")
                with self.worker(job):
                    with self.nothing_starts("pinned"):
                        self.start(account="a1")
                    with self.nothing_starts("pinned"):
                        self.start("codex", account="primary")
                    helper = self.start("codex")["job_id"]
                    self.assertEqual(jobs.read_spec(helper).account, "second")
                    self.assertIn("can't change", self.pin("claude:a1", code=2))
                    self.assertIn("can't change", self.csa("pin", "clear", "--words", "x", code=2))
                jobs.update_status(helper, state="done")
                self.csa("pin", "clear", "--words", "lifted")
                with self.worker(job):
                    self.assertIsNone(jobs.read_spec(self.start("codex")["job_id"]).account)
                for name in self.folders():
                    jobs.update_status(name, state="done")

    def test_helper_of_a_job_from_an_older_csa(self):
        job = self.start(account="a2")["job_id"]
        path = jobs.job_dir(job) / "spec.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
        del spec["pin_scope"], spec["account_pinned"]
        write_json(path, spec)
        self.pin("codex:second")
        with self.worker(job), self.nothing_starts("pinned"):
            self.start("codex", account="primary")

    def test_helper_keeps_the_pin_when_the_job_that_started_it_is_gone(self):
        import shutil
        manager = self.start("codex")["job_id"]
        with self.worker(manager):
            helper = self.start("codex")["job_id"]
        self.pin("claude:a2")
        shutil.rmtree(jobs.job_dir(manager))
        with self.worker(helper):
            self.assertIn("claude:a2", self.csa("pin", "show"))
        # A record that can't name its session: refused while a pin exists, as before without one.
        (jobs.job_dir(helper) / "spec.json").write_text("{", encoding="utf-8")
        with self.worker_env(helper, 1):
            self.assertIn("can't tell", self.csa("pin", "check", "claude:a1", code=2))
        self.csa("pin", "clear", "--words", "lifted")
        with self.worker_env(helper, 1):
            self.assertIn("no pin", self.csa("pin", "check", "claude:a1"))

    def test_worker_hook_uses_the_account_the_job_runs_on(self):
        job = self.start(account="a2")["job_id"]
        jobs.update_status(job, state="running", account="a2", attempts=[{"account": "a2"}])
        self.pin("claude:a2")
        call = {"session_id": "the-workers-own-session", "tool_name": "Agent", "tool_input": {}, "agent_id": "x"}
        with self.worker(job):
            self.assertIsNone(pins.guard("claude", call))
        self.pin("claude:a1")  # changed while the worker runs: it keeps running, its next helper doesn't
        with self.worker(job):
            self.assertIn("another account", pins.guard("claude", call))


class ContinuationTests(PinHome):
    def test_a_conversation_moves_only_when_named(self):
        job = self.finished(self.start(account="a1", host="codex"), "a1")
        self.pin("claude:a2")
        with self.nothing_starts("pinned"):  # the job's own account was named at its start
            tools.resume_job(job)
        free = self.finished(self.start_unpinned(), "a1")
        with self.nothing_starts("holds its conversation on 'a1'"):
            tools.resume_job(free)
        moved = tools.resume_job(free, account="a2")["new_job"]["job_id"]
        self.assertEqual(jobs.read_spec(moved).account, "a2")
        self.assertTrue(jobs.read_spec(moved).account_pinned)

    def start_unpinned(self):
        with patch.dict(os.environ):
            self.desktop("another-chat", seat="a2")
            return self.start()

    def test_codex_conversations_cannot_move(self):
        job = self.finished(self.start("codex", account="primary"), "primary")
        self.pin("codex:second")
        for account in (None, "second"):
            with self.nothing_starts("pinned"):
                tools.resume_job(job, account=account)

    def test_a_running_job_is_left_alone(self):
        job = self.start(account="a1", host="codex")["job_id"]
        jobs.update_status(job, state="running", session_id="conv", account="a1")
        self.pin("claude:a2")
        with patch.object(jobs, "pause") as pause, self.nothing_starts("pinned"):
            tools.continue_job(job, "switch", access="read")
        pause.assert_not_called()
        self.assertIn("queued", tools.continue_job(job, "just a message")["delivered"])
        jobs.update_status(job, state="done")

    def test_resume_without_a_session_keeps_the_jobs_pin(self):
        self.pin("claude:a2")
        job = self.finished(self.start(), "a2")
        self.session()  # the pane runs `csa resume` like this
        with self.nothing_starts("pinned"):
            tools.resume_job(job, account="a1")
        self.assertTrue(jobs.read_spec(tools.resume_job(job)["new_job"]["job_id"]).account_pinned)


class FailoverTests(TempHome):
    """Real runner processes with the fake Claude CLI."""

    def test_a_limit_never_moves_a_pinned_job(self):
        self.write_config()
        os.environ.update(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="s")
        for name in ("a1", "a2"):
            write_json(self.root / "homes" / name / ".claude.json",
                       {"oauthAccount": {"accountUuid": name, "organizationUuid": "org"}})

        def run(**options):
            status = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), **options)
            return jobs.wait_for(status["job_id"], 30)

        first = run(account="a1")
        self.assertEqual(first["outcome"], "success", first)
        pins.set_pin(["claude:a1"], WORDS)
        with patch.dict(os.environ, FAKE_CLAUDE_LIMITED="a1"):
            pinned = run(resume_job=first["job_id"])
            self.assertEqual([item["account"] for item in pinned["attempts"]], ["a1"], pinned)
            self.assertEqual(pinned["outcome"], "usage_limit")
            # Control: the same continuation without the pin goes on elsewhere.
            pins.clear_pin([], "lifted")
            from cli_subagents import accounts
            accounts._usage_path("claude").unlink()
            free = run(resume_job=pinned["job_id"], account="a1")
        self.assertEqual([item["account"] for item in free["attempts"]], ["a1", "a2"], free)


class NativeToolTests(PinHome):
    """The hooks as the apps run them: a process, the documented JSON in, JSON out, exit code 0."""

    def hook(self, host, payload, raw=None):
        command = ([sys.executable, "-m", "cli_subagents", "hook", "inbox", hooks.PIN_CHECK] if host == "claude" else
                   [sys.executable, "-I", str(Path(native_guard.__file__)), *(["codex"] if host == "codex" else [])])
        done = subprocess.run(command, input=raw if raw is not None else json.dumps(payload).encode(), capture_output=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        answer = json.loads(done.stdout or b"{}")
        if host == "antigravity":
            self.assertIn(answer.get("decision"), (None, "deny"))
            return answer.get("reason")
        if not answer:
            return None
        output = answer["hookSpecificOutput"]
        self.assertEqual((output["hookEventName"], output["permissionDecision"]), ("PreToolUse", "deny"))
        return output["permissionDecisionReason"]

    @staticmethod
    def claude_call(tool="Agent", session="s-chat-1", **values):
        return {"session_id": session, "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": values}

    def agy_call(self, tool="invoke_subagent", conversation=AGY_ROOT, app="antigravity-cli", root=AGY_ROOT, **values):
        data = self.user_home / ".gemini" / app / "brain" / conversation / ".system_generated" / "logs" / "transcript.jsonl"
        return {"conversationId": conversation, "rootConversationId": root, "transcriptPath": str(data),
                "hookEventName": "PreToolUse", "toolCall": {"name": tool, "args": values}}

    def test_claude_desktop_login_decides_not_the_cached_cli_login(self):
        self.assertIsNone(self.hook("claude", self.claude_call()))
        self.pin("claude:a2")  # a2 is what ~/.claude says; the app itself is on a1
        for call in (self.claude_call(), self.claude_call("Task"), self.claude_call("Workflow"),
                     {**self.claude_call(), "agent_id": "helper", "agent_type": "worker"}):
            reason = self.hook("claude", call)
            self.assertIn("another account", reason)
            self.assertIn("--runtime claude --account a2", reason)
        self.pin("claude:a1")
        self.assertIsNone(self.hook("claude", self.claude_call()))
        del os.environ["CLAUDE_CODE_ORGANIZATION_UUID"]
        self.assertIn("can't confirm", self.hook("claude", self.claude_call()))

    def test_claude_cli_login(self):
        self.session(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="s-chat-1", CLAUDE_CODE_ENTRYPOINT="cli")
        self.pin("claude:a2")
        self.assertIsNone(self.hook("claude", self.claude_call()))
        self.pin("claude:a1")
        self.assertIn("another account", self.hook("claude", self.claude_call()))
        # After /clear or in another window the session id differs: no pin there.
        os.environ["CLAUDE_CODE_SESSION_ID"] = "s-2"
        self.assertIsNone(self.hook("claude", self.claude_call(session="s-2")))

    def test_claude_mcp_start_has_to_name_the_pin(self):
        self.pin("claude:a2")
        key = pins.env_keys()[0]
        for tool in pins.START_TOOLS:
            name = f"mcp__plugin_cli-subagents_cli-subagents__{tool}"
            self.assertIn(key, self.hook("claude", self.claude_call(name, account="a2")))
            self.assertIsNone(self.hook("claude", self.claude_call(name, pin=key)))
        self.assertIsNone(self.hook("claude", self.claude_call("mcp__plugin_cli-subagents_cli-subagents__subagent_wait")))
        # The server was started before /clear and only knows the old session.
        self.session(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="old")
        request = {"prompt": "task", "cwd": str(self.project), "account": "a1"}
        with self.assertRaisesRegex(tools.ToolError, "pinned"):
            tools.call("subagent_start", {**request, "pin": key})
        with self.assertRaisesRegex(tools.ToolError, "No account pin"):
            tools.call("subagent_start", {**request, "pin": "0" * 24})
        # The key only fills that gap. It can't swap a session's own pin or stand in for a known session.
        pins.set_pin(["claude:a1"], WORDS)
        with self.assertRaisesRegex(tools.ToolError, "another session"):
            tools.call("subagent_start", {**request, "pin": key})
        pins.clear_pin([], WORDS)
        self.desktop("unpinned-chat", session="x")
        with self.assertRaisesRegex(tools.ToolError, "another session"):
            tools.call("subagent_start", {**request, "pin": key})
        self.session(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="old")
        self.assertEqual(self.folders(), set())
        job = tools.call("subagent_start", {**request, "account": "a2", "pin": key}, client="codex")["job_id"]
        with self.worker(job), self.nothing_starts("pinned"):
            self.start(account="a1")

    def test_codex_primary_and_second_account(self):
        self.session(CODEX_SESSION_ID="root", CODEX_THREAD_ID="root")
        call = {"session_id": "root", "hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": {"message": "x"}}
        self.assertIsNone(self.hook("codex", call))
        self.pin("codex:second")
        self.assertIn("--runtime codex --account second", self.hook("codex", call))
        # A spawned agent's hook reports the root session; its shell has its own thread id.
        os.environ["CODEX_THREAD_ID"] = "child"
        with self.nothing_starts("pinned"):
            self.start("codex", account="primary")
        for name, guarded in (("spawn_agent", True), ("collaborationspawn_agent", True), ("my_teamspawn_agent", True),
                              ("collaborationwait_agent", False), ("collaborationsend_message", False), ("Bash", False)):
            self.assertEqual(bool(re.search(native_guard.MATCHERS["codex"], name)), guarded, name)
            self.assertEqual(bool(self.hook("codex", {**call, "tool_name": name})), guarded, name)
        self.assertIsNone(self.hook("codex", {**call, "tool_name": "mcp__other__spawn_agent"}))
        self.assertIsNone(self.hook("codex", {**call, "tool_name": "update_plan"}))
        before = self.pin_files()
        for change in (("set", "codex:primary"), ("clear",), ("clear", "codex")):
            self.assertIn("subagent can't change", self.csa("pin", *change, "--words", WORDS, code=2))
        for change in ("--install", "--remove"):
            self.assertIn("subagent can't change", self.csa("pin", "hooks", change, code=2))
        self.assertEqual(self.pin_files(), before)
        self.assertIn("codex:second", self.csa("pin", "show"))
        os.environ["CODEX_THREAD_ID"] = "root"  # the main thread still can
        self.pin("codex:primary")
        self.assertIsNone(self.hook("codex", call))
        self.session()
        self.assertIsNone(self.hook("codex", {**call, "session_id": "another"}))

    def test_codex_mcp_server_reads_the_session_from_each_call(self):
        self.session(CODEX_SESSION_ID="root")
        self.pin("codex:second")
        self.session()  # Codex gives its servers a filtered environment
        sent = []
        server = mcp_server.Server(sent.append)
        server.handle({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "codex-mcp-client"}}})

        def call(session, account):
            server.handle({"id": 2, "method": "tools/call", "params": {
                "name": "subagent_start", "_meta": {"sessionId": session, "threadId": "child"},
                "arguments": {"runtime": "codex", "account": account, "prompt": "task", "cwd": str(self.project)}}})
            return sent[-1]["result"]

        refused = call("root", "primary")
        self.assertTrue(refused["isError"])
        self.assertIn("pinned", refused["content"][0]["text"])
        self.assertEqual(self.folders(), set())
        self.assertFalse(call("root", "second")["isError"])
        self.session(CODEX_SESSION_ID="lax")
        self.pin("codex:primary")
        lax = pins.env_keys()[0]
        self.session()
        before = self.folders()
        server.handle({"id": 3, "method": "tools/call", "params": {
            "name": "subagent_start", "_meta": {"sessionId": "root"},
            "arguments": {"runtime": "codex", "account": "primary", "pin": lax, "prompt": "task", "cwd": str(self.project)}}})
        self.assertIn("pinned", sent[-1]["result"]["content"][0]["text"])
        self.assertEqual(self.folders(), before)
        self.assertNotIn("pinned", call("other", "primary")["content"][0]["text"])

    def test_antigravity_app_cli_and_subagents(self):
        self.session(ANTIGRAVITY_AGENT="1", ANTIGRAVITY_CONVERSATION_ID=AGY_ROOT)
        self.assertIsNone(self.hook("antigravity", self.agy_call()))
        self.pin("antigravity:primary")
        self.assertIsNone(self.hook("antigravity", self.agy_call()))
        for app in ("antigravity", "antigravity-ide"):  # separate sign-ins
            self.assertIn("another account", self.hook("antigravity", self.agy_call(app=app)))
        self.assertIn("can't confirm", self.hook("antigravity", {**self.agy_call(), "transcriptPath": ""}))
        self.pin("antigravity:second")
        for conversation in (AGY_ROOT, AGY_CHILD):
            self.assertIn("--account second", self.hook("antigravity", self.agy_call(conversation=conversation)))
        self.assertIsNone(self.hook("antigravity", self.agy_call(conversation="other", root="other")))
        # MCP calls, lazy and eager.
        key = pins.env_keys()[0]
        lazy = self.agy_call("call_mcp_tool", ServerName="cli-subagents", ToolName="subagent_start", Arguments={"account": "primary"})
        self.assertIn(key, self.hook("antigravity", lazy))
        lazy["toolCall"]["args"]["Arguments"] = json.dumps({"pin": key})
        self.assertIsNone(self.hook("antigravity", lazy))
        self.assertIn(key, self.hook("antigravity", self.agy_call("mcp_cli-subagents_subagent_start", account="second")))
        self.assertIsNone(self.hook("antigravity", self.agy_call("call_mcp_tool", ServerName="x", ToolName="search", Arguments={})))

    def test_antigravity_subagent_shell_finds_the_pin(self):
        self.session(ANTIGRAVITY_AGENT="1", ANTIGRAVITY_CONVERSATION_ID=AGY_ROOT)
        self.pin("antigravity:second")
        self.assertIsNone(self.hook("antigravity", self.agy_call("run_command", AGY_CHILD, CommandLine="csa run")))
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = AGY_CHILD
        with self.nothing_starts("pinned"):
            self.start("antigravity", account="primary")
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = AGY_ROOT
        self.csa("pin", "clear", "--words", "lifted")
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = AGY_CHILD
        self.assertFalse(jobs.read_spec(self.start("antigravity")["job_id"]).account_pinned)

    def test_antigravity_subagent_cannot_change_the_pin(self):
        self.session(ANTIGRAVITY_AGENT="1", ANTIGRAVITY_CONVERSATION_ID=AGY_ROOT)
        self.pin("antigravity:second")
        self.hook("antigravity", self.agy_call("run_command", AGY_CHILD, CommandLine="csa pin clear"))
        before = self.pin_files()
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = AGY_CHILD
        for change in (("set", "antigravity:primary"), ("clear",)):
            self.assertIn("subagent can't change", self.csa("pin", *change, "--words", WORDS, code=2))
        self.assertEqual(self.pin_files(), before)
        # Lifting the pin leaves the subagent known, and no file that makes the hook load csa for everyone.
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = AGY_ROOT
        self.csa("pin", "clear", "--words", "lifted")
        self.assertFalse(native_guard._any_pin())
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = AGY_CHILD
        self.assertIn("subagent can't change", self.pin("antigravity:primary", code=2))
        job = self.start("antigravity")["job_id"]
        jobs.update_status(job, state="running")
        # A new pin of the main conversation reaches it without another hook call, and its job's helpers.
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = AGY_ROOT
        self.pin("antigravity:second")
        with self.worker(job), self.nothing_starts("pinned"):
            self.start("antigravity", account="primary")
        os.environ["ANTIGRAVITY_CONVERSATION_ID"] = AGY_CHILD
        with self.nothing_starts("pinned"):
            self.start("antigravity", account="primary")
        next((self.home / "state" / "pins" / "roots").iterdir()).write_text("{", encoding="utf-8")
        with self.nothing_starts("can't read which conversation"):
            self.start("antigravity", account="second")
        self.hook("antigravity", self.agy_call("run_command", AGY_CHILD, CommandLine="csa run"))  # writes it again
        with self.nothing_starts("pinned"):
            self.start("antigravity", account="primary")

    def test_antigravity_subagent_keeps_the_pin_when_its_root_pin_is_an_alias(self):
        # The app was opened from a Claude Code shell, so the pin is filed under that session.
        self.session(CLAUDE_CODE_SESSION_ID="outer", ANTIGRAVITY_CONVERSATION_ID=AGY_ROOT)
        self.pin("antigravity:second")
        self.session()
        self.hook("antigravity", self.agy_call("run_command", AGY_CHILD, CommandLine="csa run"))
        self.session(ANTIGRAVITY_AGENT="1", ANTIGRAVITY_CONVERSATION_ID=AGY_CHILD)
        with self.nothing_starts("pinned"):
            self.start("antigravity", account="primary")

    def test_claude_subagent_cannot_change_the_pin(self):
        main = self.claude_call("Bash", command="csa pin set claude:a1 --words x")
        for child in (False, True):
            if child:
                self.pin("claude:a2")
            for command in ("csa pin set claude:a1 --words x", "cd x && csa.exe pin clear --words x",
                            "csa --home h pin clear --words x", "csa pin hooks --remove"):
                for tool in pins.SHELL_TOOLS:
                    call = {**self.claude_call(tool, command=command), "agent_id": "a", "agent_type": "worker"}
                    self.assertIn("subagent can't change", self.hook("claude", call), command)
            for command in ("csa pin show", "csa run --watch x", "csa pin check claude:a2", "npm run pin set"):
                call = {**self.claude_call("Bash", command=command), "agent_id": "a"}
                self.assertIsNone(self.hook("claude", call), command)
            self.assertIsNone(self.hook("claude", main))
            self.assertIsNone(self.hook("claude", {**main, "agent_type": "my-main-agent"}))  # claude --agent

    def test_broken_input_denies_only_where_a_pin_exists(self):
        for host in ("claude", "codex", "antigravity"):
            for raw in (b"", b"{", b"[]"):
                self.assertIsNone(self.hook(host, None, raw))
        self.pin("claude:a2")
        for host in ("claude", "codex", "antigravity"):
            self.assertIn("couldn't be checked", self.hook(host, None, b"{"))
        path = self.home / "state" / "pins" / f"{pins.env_keys()[0]}.json"
        path.write_text("{", encoding="utf-8")
        self.assertIn("can't be read", self.hook("claude", self.claude_call()))
        self.assertIsNone(self.hook("claude", self.claude_call("Read")))

    def test_session_start_reminds_of_the_pin(self):
        self.assertIsNone(hooks.pending_context({"source": "compact", "cwd": str(self.project), "session_id": "s-chat-1"}))
        self.pin("claude:a2")
        for source in ("startup", "resume", "compact"):
            output = hooks.pending_context({"source": source, "cwd": str(self.project), "session_id": "s-chat-1"})
            self.assertIn("claude:a2", output["hookSpecificOutput"]["additionalContext"])
        self.desktop("chat-2")
        self.assertIsNone(hooks.pending_context({"source": "compact", "cwd": str(self.project), "session_id": "s-9"}))


class IsolationProperties(PinHome):
    @prop(cases=40)
    def test_sessions_never_see_each_others_pins(self, g):
        import shutil
        shutil.rmtree(self.home / "state" / "pins", ignore_errors=True)
        config = load_config()
        model: dict[str, dict[str, str]] = {}
        accounts = {"claude": ("a1", "a2"), "codex": ("primary", "second"), "antigravity": ("primary", "second")}
        for _ in range(g.integer(1, 12)):
            chat = g.choice(["one", "two", "three"])
            # Claude Code's own id changes on a rewind or restart; the app's id stays.
            self.desktop(chat, session=f"{chat}-{g.integer(1, 3)}")
            runtime = g.choice(sorted(accounts))
            action = g.choice(["set", "set", "clear", "clear-all"])
            if action == "set":
                account = g.choice(accounts[runtime])
                pins.set_pin([f"{runtime}:{account}"], WORDS)
                model.setdefault(chat, {})[runtime] = account
            else:
                pins.clear_pin([runtime] if action == "clear" else [], WORDS)
                if action == "clear":
                    model.get(chat, {}).pop(runtime, None)
                else:
                    model.pop(chat, None)
            for other in ("one", "two", "three"):
                self.desktop(other, session="fresh-id")
                pin = pins.find(pins.scope_keys())
                expected = model.get(other, {})
                for name in accounts:
                    self.assertEqual(pin.account(config.runtime(name)) if pin else None, expected.get(name))
                    for wanted in accounts[name]:
                        allowed = expected.get(name) in (None, wanted)
                        with contextlib.nullcontext() if allowed else self.assertRaises(pins.PinError):
                            if pin:
                                pin.check(config.runtime(name), wanted)


class InstallTests(PinHome):
    def read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def test_install_keeps_other_hooks_and_their_positions(self):
        codex, agy = self.codex / "hooks.json", self.user_home / ".gemini" / "config" / "hooks.json"
        agy.parent.mkdir()
        mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "check"}]}
        before = {"hooks": {"SessionStart": [mine], "PreToolUse": [mine]}}, {"lint": {"PostToolUse": []}}
        write_json(codex, before[0])
        write_json(agy, before[1])
        self.assertIn("would install", self.csa("pin", "hooks", "--install", "--dry-run"))
        self.assertEqual((self.read(codex), self.read(agy)), before)
        self.assertIn("trust", self.csa("pin", "hooks", "--install"))
        data = self.read(codex)["hooks"]
        self.assertEqual((data["SessionStart"], data["PreToolUse"][0], len(data["PreToolUse"])), ([mine], mine, 2))
        self.assertEqual(data["PreToolUse"][1]["matcher"], native_guard.MATCHERS["codex"])
        self.assertEqual(set(self.read(agy)), {"lint", native_guard.HOOK_SET})
        self.assertIn("unchanged", self.csa("pin", "hooks", "--install"))
        self.assertEqual(self.csa("pin", "hooks").count("json: installed"), 2)
        # An update keeps the position Codex remembers trust by.
        data["PreToolUse"][1]["hooks"][0]["command"] = "old"
        data["PreToolUse"].append(mine)
        write_json(codex, {"hooks": data})
        self.assertIn("stale", self.csa("pin", "hooks"))
        self.csa("pin", "hooks", "--install", "--target", "codex")
        self.assertEqual([group["matcher"] for group in self.read(codex)["hooks"]["PreToolUse"]], ["Bash", native_guard.MATCHERS["codex"], "Bash"])
        self.csa("pin", "hooks", "--remove")
        self.assertEqual(self.read(codex)["hooks"]["PreToolUse"], [mine, mine])
        self.assertEqual(self.read(agy), before[1])

    def test_installed_commands_run(self):
        (self.user_home / ".gemini" / "config").mkdir()
        self.csa("pin", "hooks", "--install")
        self.session(CODEX_SESSION_ID="root", ANTIGRAVITY_CONVERSATION_ID=AGY_ROOT)
        self.pin("codex:second")
        entry = self.read(self.codex / "hooks.json")["hooks"]["PreToolUse"][0]["hooks"][0]
        done = subprocess.run(entry["command"], shell=True, capture_output=True, timeout=60,
                              input=json.dumps({"session_id": "root", "tool_name": "spawn_agent"}).encode())
        self.assertIn(b'"deny"', done.stdout, done.stderr)
        entry = self.read(self.user_home / ".gemini" / "config" / "hooks.json")[native_guard.HOOK_SET]["PreToolUse"][0]["hooks"][0]
        done = subprocess.run(entry["command"], shell=True, capture_output=True, timeout=60,
                              input=json.dumps({"conversationId": "x", "toolCall": {"name": "run_command", "args": {}}}).encode())
        self.assertEqual(done.stdout, b"{}", done.stderr)

    def test_plugin_matcher_covers_starts_and_nothing_else(self):
        group = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"][0]
        self.assertEqual(group["hooks"][0]["command"], "csa hook inbox " + hooks.PIN_CHECK)
        prefixes = ("mcp__plugin_cli-subagents_cli-subagents__", "mcp__cli-subagents__")
        for name in (*pins.NATIVE_TOOLS["claude"], *(prefix + tool for prefix in prefixes for tool in pins.START_TOOLS)):
            self.assertTrue(re.search(group["matcher"], name), name)
        for name in ("TaskStop", "ListAgents", "TaskCreate", "Bash", prefixes[0] + "subagent_wait", "mcp__csa-parent__message_parent"):
            self.assertFalse(re.search(group["matcher"], name), name)
        shells = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"][1]
        self.assertEqual({item["command"] for item in shells["hooks"]}, {group["hooks"][0]["command"]})
        # Without `if` every shell command of every session would start csa.
        self.assertEqual([item["if"] for item in shells["hooks"]], [f"{tool}(csa *)" for tool in pins.SHELL_TOOLS])


class RemoteTests(Manager):
    def test_remote_dispatch_respects_the_pin(self):
        with (self.home / "config.toml").open("a", encoding="utf-8") as file:
            file.write(f'[[codex.accounts]]\nname = "second"\nhome = {json.dumps(str(self.root / "second"))}\n')
        plan = self.plan()
        pins.set_pin(["codex:second"], WORDS)
        self.assertIn("pinned", self.launch(plan, "reserve", code=2))
        self.request.assert_not_called()
        pins.set_pin(["codex:primary"], WORDS)
        self.assertIn("native_argv", self.launch(plan, "reserve"))


class CloudPinTests(CloudTests):
    def test_cloud_dispatch_respects_the_pin(self):
        with (self.home / "config.toml").open("a", encoding="utf-8") as file:
            file.write(f'[[codex.accounts]]\nname = "second"\nhome = {json.dumps(str(self.root / "second"))}\n')
        os.environ.update(CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="s")
        plan = self.plan()
        pins.set_pin(["codex:second"], WORDS)
        self.assertIn("pinned", self.start(plan, code=2))
        self.assertEqual(self.calls, [])
        pins.set_pin(["codex:primary"], WORDS)
        self.assertEqual(self.start(plan)["state"], "unresolved")
        self.assertEqual(len(self.calls), 1)


class PinnedPickTests(PickFixture):
    def test_advice_stays_on_the_pinned_account(self):
        os.environ["CLAUDE_CODE_SESSION_ID"] = "s"
        free = self.answer()
        self.assertGreater(len({item["account"] for item in free["options"] if "claude" in (item["model"] or "")}), 0)
        pins.set_pin(["claude:second"], WORDS)
        answer = self.answer()
        for item in answer["options"]:
            if (item["model"] or "").startswith("claude") and item["how"] != "command":
                self.assertEqual(item["account"], "second", item)
        self.assertTrue(any("second" in note for note in answer["notes"]))
        pins.set_pin(["claude:second"], WORDS, only=True)
        answer = self.answer()
        self.assertEqual({item["account"] for item in answer["options"]} - {"second"}, set())


def load_tests(loader, standard, pattern):
    """Only this file's tests: the imported fixtures bring their own along."""
    suite = unittest.TestSuite()
    for case in (StartTests, HelperTests, ContinuationTests, FailoverTests, NativeToolTests, IsolationProperties, InstallTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    suite.addTests([RemoteTests("test_remote_dispatch_respects_the_pin"), CloudPinTests("test_cloud_dispatch_respects_the_pin"),
                    PinnedPickTests("test_advice_stays_on_the_pinned_account")])
    return suite
