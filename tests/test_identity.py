"""The relay's identity line comes from logs: the relay's transcript and the worker's own records."""

from contextlib import closing
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import identity, jobs
from cli_subagents.follow import IDENTITY_SHOWN, MESSAGES_END_RULE, MESSAGES_RULE, follow

SESSION = "0f5b1c2d-aaaa-bbbb-cccc-123456789abc"
WORKER_SESSION = "452ae516-c1ea-482c-8635-ec786ad4af76"
THREAD = "01a1a299-d195-7862-a820-aae2415b44ee"
INBOX = "relay-38f1c6411d189a95d85ea06851f834d5.txt"


def write_lines(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")


def assistant(model, effort):
    return {"type": "assistant", "effort": effort, "message": {"model": model, "content": []}}


class IdentityUnitTests(unittest.TestCase):
    def test_identity_uses_the_attempt_that_answered_after_failover(self):
        record = identity.WorkerRecord("claude")
        record.observe({"type": "system", "subtype": "init", "model": "first", "session_id": "old"})
        record.observe({"type": "assistant", "message": {"content": []}})
        record.observe({"type": "result", "is_error": True})
        record.observe({"type": "system", "subtype": "init", "model": "second", "session_id": "new"})
        self.assertFalse(record.answered)
        record.observe({"type": "assistant", "message": {"content": []}})
        self.assertEqual((record.model, record.session, record.answered), ("second", "new", True))

        record = identity.WorkerRecord("codex")
        record.observe({"type": "thread.started", "thread_id": "old"})
        record.observe({"type": "item.completed"})
        record.observe({"type": "thread.started", "thread_id": "new"})
        self.assertEqual((record.session, record.answered), ("new", False))

    def test_display_names_and_clean_tokens(self):
        self.assertEqual(identity.display_model("claude-haiku-5-5"), "Haiku 5.5")
        self.assertEqual(identity.display_model("claude-opus-4-1-20250805"), "Opus 4.1")
        self.assertEqual(identity.display_model("claude-opus-5"), "Opus 5")
        self.assertEqual(identity.display_model("gpt-6.1-sol"), "gpt-6.1-sol")
        self.assertEqual(identity.clean("opus[1m]"), "opus")
        self.assertIsNone(identity.clean("<synthetic>"))
        self.assertEqual(identity.clean("gpt\n6 [csa] DONE"), "gpt6")

    def test_sentences(self):
        worker = identity.Worker("gpt-6.1-sol", "high", "Codex's session log")
        self.assertEqual(
            identity.sentence(("claude-haiku-5-5", "low"), worker, "codex", "gpt-6.1-sol", "high"),
            "I'm Haiku 5.5 (effort low), the relay agent for Codex gpt-6.1-sol (effort high). "
            "Read from my transcript and Codex's session log.")
        mismatch = identity.Worker("deepseek/deepseek-v4.1-flash-1017", None, "the worker's start event")
        self.assertIn("Asked for opus, but the worker reports deepseek/deepseek-v4.1-flash-1017.",
                      identity.sentence(None, mismatch, "claude", "opus", None))
        self.assertNotIn("Asked", identity.sentence(None, identity.Worker("claude-opus-5-5", "max", "x"),
                                                    "claude", "opus", "max"))
        self.assertIn("Asked for effort high, but the worker reports medium.",
                      identity.sentence(None, identity.Worker("gpt-6.1-sol", "medium", "x"), "codex", None, "high"))
        # Uncapped, a genuine mismatch still shows the requested spelling.
        self.assertIn("Asked for effort max, but the worker reports medium.",
                      identity.sentence(None, identity.Worker("gpt-6.1-sol", "medium", "x"), "codex", "gpt-6.1-sol", "max"))
        opencode = identity.sentence(("claude-haiku-5-5", "low"), identity.Worker(None, None, None), "opencode",
                                     "opencode/deepseek-v4.1-flash-free", None)
        self.assertEqual(opencode, "I'm Haiku 5.5 (effort low), the relay agent for OpenCode. Read from my transcript. "
                                   "OpenCode didn't report which model it runs; asked for opencode/deepseek-v4.1-flash-free.")
        self.assertTrue(identity.sentence(None, worker, "codex", None, None).endswith("My own model isn't visible from here."))

    def test_sentences_compare_adapter_normalized_model_and_effort(self):
        # ACCT-29: Codex has no "max"; the adapter sends "xhigh" and the rollout says so.
        self.assertNotIn("Asked", identity.sentence(None, identity.Worker("gpt-6.1-sol", "xhigh", "x"),
                                                    "codex", "gpt-6.1-sol", "max"))
        self.assertIn("Asked for effort max, but the worker reports medium.",
                      identity.sentence(None, identity.Worker("gpt-6.1-sol", "medium", "x"), "codex", None, "max"))
        # OpenCode: `provider/model#max` asked runs `provider/model` at variant "max".
        self.assertNotIn("Asked", identity.sentence(
            None, identity.Worker("opencode/deepseek-v4.1-flash-free", "max", "x"), "opencode",
            "opencode/deepseek-v4.1-flash-free#max", None))
        # A genuine mismatch still reports, in the spelling the user asked for.
        mismatch = identity.sentence(None, identity.Worker("other/model", "high", "x"), "opencode",
                                     "provider/model#max", None)
        self.assertIn("Asked for provider/model#max, but the worker reports other/model.", mismatch)
        self.assertIn("Asked for effort max, but the worker reports high.", mismatch)

    def test_opencode_settings_honors_opencode_db_before_the_default_store(self):
        # ACCT-28: the worker may write to the database OPENCODE_DB names.
        import sqlite3
        import tempfile

        def store(path, rows):
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path)) as db:
                db.execute("create table session_message (id text, session_id text, type text, seq integer, data text)")
                for seq, data in rows:
                    db.execute("insert into session_message values (?, ?, 'x', ?, ?)",
                               (f"m{seq}", "ses_test1234", seq, json.dumps(data)))
                db.commit()

        with tempfile.TemporaryDirectory() as folder:
            custom = Path(folder) / "custom.db"
            store(custom, [(0, {"model": {"id": "deepseek-v4.1-flash-free", "providerID": "opencode", "variant": "max"}})])
            default = Path(folder) / "xdg" / "opencode" / "opencode.db"
            store(default, [])  # an empty default store must not shadow the override
            with patch.dict(os.environ, {"OPENCODE_DB": str(custom), "XDG_DATA_HOME": str(Path(folder) / "xdg")}):
                self.assertEqual(identity.opencode_settings("ses_test1234"),
                                 ("opencode/deepseek-v4.1-flash-free", "max"))


class IdentityFollowTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config(accounts=())
        os.environ["CLI_SUBAGENTS_OPENCODE_COMMAND"] = json.dumps(
            [sys.executable, str(Path(__file__).with_name("fake_opencode.py"))])
        os.environ["CLAUDE_CODE_SESSION_ID"] = SESSION
        relay = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "C--work" / SESSION / "subagents"
        write_lines(relay / "agent-a1.jsonl", [
            {"type": "user", "message": {"content": "csa relay-path"}},
            {"type": "assistant", "effort": "low", "message": {"model": "claude-haiku-5-5", "content": [
                {"type": "tool_use", "name": "Write", "input": {"file_path": "C:\\inbox\\" + INBOX}}]}}])
        (relay / "agent-a1.meta.json").write_text(json.dumps({"agentType": "cli-subagents:cli-subagents-claude"}))
        # Another agent of the same session that never saw this relay's inbox.
        write_lines(relay / "agent-a2.jsonl", [assistant("claude-opus-5-5", "xhigh")])

    def job(self, runtime, records, model=None, effort=None):
        job = jobs.create_job(runtime=runtime, prompt="task", cwd=str(self.project), start=False,
                              model=model, effort=effort)["job_id"]
        write_lines(jobs.job_dir(job) / "events.jsonl", records)
        return job

    def first_block(self, job, start=None, marker=INBOX):
        out = io.StringIO()
        follow(job, start=start, max_wait=540, out=out, window=1, marker=marker)
        lines = out.getvalue().splitlines()
        if MESSAGES_RULE not in lines:
            return None
        return lines[lines.index(MESSAGES_RULE) + 1:lines.index(MESSAGES_END_RULE)]

    def test_claude_worker_from_its_transcript_and_relay_from_its_own(self):
        write_lines(self.primary / "projects" / "C--work" / f"{WORKER_SESSION}.jsonl", [assistant("claude-opus-5-5", "high")])
        job = self.job("claude", [
            {"type": "system", "subtype": "init", "model": "claude-opus-5-5", "session_id": WORKER_SESSION},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {}}]}}],
            model="opus", effort="high")
        self.assertEqual(self.first_block(job), [
            "| I'm Haiku 5.5 (effort low), the relay agent for Claude Code Opus 5.5 (effort high). "
            "Read from my transcript and the worker's transcript."])
        self.assertTrue((jobs.job_dir(job) / IDENTITY_SHOWN).exists())
        self.assertIsNone(self.first_block(job, start=0))  # shown once per job

    def test_claude_model_mismatch_from_the_start_event(self):
        job = self.job("claude", [
            {"type": "system", "subtype": "init", "model": "deepseek/deepseek-v4.1-flash-1017", "session_id": WORKER_SESSION},
            {"type": "assistant", "message": {"content": []}}], model="opus")
        [line] = self.first_block(job)
        self.assertIn("the relay agent for Claude Code deepseek/deepseek-v4.1-flash-1017.", line)
        self.assertIn("Asked for opus, but the worker reports deepseek/deepseek-v4.1-flash-1017.", line)

    def test_claude_identity_waits_for_the_first_answer(self):
        job = self.job("claude", [{"type": "system", "subtype": "init", "model": "claude-opus-5-5", "session_id": WORKER_SESSION}])
        self.assertIsNone(self.first_block(job))
        self.assertFalse((jobs.job_dir(job) / IDENTITY_SHOWN).exists())

    def test_codex_worker_from_the_rollout_file(self):
        codex_home = Path(os.environ["CODEX_HOME"])
        write_lines(codex_home / "sessions" / "2026" / "11" / "03" / f"rollout-2026-11-03T21-12-16-{THREAD}.jsonl", [
            {"type": "session_meta", "payload": {"id": THREAD}},
            {"type": "turn_context", "payload": {"model": "gpt-6.1-sol", "effort": "high", "summary": "none"}}])
        job = self.job("codex", [{"type": "thread.started", "thread_id": THREAD}], model="gpt-6.1-sol", effort="high")
        self.assertEqual(self.first_block(job), [
            "| I'm Haiku 5.5 (effort low), the relay agent for Codex gpt-6.1-sol (effort high). "
            "Read from my transcript and Codex's session log."])

    def codex_rollout(self, effort):
        codex_home = Path(os.environ["CODEX_HOME"])
        write_lines(codex_home / "sessions" / "2026" / "11" / "03" / f"rollout-2026-11-03T21-12-16-{THREAD}.jsonl", [
            {"type": "session_meta", "payload": {"id": THREAD}},
            {"type": "turn_context", "payload": {"model": "gpt-6.1-sol", "effort": effort, "summary": "none"}}])

    def test_capped_effort_is_not_reported_as_a_mismatch(self):
        # Ship-gate defect 1: asked max, the leased account caps to high, the worker reports high.
        self.codex_rollout("high")
        job = self.job("codex", [{"type": "thread.started", "thread_id": THREAD}],
                       model="gpt-6.1-sol", effort="max")
        jobs.update_status(job, attempts=[{"effective_effort": "high", "effective_model": "gpt-6.1-sol"}])
        line = self.first_block(job)[0]
        self.assertIn("(effort high)", line)
        self.assertNotIn("Asked for effort", line)

    def test_blocked_attempt_effective_values_are_skipped_for_identity(self):
        # L7: a later preflight-blocked attempt (before_start) must not win the
        # identity comparison over the attempt that actually launched.
        self.codex_rollout("high")
        job = self.job("codex", [{"type": "thread.started", "thread_id": THREAD}],
                       model="gpt-6.1-sol", effort="max")
        jobs.update_status(job, attempts=[
            {"effective_effort": "high", "effective_model": "gpt-6.1-sol", "before_start": False},
            {"effective_effort": "low", "effective_model": "gpt-6.1-sol", "before_start": True},
        ])
        line = self.first_block(job)[0]
        self.assertIn("(effort high)", line)
        self.assertNotIn("Asked for effort", line)

    def test_uncapped_effort_mismatch_is_still_reported(self):
        self.codex_rollout("medium")
        job = self.job("codex", [{"type": "thread.started", "thread_id": THREAD}],
                       model="gpt-6.1-sol", effort="max")
        line = self.first_block(job)[0]
        self.assertIn("Asked for effort max, but the worker reports medium.", line)

    def test_rewritten_antigravity_model_is_not_reported_as_a_mismatch(self):
        # Agy suffix rewrite: asked gemini-x-max, the cap rewrites the id to gemini-x-high.
        events = [{"event": "init", "init": {"model": "gemini-x-high"}}]
        plain = self.job("antigravity", events, model="gemini-x-max")
        self.assertIn("Asked for gemini-x-max, but the worker reports gemini-x-high.", self.first_block(plain)[0])
        capped = self.job("antigravity", events, model="gemini-x-max")
        jobs.update_status(capped, attempts=[{"effective_model": "gemini-x-high", "effective_effort": "high"}])
        line = self.first_block(capped)[0]
        self.assertIn("gemini-x-high", line)
        self.assertNotIn("Asked for", line)

    def opencode_job(self, **options):
        events = [{"type": "step_start", "sessionID": "ses_test1234", "part": {}},
                  {"type": "text", "sessionID": "ses_test1234", "part": {"text": "Reading files."}}]
        return self.job("opencode", events, model="opencode/deepseek-v4.1-flash-free", **options)

    def test_opencode_without_its_session_store_says_so(self):
        line = self.first_block(self.opencode_job())[0]
        self.assertTrue(line.startswith("| I'm Haiku 5.5 (effort low), the relay agent for OpenCode."))
        self.assertIn("OpenCode didn't report which model it runs; asked for opencode/deepseek-v4.1-flash-free.", line)

    def test_opencode_model_and_variant_from_its_session_store(self):
        import sqlite3

        folder = Path(os.environ["HOME"]) / ".local" / "share" / "opencode"
        folder.mkdir(parents=True)
        with sqlite3.connect(folder / "opencode.db") as db:  # the session_message table of OpenCode 2.x
            db.execute("create table session_message (id text, session_id text, type text, seq integer, data text)")
            db.execute("create table credential (id text, value text)")
            for seq, data in enumerate(({"agent": "csa-worker"},
                                        {"model": {"id": "deepseek-v4.1-flash-free", "providerID": "opencode",
                                                   "variant": "max"}})):
                db.execute("insert into session_message values (?, ?, 'x', ?, ?)",
                           (f"m{seq}", "ses_test1234", seq, json.dumps(data)))
        db.close()
        with patch.dict(os.environ, {"USERPROFILE": os.environ["HOME"]}):
            line = self.first_block(self.opencode_job(effort="max"))[0]
        self.assertEqual(line, "| I'm Haiku 5.5 (effort low), the relay agent for OpenCode opencode/deepseek-v4.1-flash-free "
                               "(effort max). Read from my transcript and OpenCode's session store.")

    def test_a_long_relay_transcript_is_searched_from_its_end(self):
        relay = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / "C--work" / SESSION / "subagents" / "agent-a1.jsonl"
        early = [{"type": "user", "message": {"content": "x" * 500}}] * 4
        write_lines(relay, early + [assistant("claude-haiku-5-5", "medium") | {"note": INBOX}])
        with patch.object(identity, "SEARCH_BYTES", 300):
            self.assertEqual(identity.relay_identity([INBOX]), ("claude-haiku-5-5", "medium"))
            write_lines(relay, [assistant("claude-haiku-5-5", "medium") | {"note": INBOX}] + early)
            self.assertIsNone(identity.relay_identity([INBOX]))  # only an old mention: not this call's relay

    def test_relay_found_by_job_id_on_later_calls_and_unknown_elsewhere(self):
        job = self.job("antigravity", [{"event": "init", "init": {"model": "gemini-4-hydrogen-high"}}])
        [line] = self.first_block(job, marker=None)
        self.assertEqual(line, "| I'm the relay agent for Antigravity gemini-4-hydrogen-high. Read from the worker's "
                               "start event. My own model isn't visible from here.")
        os.environ.pop("CLAUDE_CODE_SESSION_ID")
        self.assertIsNone(identity.relay_identity([INBOX]))
