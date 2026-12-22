"""Properties of the message channel between the main session and a worker: an accepted message
reaches the other side exactly once, unchanged and in order, or is reported as unread."""

import json
import unittest

from helpers import TempHome
from prop import prop
from cli_subagents import jobs, messages
from cli_subagents.fsutil import make_private_dir, read_json, write_json

# Line ends to str.splitlines(), but not in a JSONL file.
SEPARATORS = ("\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\r", "\n", "  ", "")


class DeliveryProperties(TempHome):
    """22e12da, c69a025, 071d3c2 (CORE-6), 7ebfabf (CORE-20, CORE-21), c34d414."""

    def new_job(self):
        job = jobs.new_job_id()
        make_private_dir(jobs.job_dir(job))
        return job

    def message(self, g):
        return g.text() + g.choice(SEPARATORS) + "x" + g.text()

    @prop(cases=80)
    def test_a_follow_up_is_read_once_or_reported_never_lost_or_changed(self, g):
        job = self.new_job()
        accepted, taken = [], []
        for _ in range(g.integer(1, 14)):
            step = g.choice(("send", "send", "send", "take", "hook", "undo", "turn", "close"))
            if step == "send":
                text = self.message(g)
                if record := messages.queue_for_worker(job, text):
                    accepted.append((record["id"], text))
            elif step == "take":
                taken += messages.take_for_worker(job)
            elif step == "hook":
                messages.take_for_hook(job)  # only a hint to the model: never counts as read
            elif step == "undo" and taken:
                # The follow-up turn never started, so its messages go back to unread.
                back = {record["id"] for record in taken[g.integer(0, len(taken) - 1):]}
                messages.unmark_read_for_worker(job, back)
                taken = [record for record in taken if record["id"] not in back]
            elif step in ("turn", "close"):
                taken += messages.close_or_continue(job, "s1", "a1", can_continue=step == "turn")
        messages.close_or_continue(job, "s1", "a1")
        self.assertIsNone(messages.queue_for_worker(job, "too late"))
        read = {record["id"] for record in taken}
        left = [(record["id"], record["text"]) for record in messages.undelivered(job)]
        self.assertEqual(left, [item for item in accepted if item[0] not in read])
        self.assertCountEqual([(record["id"], record["text"]) for record in taken] + left, accepted)

    @prop(cases=80)
    def test_a_broken_line_never_hides_or_blocks_the_messages_around_it(self, g):
        job = self.new_job()
        to_worker = g.boolean()
        path = messages.channel_dir(job) / ("inbox.jsonl" if to_worker else "outbox.jsonl")
        make_private_dir(path.parent)
        whole = json.dumps({"id": "abcd1234", "kind": "follow_up", "text": "cut short"})
        sent = []
        for _ in range(g.integer(1, 6)):
            if g.boolean():
                junk = g.choice((whole[:g.integer(1, len(whole) - 1)], "\0" * g.integer(1, 40), "[]", "7", "null", "{}",
                                 '{"text": "no id"}', '{"id": ["x"]}'))
                with path.open("a", encoding="utf-8", newline="") as stream:
                    stream.write(junk + g.choice(("", "\n")))  # a full disk leaves a line without its end
            # JSON can cut an emoji in half; UTF-8 can't store the half, so it arrives as "?".
            half = json.loads('"' + g.choice(("", "\\ud83d")) + '"')
            text = self.message(g) + half
            sent.append(text.replace("\ud83d", "?"))
            send = g.choice((messages.queue_for_worker, messages.post_to_worker)) if to_worker else messages.post_from_worker
            send(job, text)
        take = messages.take_for_worker if to_worker else messages.take_for_host
        self.assertEqual([record["text"] for record in take(job)], sent)
        self.assertEqual(take(job), [])
        messages.open_questions(job)

    @prop(cases=30)
    def test_only_job_records_replace_half_an_emoji(self, g):
        # Anywhere else (config, sandbox policy, sync manifest) the write fails and the old file stays.
        path = self.root / "settings.json"
        write_json(path, {"folder": "old"})
        value = g.word() + "\ud83d" + g.word()
        with self.assertRaises(UnicodeEncodeError):
            write_json(path, {"folder": value})
        self.assertEqual(read_json(path), {"folder": "old"})
        write_json(path, {"folder": value}, errors="replace")
        self.assertEqual(read_json(path), {"folder": value.replace("\ud83d", "?")})


if __name__ == "__main__":
    unittest.main()
