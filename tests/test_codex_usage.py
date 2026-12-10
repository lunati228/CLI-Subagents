import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts
from cli_subagents.runtimes.codex import CodexParser, find_rollout, last_rate_limits, usage_windows
from cli_subagents.usage_view import newest_rollouts

THREAD = "01a141dd-7dbd-73d2-bc93-bd302ca72586"


def limits(used5, used7, reset5=1792106822):
    return {
        "limit_id": "codex",
        "primary": {"used_percent": used5, "window_minutes": 300, "resets_at": reset5},
        "secondary": {"used_percent": used7, "window_minutes": 10080, "resets_at": 1792675611},
    }


class RolloutTests(TempHome):
    def rollout(self, *snapshots, thread=THREAD):
        folder = self.primary / "sessions" / "2026" / "10" / "16"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"rollout-2026-10-16T01-19-57-{thread}.jsonl"
        lines = [json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "private text"}})]
        for snapshot in snapshots:
            lines.append(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {}, "rate_limits": snapshot}}))
        lines.append(json.dumps({"type": "event_msg", "payload": {"type": "agent_message", "message": "x"}}))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_last_snapshot_and_windows(self):
        path = self.rollout(limits(10.0, 5.0), limits(92.0, 27.0))
        self.assertEqual(find_rollout(self.primary, THREAD), path)
        self.assertIsNone(find_rollout(self.primary, "other"))
        found = last_rate_limits(path)
        windows = usage_windows(found)
        self.assertEqual(windows["five_hour"], {"utilization": 0.92, "resets_at": 1792106822.0})
        self.assertAlmostEqual(windows["seven_day"]["utilization"], 0.27)

    def test_newest_rollouts_sort_globally_by_mtime_not_day_folder(self):
        # ACCT-19: a Tuesday-morning file whose mtime is older than a
        # Monday-evening file ranks after it.
        import os

        mon = self.primary / "sessions" / "2026" / "10" / "12" / "rollout-mon.jsonl"
        tue = self.primary / "sessions" / "2026" / "10" / "13" / "rollout-tue.jsonl"
        for path in (mon, tue):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}\n", encoding="utf-8")
        os.utime(mon, (1_700_000_200, 1_700_000_200))
        os.utime(tue, (1_700_000_100, 1_700_000_100))
        self.assertEqual(newest_rollouts(self.primary, limit=2), [mon, tue])

    def test_newest_rollouts_do_not_stat_old_day_folders(self):
        # L6: with the heap full, day folders whose date end (+1d slack) cannot
        # beat the 5th-newest mtime are never statted. Proven by counting
        # os.stat calls (Path.stat goes through it), not by timing.
        from datetime import datetime, timedelta, timezone

        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        files = []
        for index in range(40):
            day = start + timedelta(days=index)
            folder = self.primary / "sessions" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"rollout-{index:02d}.jsonl"
            path.write_text("{}\n", encoding="utf-8")
            noon = (day + timedelta(hours=12)).timestamp()
            os.utime(path, (noon, noon))
            files.append(path)

        real_stat = os.stat
        statted = []

        def counting_stat(path_arg, *args, **kwargs):
            statted.append(str(path_arg))
            return real_stat(path_arg, *args, **kwargs)

        with patch("os.stat", counting_stat):
            result = newest_rollouts(self.primary)
        self.assertEqual(result, list(reversed(files[-5:])))
        rollout_stats = [entry for entry in statted if entry.endswith(".jsonl")]
        self.assertLess(len(rollout_stats), len(files))
        self.assertLessEqual(len(rollout_stats), 8)
        self.assertNotIn(str(files[0]), rollout_stats)
        self.assertNotIn(str(files[20]), rollout_stats)

    def test_newest_rollouts_find_long_lived_session_file_within_seven_folders(self):
        # L6 review: a long-lived session's file sits in the Jan-5 folder but
        # was written Jan 8 (past that folder's date end + slack) and ranks
        # #1 by mtime. The bound must not prune it: it is within the first
        # 7 day folders walked (Jan 11, 10, 9, 8, 7, 6, 5).
        from datetime import datetime, timedelta, timezone

        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        jan8 = datetime(2026, 1, 8, tzinfo=timezone.utc)
        files = []
        for index in range(11):  # Jan 1 .. Jan 11
            day = start + timedelta(days=index)
            folder = self.primary / "sessions" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"rollout-{index:02d}.jsonl"
            path.write_text("{}\n", encoding="utf-8")
            if index == 4:  # Jan-5 folder, written Jan 8 evening: newest overall
                written = (jan8 + timedelta(hours=20)).timestamp()
            elif index >= 5:  # Jan 6..11 folders, all written Jan 8 morning
                written = (jan8 + timedelta(hours=index - 5 + 8)).timestamp()
            else:
                written = (start + timedelta(hours=12)).timestamp()
            os.utime(path, (written, written))
            files.append(path)
        result = newest_rollouts(self.primary)
        self.assertEqual(result[0], files[4])
        self.assertEqual(len(result), 5)
        self.assertNotIn(files[0], result)

    def test_newest_rollouts_sparse_newest_folders_still_pull_older_files(self):
        # L6 review: when the newest day folders hold no rollouts, the walk
        # must keep going (heap not full) and pull older files.
        from datetime import datetime, timedelta, timezone

        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        files = {}
        for index in range(10):  # Jan 1 .. Jan 10
            day = start + timedelta(days=index)
            folder = self.primary / "sessions" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"
            folder.mkdir(parents=True, exist_ok=True)
            if index % 2 == 1:  # only Jan 10, 8, 6, 4, 2 have rollouts
                path = folder / f"rollout-{index:02d}.jsonl"
                path.write_text("{}\n", encoding="utf-8")
                noon = (day + timedelta(hours=12)).timestamp()
                os.utime(path, (noon, noon))
                files[index] = path
        self.assertEqual(
            newest_rollouts(self.primary),
            [files[9], files[7], files[5], files[3], files[1]],
        )

    def test_newest_rollouts_fallback_includes_flat_day_folders(self):
        # L6 review: a mixed tree (flat YYYY-MM-DD folder + a non-date folder
        # forcing the fallback) must still find the flat folder's file.
        flat = self.primary / "sessions" / "2026-01-05" / "rollout-flat.jsonl"
        odd = self.primary / "sessions" / "weird" / "2026" / "10" / "rollout-odd.jsonl"
        for path, written in ((flat, 1_700_000_200), (odd, 1_700_000_100)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}\n", encoding="utf-8")
            os.utime(path, (written, written))
        self.assertEqual(newest_rollouts(self.primary, limit=2), [flat, odd])

    def test_newest_rollouts_fall_back_when_folder_naming_differs(self):
        # L6: a sessions tree that is not YYYY/MM/DD (or YYYY-MM-DD) day
        # folders falls back to the full glob+sort scan.
        odd = self.primary / "sessions" / "weird" / "2026" / "10" / "rollout-odd.jsonl"
        odd.parent.mkdir(parents=True, exist_ok=True)
        odd.write_text("{}\n", encoding="utf-8")
        self.assertEqual(newest_rollouts(self.primary, limit=1), [odd])

    def test_parser_records_usage_for_ranking(self):
        self.rollout(limits(92.0, 27.0))
        parser = CodexParser("c1", self.primary)
        parser.feed({"type": "thread.started", "thread_id": THREAD})
        parser.feed({"type": "turn.completed", "usage": {}})
        self.assertEqual(parser.finish(0, "").outcome, "success")
        record = accounts.load_usage("codex")["c1"]
        self.assertEqual(record["windows"]["five_hour"]["utilization"], 0.92)
        self.assertEqual(accounts.max_utilization(record), 0.92)

    def test_limit_uses_snapshot_reset_time(self):
        reset = time.time() + 3600
        self.rollout(limits(100.0, 40.0, reset5=reset))
        parser = CodexParser("c1", self.primary)
        parser.feed({"type": "thread.started", "thread_id": THREAD})
        parser.feed({"type": "turn.failed", "error": {"message": "You've hit your usage limit."}})
        result = parser.finish(1, "")
        self.assertEqual(result.outcome, "usage_limit")
        self.assertEqual(result.resets_at, reset)

    def test_missing_rollout_is_harmless(self):
        parser = CodexParser("c1", self.primary)
        parser.feed({"type": "thread.started", "thread_id": THREAD})
        parser.feed({"type": "turn.completed", "usage": {}})
        self.assertEqual(parser.finish(0, "").outcome, "success")
        self.assertNotIn("c1", accounts.load_usage("codex"))


if __name__ == "__main__":
    unittest.main()
