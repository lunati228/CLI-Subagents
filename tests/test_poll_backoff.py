"""Adaptive backoff in the follow/watch/wait_for poll loops.

Stated bounds (fake clock, no real time passes):
* follow: sleep grows 0.5s -> 1s -> 2s (cap) while nothing changes; any change
  (new events, news, or a status field) resets it to 0.5s. A change landing just
  after a poll is seen within 2.0s (the cap).
* watch: 2s -> 4s -> 5s (cap); same reset rule; a change is seen within 5.0s.
* jobs.wait_for: 1s -> 2s (cap); same reset rule; a flip is seen within 2.0s.
* No sleep ever overshoots its deadline (max_wait / wait window).
"""

import unittest
from unittest.mock import patch

from cli_subagents import jobs, watch as watch_module, follow as follow_module

RUNNING = {"state": "running", "updated_at": 0.0}
DONE = {"state": "done", "outcome": "success", "updated_at": 0.0}

FOLLOW_CAP = 2.0
WATCH_CAP = 5.0
WAIT_CAP = 2.0


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        assert seconds >= 0, seconds
        self.sleeps.append(float(seconds))
        self.t += float(seconds)
        if self.t > 10_000:
            raise AssertionError("runaway poll loop")


def flipping_status(clock, flip_at, after_field_at=None, after_field=None):
    """read_status stub: RUNNING until flip_at, then DONE; optionally a field change earlier."""
    reads = {"n": 0}

    def read_status(job_id):
        reads["n"] += 1
        if clock.t >= flip_at:
            return dict(DONE)
        status = dict(RUNNING)
        if after_field_at is not None and clock.t >= after_field_at:
            status.update(after_field or {})
        return status

    return read_status, reads


def run_watch(clock, read_status, *, every=0.0, max_wait=None):
    watcher = watch_module.Watcher.__new__(watch_module.Watcher)
    watcher.job_id = "job"
    watcher.every = every
    watcher.max_wait = max_wait
    watcher.position = 0
    watcher.status = {}
    beats = {"n": 0}
    watcher.start_line = lambda: None
    watcher.read_events = lambda final=False: None
    watcher.new_questions = lambda: []
    watcher.heartbeat = lambda: beats.__setitem__("n", beats["n"] + 1)
    watcher.finished = lambda: 0
    watcher.still_running = lambda: 3
    with patch.object(watch_module.time, "monotonic", clock.monotonic), \
         patch.object(watch_module.time, "sleep", clock.sleep), \
         patch.object(jobs, "read_status", read_status):
        code = watcher.run()
    return code, beats["n"]


def run_follow(clock, read_status, *, max_wait=60.0, on_read_events=None):
    follower = follow_module.Follower.__new__(follow_module.Follower)
    follower.job_id = "job"
    follower.max_wait = max_wait
    follower.relay = False
    follower.position = 0
    follower.status = {}
    follower.news_at = 0.0
    follower.queued_shown = False
    follower.header = lambda: None
    follower.catch_up = lambda: None

    def read_events(final=False):
        if on_read_events is not None:
            on_read_events(follower, clock)

    follower.read_events = read_events
    follower.review_lines = lambda: None
    follower.worker_messages = lambda done=False: None
    follower.finish = lambda: 0
    follower.still_running = lambda: 3
    with patch.object(follow_module.time, "monotonic", clock.monotonic), \
         patch.object(follow_module.time, "sleep", clock.sleep), \
         patch.object(jobs, "read_status", read_status):
        code = follower.run()
    return code


def run_wait_for(clock, read_status, seconds):
    with patch.object(jobs.time, "monotonic", clock.monotonic), \
         patch.object(jobs.time, "sleep", clock.sleep), \
         patch.object(jobs, "read_status", read_status):
        return jobs.wait_for("job", seconds)


class BackoffGrowthTests(unittest.TestCase):
    def test_follow_sleeps_grow_to_cap_and_stop_at_the_deadline(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=float("inf"))
        code = run_follow(clock, read_status, max_wait=5.0)
        self.assertEqual(code, 3)  # still_running at the deadline
        self.assertEqual(clock.sleeps, [0.5, 1.0, 2.0, 1.5])  # last trimmed to the deadline
        self.assertEqual(sum(clock.sleeps), 5.0)
        self.assertLessEqual(max(clock.sleeps), FOLLOW_CAP)

    def test_watch_sleeps_grow_to_cap_and_stop_at_max_wait(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=float("inf"))
        code, _ = run_watch(clock, read_status, max_wait=15.0)
        self.assertEqual(code, 3)
        self.assertEqual(clock.sleeps, [2.0, 4.0, 5.0, 4.0])
        self.assertEqual(sum(clock.sleeps), 15.0)
        self.assertLessEqual(max(clock.sleeps), WATCH_CAP)

    def test_wait_for_sleeps_grow_to_cap_and_stop_at_the_deadline(self):
        clock = FakeClock()
        read_status, reads = flipping_status(clock, flip_at=float("inf"))
        status = run_wait_for(clock, read_status, 7.0)
        self.assertEqual(status["state"], "running")
        self.assertEqual(clock.sleeps, [1.0, 2.0, 2.0, 2.0])
        self.assertEqual(sum(clock.sleeps), 7.0)
        self.assertLess(reads["n"], 7)  # far fewer than one read per second

    def test_wait_for_short_deadline_is_not_overshot(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=float("inf"))
        status = run_wait_for(clock, read_status, 0.5)
        self.assertEqual(status["state"], "running")
        self.assertEqual(clock.sleeps, [0.5])
        self.assertEqual(clock.t, 0.5)

    def test_watch_heartbeat_still_fires_when_due(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=float("inf"))
        _, beats = run_watch(clock, read_status, every=3.0, max_wait=10.0)
        self.assertGreaterEqual(beats, 1)


class PromptnessTests(unittest.TestCase):
    """A change just after a poll is still seen within the stated cap."""

    def test_follow_sees_the_flip_within_its_cap(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=20.3)
        self.assertEqual(run_follow(clock, read_status), 0)
        self.assertGreaterEqual(clock.t, 20.3)
        self.assertLessEqual(clock.t, 20.3 + FOLLOW_CAP)

    def test_watch_sees_the_flip_within_its_cap(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=20.3)
        code, _ = run_watch(clock, read_status)
        self.assertEqual(code, 0)
        self.assertGreaterEqual(clock.t, 20.3)
        self.assertLessEqual(clock.t, 20.3 + WATCH_CAP)

    def test_wait_for_returns_within_its_cap_mid_backoff(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=4.2)  # inside the 3s->5s sleep
        status = run_wait_for(clock, read_status, 30.0)
        self.assertEqual(status["state"], "done")
        self.assertGreaterEqual(clock.t, 4.2)
        self.assertLessEqual(clock.t, 4.2 + WAIT_CAP)


class ResetTests(unittest.TestCase):
    """Any change drops the next sleep back to the base interval."""

    def test_follow_resets_after_new_events(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=6.0)

        grown = {"done": False}

        def grow(follower, clk):
            if clk.t >= 3.0 and not grown["done"]:
                grown["done"] = True
                follower.position += 1  # a new event arrived

        run_follow(clock, read_status, on_read_events=grow)
        # Ramp 0.5, 1, 2 (t=3.5), event seen -> back to 0.5.
        self.assertEqual(clock.sleeps[:5], [0.5, 1.0, 2.0, 0.5, 1.0])

    def test_watch_resets_after_a_status_change(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=30.0, after_field_at=6.0,
                                         after_field={"message": "step 2"})
        run_watch(clock, read_status)
        # Ramp 2, 4 (t=6 sees the change) -> next sleep back to 2.
        self.assertEqual(clock.sleeps[:4], [2.0, 4.0, 2.0, 4.0])

    def test_wait_for_resets_after_a_status_change(self):
        clock = FakeClock()
        read_status, _ = flipping_status(clock, flip_at=30.0, after_field_at=3.0,
                                         after_field={"message": "step 2"})
        run_wait_for(clock, read_status, 30.0)
        # Ramp 1, 2 (t=3 sees the change) -> next sleep back to 1.
        self.assertEqual(clock.sleeps[:4], [1.0, 2.0, 1.0, 2.0])


if __name__ == "__main__":
    unittest.main()
