"""Live-feed cost must be carried in the cursor, not recounted from byte 0 every poll.

The pane polls `live.feed` every few seconds. The cursor used to carry only the byte
offset, so any poll that saw a cost event re-read the whole events.jsonl through
`event_rows` to rebuild the total. These tests pin the exact cost values across
poll boundaries (golden numbers, hand-computed from the seeded events) and count
the bytes actually read from events.jsonl on a later poll: a poll with a small
suffix must not read the prefix back.
"""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from test_live_feed import FeedBase, claude_result_event, claude_thinking
from cli_subagents import jobs, live


class CountingStream:
    """Wraps a binary stream and tallies the bytes handed out by read/iteration."""

    def __init__(self, stream, counter):
        self._stream = stream
        self._counter = counter
        self._iterator = iter(stream)

    def __enter__(self):
        self._stream.__enter__()
        return self

    def __exit__(self, *exc):
        return self._stream.__exit__(*exc)

    def read(self, size=-1):
        data = self._stream.read(size)
        self._counter[0] += len(data)
        return data

    def seek(self, *args):
        return self._stream.seek(*args)

    def tell(self):
        return self._stream.tell()

    def __iter__(self):
        return self

    def __next__(self):
        line = next(self._iterator)
        self._counter[0] += len(line)
        return line


def counting_open(counter):
    real_open = Path.open

    def _open(self, mode="r", *args, **kwargs):
        stream = real_open(self, mode, *args, **kwargs)
        if self.name == "events.jsonl" and "b" in mode:
            return CountingStream(stream, counter)
        return stream

    return _open


def filled(count, start=0):
    return [claude_thinking(f"filler thought {n} " + "x" * 40) for n in range(start, start + count)]


def result(cost, tokens):
    event = claude_result_event(cost)
    event["usage"] = tokens
    return event


class IncrementalCostTests(FeedBase):
    def test_second_poll_cost_is_exact_without_rereading_the_prefix(self):
        # Golden totals: three billed results spread through a long filler log,
        # the last one ending exactly at the first cursor (the boundary case).
        seed = (
            [{"type": "system", "subtype": "init", "session_id": "s-1", "model": "claude-opus-5-5"}]
            + filled(200)
            + [result(0.25, {"input_tokens": 100, "output_tokens": 10,
                             "cache_read_input_tokens": 5, "cache_creation_input_tokens": 2})]
            + filled(200, 200)
            + [result(0.50, {"input_tokens": 200, "output_tokens": 20,
                             "cache_read_input_tokens": 5, "cache_creation_input_tokens": 2})]
            + filled(200, 400)
            + [result(0.75, {"input_tokens": 300, "output_tokens": 30,
                             "cache_read_input_tokens": 5, "cache_creation_input_tokens": 2})]
        )
        job = self.make_job(events=seed)
        path = jobs.job_dir(job) / "events.jsonl"
        size_before = path.stat().st_size
        first = live.feed(job, None)
        self.assertEqual(first["cost"], {"usd": 1.5, "kind": "api_estimate", "tokens": {
            "input": 600, "output": 60, "cache_read": 15, "cache_write": 6}})

        self.append(job, filled(3, 600) + [result(1.0, {"input_tokens": 400, "output_tokens": 40,
                                                         "cache_read_input_tokens": 5,
                                                         "cache_creation_input_tokens": 2}),
                                           claude_thinking("last thought")])
        counter = [0]
        with patch.object(Path, "open", counting_open(counter)):
            second = live.feed(job, first["cursor"])
        self.assertEqual(second["cost"], {"usd": 2.5, "kind": "api_estimate", "tokens": {
            "input": 1000, "output": 100, "cache_read": 20, "cache_write": 8}})
        self.assertEqual(self.kinds(second)[-1], ("thinking", "last thought"))
        # The suffix since the cursor is a handful of lines (plus the 64-byte
        # checksum window); reading the prefix back would be ~size_before bytes.
        self.assertLess(counter[0], size_before // 4)

    def test_old_cursor_without_cost_state_recounts_exactly_once_and_upgrades(self):
        job = self.make_job(events=filled(50) + [result(0.25, {"input_tokens": 10, "output_tokens": 1,
                                                                "cache_read_input_tokens": 0,
                                                                "cache_creation_input_tokens": 0})])
        first = live.feed(job, None)
        state = live.decode_cursor(first["cursor"])
        state.pop("k", None)
        state["v"] = 1
        old_cursor = live.encode_cursor(state)
        self.append(job, [result(0.50, {"input_tokens": 20, "output_tokens": 2,
                                        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})])
        second = live.feed(job, old_cursor)
        self.assertFalse(second["reset"])
        self.assertEqual(second["cost"], {"usd": 0.75, "kind": "api_estimate", "tokens": {
            "input": 30, "output": 3, "cache_read": 0, "cache_write": 0}})
        upgraded = live.decode_cursor(second["cursor"])
        self.assertEqual(upgraded.get("v"), 2)
        self.assertIn("k", upgraded)

    def test_malformed_cost_state_falls_back_to_a_full_recount(self):
        job = self.make_job(events=filled(20) + [result(0.25, {"input_tokens": 10, "output_tokens": 1,
                                                                "cache_read_input_tokens": 0,
                                                                "cache_creation_input_tokens": 0})])
        first = live.feed(job, None)
        state = live.decode_cursor(first["cursor"])
        state["k"] = {"tokens": "junk", "usd": -5}
        self.append(job, [result(0.25, {"input_tokens": 10, "output_tokens": 1,
                                        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})])
        second = live.feed(job, live.encode_cursor(state))
        self.assertEqual(second["cost"], {"usd": 0.5, "kind": "api_estimate", "tokens": {
            "input": 20, "output": 2, "cache_read": 0, "cache_write": 0}})

    def test_snapshot_with_deleted_token_key_falls_back_to_a_full_recount(self):
        # A snapshot missing a token key must not quietly zero that counter on
        # restore (cache_read would come back 5 instead of the recount's 10).
        usage = {"input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 5,
                 "cache_creation_input_tokens": 0}
        for tamper in (lambda k: k["t"].pop("cache_read"),
                       lambda k: k["t"].update(bogus=1),
                       lambda k: k.update(t={})):
            with self.subTest(tamper=tamper):
                job = self.make_job(events=filled(20) + [result(0.25, usage)])
                first = live.feed(job, None)
                state = live.decode_cursor(first["cursor"])
                tamper(state["k"])
                self.append(job, [result(0.25, usage)])
                second = live.feed(job, live.encode_cursor(state))
                self.assertEqual(second["cost"], {"usd": 0.5, "kind": "api_estimate", "tokens": {
                    "input": 20, "output": 2, "cache_read": 10, "cache_write": 0}})

    def test_snapshot_with_bogus_kind_falls_back_to_a_full_recount(self):
        usage = {"input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 5,
                 "cache_creation_input_tokens": 0}
        job = self.make_job(events=filled(20) + [result(0.25, usage)])
        first = live.feed(job, None)
        state = live.decode_cursor(first["cursor"])
        state["k"]["kind"] = "bogus"
        self.append(job, [result(0.25, usage)])
        second = live.feed(job, live.encode_cursor(state))
        self.assertEqual(second["cost"], {"usd": 0.5, "kind": "api_estimate", "tokens": {
            "input": 20, "output": 2, "cache_read": 10, "cache_write": 0}})

    def test_truncated_log_discards_the_carried_cost(self):
        job = self.make_job(events=filled(50) + [result(0.25, {"input_tokens": 10, "output_tokens": 1,
                                                                "cache_read_input_tokens": 0,
                                                                "cache_creation_input_tokens": 0})])
        first = live.feed(job, None)
        path = jobs.job_dir(job) / "events.jsonl"
        path.write_text(json.dumps(result(0.50, {"input_tokens": 7, "output_tokens": 3,
                                                  "cache_read_input_tokens": 0,
                                                  "cache_creation_input_tokens": 0})) + "\n", encoding="utf-8")
        second = live.feed(job, first["cursor"])
        self.assertTrue(second["reset"])
        self.assertEqual(second["cost"], {"usd": 0.5, "kind": "api_estimate", "tokens": {
            "input": 7, "output": 3, "cache_read": 0, "cache_write": 0}})

    def test_codex_pending_turn_is_flushed_once_across_polls(self):
        usage1 = {"input_tokens": 1000, "output_tokens": 100, "cached_input_tokens": 200,
                  "cache_write_input_tokens": 50}
        usage2 = {"input_tokens": 500, "output_tokens": 50, "cached_input_tokens": 100,
                  "cache_write_input_tokens": 0}
        job = self.make_job(runtime="codex", model="gpt-6.2-sol", events=[
            {"type": "thread.started", "thread_id": "th-1"},
            {"type": "turn.completed", "usage": usage1},
        ])
        first = live.feed(job, None)
        # Poll 1 ends mid-thread: the pending turn shows via finish()'s flush.
        self.assertEqual(first["cost"]["tokens"],
                         {"input": 750, "output": 100, "cache_read": 200, "cache_write": 50})
        self.append(job, [{"type": "thread.started", "thread_id": "th-2"},
                          {"type": "turn.completed", "usage": usage2}])
        second = live.feed(job, first["cursor"])
        self.assertEqual(second["cost"]["tokens"],
                         {"input": 1150, "output": 150, "cache_read": 300, "cache_write": 50})
        self.finish(job)
        third = live.feed(job, second["cursor"])
        self.assertEqual(third["cost"], second["cost"])

    def test_opencode_duplicate_step_across_polls_counts_once(self):
        def step(step_id, tokens):
            return {"type": "step_finish", "part": {"id": step_id, "tokens": tokens}}

        job = self.make_job(runtime="opencode", model="opencode/deepseek-v4.1-flash-free", events=[
            step("s1", {"input": 10, "output": 5, "cache": {"read": 3, "write": 2}})])
        first = live.feed(job, None)
        self.assertEqual(first["cost"]["tokens"],
                         {"input": 10, "output": 5, "cache_read": 3, "cache_write": 2})
        self.append(job, [step("s1", {"input": 10, "output": 5, "cache": {"read": 3, "write": 2}}),
                          step("s2", {"input": 20, "output": 7, "cache": {"read": 1, "write": 0}})])
        second = live.feed(job, first["cursor"])
        self.assertEqual(second["cost"]["tokens"],
                         {"input": 30, "output": 12, "cache_read": 4, "cache_write": 2})

    def test_antigravity_cumulative_result_across_polls(self):
        def agy_result(usage):
            return {"event": "result", "result": {"conversation_id": "c1", "usage": usage}}

        job = self.make_job(runtime="antigravity", model="gemini-4-neon-high", events=[
            {"event": "init", "init": {"model": "gemini-4-neon-high"}},
            agy_result({"input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 0, "cache_write_tokens": 0}),
        ])
        first = live.feed(job, None)
        self.assertEqual(first["cost"]["tokens"],
                         {"input": 100, "output": 10, "cache_read": 0, "cache_write": 0})
        # Agy reports cumulative usage per session; only the delta is new spend.
        self.append(job, [agy_result({"input_tokens": 160, "output_tokens": 25,
                                      "cache_read_tokens": 0, "cache_write_tokens": 0})])
        second = live.feed(job, first["cursor"])
        self.assertEqual(second["cost"]["tokens"],
                         {"input": 160, "output": 25, "cache_read": 0, "cache_write": 0})

    def test_unknown_runtime_cost_is_unchanged(self):
        job = self.make_job(events=filled(5))
        spec_path = jobs.job_dir(job) / "spec.json"
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["runtime"] = "mystery"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        data = live.feed(job, None)
        self.assertEqual(data["cost"], {"usd": None, "kind": "none", "tokens": {
            "input": None, "output": None, "cache_read": None, "cache_write": None}})


if __name__ == "__main__":
    unittest.main()
