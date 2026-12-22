"""Properties of one job's run: no failure counts as a success (nor the reverse), the worker's own
words never decide the outcome, and no turn, failover or odd character loses the task or a message."""

import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from cli_subagents import jobs, messages
from cli_subagents.config import Account
from cli_subagents.fsutil import read_json, read_text, write_text
from cli_subagents.runner import Runner
from cli_subagents.runtimes import get_runtime
from cli_subagents.runtimes.base import (
    AUTH, CANCELLED, ERROR, NO_ACCOUNT, PAUSED, SUCCESS, TIMEOUT, USAGE_LIMIT, AttemptResult,
)

# What each CLI says when a run fails for one reason.
FAILURES = {
    "claude": {"limit": "You've hit your usage limit", "auth": "Not logged in. Please run /login",
               "capacity": "API Error: 529 overloaded_error"},
    "codex": {"limit": "You've hit your usage limit. Try again at 5pm.", "auth": "401 Unauthorized",
              "capacity": "Selected model is at capacity."},
    "antigravity": {"limit": "RESOURCE_EXHAUSTED: quota reached", "auth": "You are not signed in",
                    "capacity": "503 UNAVAILABLE: the model is overloaded"},
    "opencode": {"limit": "Too many requests", "auth": "Invalid API key", "capacity": "The model is overloaded"},
}
KINDS = {"limit": "provider.rate-limit", "auth": "provider.auth", "capacity": "provider.internal"}
OUTCOMES = {"limit": USAGE_LIMIT, "auth": AUTH, "capacity": ERROR, "storage": ERROR, "other": ERROR}
MALFORMED = ('{"type": "assistant", "message": "x"}', '{"type": "item.completed", "item": "x"}', '{"type": "result"',
             '{"event": "step_update", "step_update": {"step_index": "x"}}', '[]', 'null', 'Warning: usage limit',
             '{"type": "text", "part": 7}', '{"type": "system", "subtype": "init", "plugins": 5}')


def says(runtime, text, index):
    return {"claude": {"type": "assistant", "session_id": "s", "message": {"content": [{"type": "text", "text": text}]}},
            "codex": {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
            "antigravity": {"event": "step_update", "conversation_id": "s",
                            "step_update": {"step_type": "agent_response", "step_index": index, "text_delta": text}},
            "opencode": {"type": "text", "sessionID": "s", "part": {"id": f"p{index}", "text": text}}}[runtime]


def retried(runtime, text):
    """An error the CLI got over by itself."""

    return {"claude": {"type": "system", "subtype": "api_retry", "error": text},
            "codex": {"type": "error", "message": text},
            "antigravity": {"event": "step_update", "step_update": {"step_type": "tool", "step_index": 90, "error": text}},
            "opencode": {"type": "retry", "error": {"type": "provider.rate-limit", "message": text}}}[runtime]


def success(runtime, text):
    return {"claude": {"type": "result", "subtype": "success", "is_error": False, "result": text, "session_id": "s"},
            "codex": {"type": "turn.completed", "usage": {}},
            "antigravity": {"event": "result", "result": {"status": "SUCCESS", "response": text}},
            "opencode": {"type": "step_finish", "sessionID": "s", "part": {"id": "end", "reason": "stop"}}}[runtime]


def failure(runtime, kind, text, g):
    error = g.choice(({"message": text}, text))
    return {"claude": {"type": "result", "subtype": g.choice(("success", "error_during_execution")), "is_error": True,
                       "session_id": "s", **g.choice(({"result": text}, {"errors": [text]}))},
            "codex": {"type": "turn.failed", "error": error},
            "antigravity": {"event": "result", "result": {"status": "ERROR", "error": error}},
            "opencode": {"type": "error", "sessionID": "s",
                         "error": {"type": KINDS.get(kind, "unknown"), "message": text}}}[runtime]


class OutcomeProperties(unittest.TestCase):
    """3e9df4e, f30e3a5 (RT-25, RT-26), 7dc05d4 (L3)."""

    @prop(cases=600)
    def test_the_outcome_is_what_the_cli_reported_not_what_the_worker_wrote(self, g):
        runtime = g.choice(tuple(FAILURES))
        kind = g.choice(("success", "bad exit", "no end", *OUTCOMES))
        noise = [*FAILURES[runtime].values(), "all tests passed", "disk quota exceeded"]
        lines = []
        for index in range(g.integer(0, 4)):
            if g.boolean(0.3):
                lines.append(g.choice(MALFORMED))
            lines.append(json.dumps(says(runtime, g.choice(noise), index)))
        recovered = g.boolean(0.3)
        if recovered:
            lines.append(json.dumps(retried(runtime, g.choice(noise))))
        lines.append(json.dumps(says(runtime, "the answer", 50)))
        text = FAILURES[runtime].get(kind, "could not write the session: disk quota exceeded" if kind == "storage"
                                     else "something broke")
        exit_code, stderr = 0, g.choice(("", "warning: old config key\n"))
        if kind in OUTCOMES:
            if runtime == "codex" and g.boolean(0.3):
                lines.append(json.dumps(success(runtime, "the answer")))  # a turn can finish and the run still fail
            lines.append(json.dumps(failure(runtime, kind, text, g)))
            exit_code = g.choice((0, 1, None))
            if (runtime, kind) == ("codex", "limit"):
                stderr += g.choice(("", "ERROR: 401 Unauthorized\n"))
        elif kind != "no end":
            lines.append(json.dumps(success(runtime, "the answer")))
        if kind == "bad exit" or (kind == "no end" and runtime == "opencode"):  # OpenCode sends no final event
            exit_code = g.choice((1, 2, -9, 3221225786, None))
        parser = get_runtime(runtime).new_parser()
        runner = SimpleNamespace(spec=SimpleNamespace(runtime=runtime))
        for line in lines:
            Runner._handle_line(runner, line.encode(), parser, Account("a1", None))
        result = parser.finish(exit_code, stderr)
        self.assertEqual(result.outcome == SUCCESS, kind == "success", result)
        self.assertEqual(result.text, "the answer")
        if kind in KINDS or (kind in OUTCOMES and not recovered):
            self.assertEqual((result.outcome, result.at_capacity), (OUTCOMES[kind], kind == "capacity"), result)


class RunProperties(TempHome):
    """a832269, 071d3c2 (CORE-6), c69a025, a6c621b (CORE-10), 9b95c95, 408dc34."""

    @prop(cases=60)
    def test_every_worker_knows_the_whole_task_and_the_job_ends_as_its_last_attempt(self, g):
        case = self.home / f"case-{g.random.getrandbits(48)}"
        case.mkdir()
        names = ["a1", "a2", "a3"][:g.integer(1, 3)]
        self.write_config(names)
        (case / "config.toml").write_bytes((self.home / "config.toml").read_bytes())
        self.enterContext(patch.dict(os.environ, {"CLI_SUBAGENTS_HOME": str(case)}))
        runtime = g.choice(("claude", "codex"))
        pinned = g.choice((None, None, "a1")) if runtime == "claude" else None
        job = jobs.create_job(runtime=runtime, prompt="TASK", cwd=str(self.project), account=pinned, start=False)["job_id"]
        runner = Runner(job)
        runner.runtime_config.accounts = [Account(name, self.root / name) for name in names]
        known = {}  # conversation -> what its worker was told
        accepted, used, results = [], [], []

        def wait_for_account(excluded, prefer=None, pinned=None, cache_owner=None):
            free = [name for name in names if name not in excluded and pinned in (None, name)]
            return SimpleNamespace(account=runner.runtime_config.find(g.choice(free)), release=lambda: None) if free else None

        def attempt(lease, prompt, session=None, owner=None, fallback=None):
            account = lease.account.name
            used.append(account)
            runner.attempts.append({"account": account})
            due = ["TASK", *(text for text in accepted if text not in unread())]
            outcome = g.choice((SUCCESS, SUCCESS, SUCCESS, USAGE_LIMIT, "not started", "capacity", ERROR, TIMEOUT, "stop"))
            if outcome == "not started":
                results.append(AttemptResult(AUTH, message="no login", before_start=True))
                return results[-1]
            if session and owner != account and (not hasattr(runner.runtime, "transfer_session") or g.boolean(0.3)):
                session, prompt = None, fallback  # as _execute_attempt does when the copy fails
            told = known.get(session, "") + "\n" + prompt
            for text in due:
                self.assertIn(text, told)
            session = session or f"s{len(used)}"
            known[session] = told
            for _ in range(g.integer(0, 2)):
                text = f"message-{len(accepted)}."
                self.assertIsNotNone(messages.queue_for_worker(job, text))
                accepted.append(text)
            if outcome == "stop":
                outcome = g.choice((CANCELLED, PAUSED))
                write_text(runner.folder / {CANCELLED: "cancel", PAUSED: "pause"}[outcome], "now")
            # A CLI can cut its JSON text between the two halves of an emoji.
            answer = f"answer {len(used)} " + g.choice(("", "\U0001f600", json.loads('"\\ud83d"')))
            runner.status(state="running", progress={"last_text": answer})
            results.append(AttemptResult(ERROR if outcome == "capacity" else outcome, text=answer, message="why " + answer,
                                         session_id=session, at_capacity=outcome == "capacity"))
            return results[-1]

        def unread():
            return {record["text"] for record in messages.undelivered(job)}

        with patch.object(runner, "_wait_for_account", wait_for_account), patch.object(runner, "_attempt", attempt), \
                patch.object(runner, "_publish_cooldown"), patch.object(runner, "_wait_for_capacity", return_value=None):
            code = runner.run()
        status = read_json(runner.folder / "status.json")
        last = results[-1]
        # A follow-up that no account could start ends as no_account, whatever kept the last one from starting.
        self.assertIn(status["outcome"], (last.outcome, NO_ACCOUNT) if last.before_start else (last.outcome,))
        self.assertEqual(status["state"], "paused" if last.outcome == PAUSED else "done")
        self.assertEqual(code == 0, last.outcome == SUCCESS)
        self.assertTrue(jobs.is_pending(job))
        told = "\n".join(known.values())
        result = read_text(runner.folder / "result.md") if (runner.folder / "result.md").exists() else ""
        for text in accepted:
            self.assertTrue(text in told or text in result, text)
        if last.text:
            self.assertIn(last.text.split(" \ud83d")[0].strip(), result)
        if pinned:
            self.assertEqual(set(used), {"a1"})


if __name__ == "__main__":
    unittest.main()
