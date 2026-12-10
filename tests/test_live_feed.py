"""`csa peek <job> --json --since <cursor>`: the live feed the Agents pane polls every few seconds.

Each read returns only what is new since the cursor (thinking, steps, messages, notes), plus the
job's state, heartbeat and cost, and a new cursor. The event shapes below are the ones the CLIs
write, checked against real job logs on the owner's PC (docs/research/2026-12-08-live-view).
"""

import contextlib
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import cli, jobs, live, messages
from cli_subagents.fsutil import process_start_time, write_text

DEEPSEEK = "deepseek/deepseek-v4.1-flash-1017"


def claude_thinking(text, signature="sig"):
    return {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": text, "signature": signature}]}}


def claude_tool(call_id, name, data):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": name, "input": data}]}}


def claude_text(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def claude_result_event(cost=0.25):
    return {"type": "result", "subtype": "success", "session_id": "s-1", "total_cost_usd": cost, "result": "done",
            "usage": {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0}}


class FeedBase(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()

    def make_job(self, runtime="claude", events=(), model="claude-opus-5-5", **status):
        # OpenCode jobs need its binary; CI runners have none, so a fake stands in.
        fake = [sys.executable, str(Path(__file__).with_name("fake_opencode.py"))]
        with patch.dict(os.environ, {"CLI_SUBAGENTS_OPENCODE_COMMAND": json.dumps(fake)}):
            job = jobs.create_job(runtime=runtime, prompt="task", cwd=str(self.project), model=model, start=False)["job_id"]
        self.append(job, events)
        now = time.time()
        jobs.update_status(job, **{"state": "running", "account": "a1", "started_at": now - 75,
                                   "runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid()),
                                   **status})
        return job

    def append(self, job, events, raw=""):
        with (jobs.job_dir(job) / "events.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
            stream.write("".join(json.dumps(event) + "\n" for event in events) + raw)

    def finish(self, job, outcome="success"):
        write_text(jobs.job_dir(job) / "result.md", "all done")
        jobs.update_status(job, state="done", outcome=outcome, finished_at=time.time())

    def kinds(self, data):
        return [(item["kind"], item["text"]) for item in data["items"]]


class ThinkingPerRuntimeTests(FeedBase):
    def test_claude_thinking_blocks_become_thinking_items(self):
        job = self.make_job(events=[claude_thinking("The parser drops the timezone.\nCheck parse_date first."),
                                    claude_tool("t1", "Read", {"file_path": str(self.project / "parser.py")}),
                                    claude_text("Found it; fixing now.")])
        data = live.feed(job, None)
        self.assertEqual(self.kinds(data), [
            ("thinking", "The parser drops the timezone.\nCheck parse_date first."),
            ("step", "tool: Read · " + str(self.project / "parser.py")),
            ("message", "Found it; fixing now."),
        ])

    def test_omitted_claude_thinking_shows_nothing_and_never_an_empty_item(self):
        # Opus 5.5 and other Claude 5 models default to display "omitted": the block has a signature only.
        job = self.make_job(events=[claude_thinking(""), claude_tool("t1", "Bash", {"command": "pytest -q"})])
        data = live.feed(job, None)
        self.assertEqual([kind for kind, _ in self.kinds(data)], ["step"])
        self.assertEqual(data["heartbeat"], "Opus: running tests")

    def test_deepseek_reasoning_through_the_claude_runtime(self):
        job = self.make_job(model=DEEPSEEK, events=[claude_thinking("Let me look at the failing test first.")],
                            account="deepseek")
        data = live.feed(job, None)
        self.assertEqual(self.kinds(data), [("thinking", "Let me look at the failing test first.")])
        self.assertEqual(data["heartbeat"], "DeepSeek: thinking")

    def test_codex_reasoning_items_keep_their_full_summary(self):
        text = "**Planning the fix**\n\nI'll read the parser, then run the date tests. Then the CLI tests."
        job = self.make_job(runtime="codex", model="gpt-6.2-sol", events=[
            {"type": "thread.started", "thread_id": "th-1"},
            {"type": "item.completed", "item": {"id": "r1", "type": "reasoning", "text": text}},
            {"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "pytest -q"}},
            {"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "command": "pytest -q",
                                                "exit_code": 1}},
        ])
        data = live.feed(job, None)
        self.assertIn(("thinking", text), self.kinds(data))
        self.assertIn(("step", "$ pytest -q\n  exit 1"), self.kinds(data))
        self.assertEqual(data["heartbeat"], "Codex: running tests")

    def test_opencode_reasoning_parts(self):
        job = self.make_job(runtime="opencode", model="opencode/deepseek-v4.1-flash-free", events=[
            {"type": "step_start", "sessionID": "ses-1", "part": {"id": "st1", "type": "step-start"}},
            {"type": "reasoning", "sessionID": "ses-1", "part": {"id": "p1", "type": "reasoning",
                                                                  "text": "Need to read the config loader."}},
            {"type": "tool_use", "sessionID": "ses-1", "part": {"id": "p2", "tool": "read", "state": {
                "status": "completed", "input": {"filePath": "src/config.py"}, "output": "..."}}},
        ])
        data = live.feed(job, None)
        self.assertIn(("thinking", "Need to read the config loader."), self.kinds(data))
        self.assertEqual(data["heartbeat"], "DeepSeek: reading src/config.py")

    def test_antigravity_streams_no_thinking_but_its_steps_and_finished_replies_show(self):
        job = self.make_job(runtime="antigravity", model="gemini-4-neon-high", events=[
            {"event": "init", "init": {"model": "gemini-4-neon-high"}},
            {"event": "step_update", "step_update": {"step_index": 1, "step_type": "tool", "tool_name": "run_command",
                                                     "tool_info": {"parameters": {"CommandLine": "pytest -q"}}}},
            {"event": "step_update", "step_update": {"step_index": 2, "step_type": "agent_response",
                                                     "text_delta": "Tests "}},
        ])
        first = live.feed(job, None)
        # The reply is still streaming: it waits, and the cursor stays before it.
        self.assertEqual([kind for kind, _ in self.kinds(first)], ["notice", "step"])
        self.append(job, [{"event": "step_update", "step_update": {"step_index": 2, "step_type": "agent_response",
                                                                   "text_delta": "pass."}},
                          {"event": "step_update", "step_update": {"step_index": 3, "step_type": "tool",
                                                                   "tool_name": "view_file"}}])
        second = live.feed(job, first["cursor"])
        self.assertEqual(self.kinds(second)[0], ("message", "Tests pass."))
        self.assertEqual(second["steps"], 2)

    def test_thinking_is_cleaned_and_capped_like_other_worker_text(self):
        job = self.make_job(events=[claude_thinking("\x1b[31mred\x1b[0m and " + "x" * 9000)])
        item = live.feed(job, None)["items"][0]
        self.assertTrue(item["text"].startswith("red and x"))
        self.assertNotIn("\x1b", item["text"])
        self.assertLessEqual(len(item["text"]), live.ITEM_CHARS)
        self.assertTrue(item["text"].endswith("..."))


class CursorTests(FeedBase):
    def test_a_read_with_nothing_new_returns_no_items_and_keeps_the_heartbeat(self):
        job = self.make_job(events=[claude_tool("t1", "Bash", {"command": "pytest -q"})])
        first = live.feed(job, None)
        again = live.feed(job, first["cursor"])
        self.assertEqual(again["items"], [])
        self.assertFalse(again["reset"])
        self.assertTrue(again["running"])
        self.assertEqual(again["heartbeat"], "Opus: running tests")
        self.assertEqual(again["steps"], 1)
        self.assertNotIn("cost", again)  # unchanged since the last read

    def test_new_events_only(self):
        job = self.make_job(events=[claude_thinking("first thought")])
        first = live.feed(job, None)
        self.append(job, [claude_thinking("second thought"),
                          claude_tool("t1", "Edit", {"file_path": str(self.project / "a.py")})])
        second = live.feed(job, first["cursor"])
        self.assertEqual(self.kinds(second), [("thinking", "second thought"),
                                              ("step", "tool: Edit · " + str(self.project / "a.py"))])
        self.assertEqual(second["heartbeat"], "Opus: editing a.py")

    def test_a_half_written_line_waits_for_the_next_read(self):
        job = self.make_job(events=[claude_thinking("one")])
        line = json.dumps(claude_thinking("two"))
        self.append(job, [], raw=line[:20])
        first = live.feed(job, None)
        self.assertEqual(self.kinds(first), [("thinking", "one")])
        self.append(job, [], raw=line[20:] + "\n")
        self.assertEqual(self.kinds(live.feed(job, first["cursor"])), [("thinking", "two")])

    def test_a_truncated_log_resets_the_view(self):
        job = self.make_job(events=[claude_thinking("old " * 50), claude_thinking("older")])
        first = live.feed(job, None)
        (jobs.job_dir(job) / "events.jsonl").write_text(json.dumps(claude_thinking("new")) + "\n", encoding="utf-8")
        data = live.feed(job, first["cursor"])
        self.assertTrue(data["reset"])
        self.assertEqual(self.kinds(data), [("thinking", "new")])

    def test_a_replaced_log_of_the_same_size_resets_the_view(self):
        job = self.make_job(events=[claude_thinking("aaaa")])
        first = live.feed(job, None)
        (jobs.job_dir(job) / "events.jsonl").write_text(json.dumps(claude_thinking("bbbb")) + "\n", encoding="utf-8")
        data = live.feed(job, first["cursor"])
        self.assertTrue(data["reset"])
        self.assertEqual(self.kinds(data), [("thinking", "bbbb")])

    def test_a_damaged_cursor_is_an_error(self):
        job = self.make_job()
        for cursor in ("garbage!", "eyJ2Ijo5fQ"):
            with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                live.feed(job, cursor)

    def test_a_finished_job_stops_the_feed_with_its_cost(self):
        job = self.make_job(events=[claude_thinking("almost there")])
        first = live.feed(job, None)
        self.append(job, [claude_text("Done."), claude_result_event(0.25)])
        self.finish(job)
        data = live.feed(job, first["cursor"])
        self.assertFalse(data["running"])
        self.assertEqual(data["state"], "done")
        self.assertEqual(data["outcome"], "success")
        self.assertIn(("message", "Done."), self.kinds(data))
        self.assertAlmostEqual(data["cost"]["usd"], 0.25)
        self.assertIsNone(data["heartbeat"])

    def test_finished_outcome_is_verbatim_not_the_collapsed_pane_word(self):
        # X-2/G2: peek's JSON row reports the status outcome verbatim; the live
        # feed must too, while "state" keeps the pane word.
        job = self.make_job(events=[claude_thinking("almost there")])
        self.finish(job, outcome="timeout")
        data = live.feed(job, None)
        self.assertFalse(data["running"])
        self.assertEqual(data["state"], "failed")
        self.assertEqual(data["outcome"], "timeout")

    def test_notes_and_questions_for_the_manager_appear_once(self):
        job = self.make_job()
        messages.post_from_worker(job, "halfway through")
        first = live.feed(job, None)
        self.assertEqual(self.kinds(first), [("note", "halfway through")])
        messages.post_from_worker(job, "Which branch?", kind="question")
        second = live.feed(job, first["cursor"])
        self.assertEqual(self.kinds(second), [("question", "Which branch?")])
        self.assertEqual(second["state"], "waiting")
        self.assertEqual([q["text"] for q in second["open_questions"]], ["Which branch?"])

    def test_limit_keeps_the_newest_items_and_counts_the_rest(self):
        job = self.make_job(events=[claude_thinking(f"thought {n}") for n in range(30)])
        data = live.feed(job, None, limit=5)
        self.assertEqual([text for _, text in self.kinds(data)], [f"thought {n}" for n in range(25, 30)])
        self.assertEqual(data["skipped"], 25)

    def test_the_cursor_carries_on_across_many_reads(self):
        job = self.make_job()
        cursor = None
        seen = []
        for n in range(5):
            self.append(job, [claude_tool(f"t{n}", "Bash", {"command": f"echo {n}"})])
            data = live.feed(job, cursor)
            cursor = data["cursor"]
            seen += [text for _, text in self.kinds(data)]
        self.assertEqual(seen, [f"tool: Bash · echo {n}" for n in range(5)])
        self.assertEqual(data["steps"], 5)


    def test_a_step_updated_after_the_cursor_is_not_shown_twice(self):
        tool = {"step_index": 1, "step_type": "tool", "tool_name": "run_command",
                "tool_info": {"parameters": {"CommandLine": "pytest -q"}}}
        job = self.make_job(runtime="antigravity", model="gemini-4-neon-high",
                            events=[{"event": "step_update", "step_update": tool}])
        first = live.feed(job, None)
        self.append(job, [{"event": "step_update", "step_update": {**tool, "duration_seconds": 3}}])
        second = live.feed(job, first["cursor"])
        self.assertEqual(second["items"], [])
        self.assertEqual(second["steps"], 1)

    def test_an_opencode_session_is_not_announced_again_on_every_read(self):
        start = {"type": "step_start", "sessionID": "ses-1", "part": {"id": "st", "type": "step-start"}}
        job = self.make_job(runtime="opencode", model="opencode/deepseek-v4.1-flash-free", events=[start])
        first = live.feed(job, None)
        self.assertEqual(self.kinds(first), [("notice", "started: OpenCode session")])
        self.append(job, [start])
        self.assertEqual(live.feed(job, first["cursor"])["items"], [])


class CommandLineTests(FeedBase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_peek_since_prints_the_feed(self):
        job = self.make_job(events=[claude_thinking("hm")])
        code, text, _ = self.run_cli("peek", job, "--json", "--since", "0")
        self.assertEqual(code, 0)
        data = json.loads(text)
        self.assertEqual(self.kinds(data), [("thinking", "hm")])
        code, text, _ = self.run_cli("peek", job, "--json", "--since", data["cursor"])
        self.assertEqual(json.loads(text)["items"], [])

    def test_since_needs_json(self):
        job = self.make_job()
        code, _, err = self.run_cli("peek", job, "--since", "0")
        self.assertEqual(code, 2)
        self.assertIn("--since", err)

    def test_plain_peek_json_is_unchanged(self):
        job = self.make_job(events=[claude_thinking("hm")])
        code, text, _ = self.run_cli("peek", job, "--json")
        data = json.loads(text)
        self.assertNotIn("cursor", data)
        self.assertIn("verdict", data)



class ClaudeThinkingSummaryTests(FeedBase):
    """Claude 5 models default to thinking display "omitted": empty blocks. csa asks for summaries."""

    def job_settings(self, model="claude-opus-5-5"):
        job = jobs.create_job(runtime="claude", prompt="task", cwd=str(self.project), model=model)
        status = jobs.wait_for(job["job_id"], 60)
        self.assertEqual(status["state"], "done", status)
        argv = self.records()[-1]["argv"]
        return json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))

    def test_claude_workers_ask_for_thinking_summaries(self):
        self.assertIs(self.job_settings()["showThinkingSummaries"], True)

    def test_the_users_own_choice_wins(self):
        (self.primary / "settings.json").write_text(json.dumps({"showThinkingSummaries": False}), encoding="utf-8")
        self.assertIs(self.job_settings()["showThinkingSummaries"], False)

    def test_accounts_on_another_endpoint_are_left_alone(self):
        # OpenRouter's DeepSeek already sends its full reasoning; a gateway may reject an unknown field.
        for name in ("a1", "a2"):
            home = self.root / "homes" / name
            home.mkdir(parents=True, exist_ok=True)
            (home / "settings.json").write_text(json.dumps({"env": {"ANTHROPIC_BASE_URL": "https://openrouter.ai/api"}}),
                                                encoding="utf-8")
        self.assertNotIn("showThinkingSummaries", self.job_settings(DEEPSEEK))


if __name__ == "__main__":
    unittest.main()
