"""U7: backoff in tools.wait_any / messages.wait_for_reply (1s -> 2s cap, reset on
change, never overshoot the deadline) and per-process caching of runtime
version/auth probes.

Stated bounds (fake clock, no real time passes):
* wait_any / wait_for_reply idle-wakeups: 1.0/s -> 0.5/s steady state; a change
  landing just after a poll is seen within 2.0s (the cap).

Probe caching (counting fake binary, no real claude/codex/agy/opencode binary):
* two version() calls within the TTL spawn the probe once; after TTL expiry
  (fake clock advanced) it spawns again;
* a failed auth probe is not cached: fixing the login is seen on the next call;
* different accounts do not share an auth cache entry.
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cli_subagents import jobs as jobs_module
from cli_subagents import messages as messages_module
from cli_subagents import tools
from cli_subagents.config import Account, RuntimeConfig
from cli_subagents.runtimes import base as base_module
from cli_subagents.runtimes.claude import ClaudeRuntime

CAP = 2.0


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


RUNNING = {"job_id": "job", "state": "running", "updated_at": 0.0}
DONE = {"job_id": "job", "state": "done", "outcome": "success", "updated_at": 0.0}


def wait_any_stub(clock, flip_at, change_at=None):
    def read_status(job_id):
        if clock.t >= flip_at:
            return dict(DONE)
        status = dict(RUNNING)
        if change_at is not None and clock.t >= change_at:
            status["message"] = "step 2"
        return status

    return read_status


def run_wait_any(clock, read_status, timeout):
    with patch.object(tools.time, "monotonic", clock.monotonic), \
            patch.object(tools.time, "sleep", clock.sleep), \
            patch.object(jobs_module, "read_status", read_status), \
            patch.object(messages_module, "has_new_for_host", lambda job_id: False), \
            patch.object(tools, "_result", lambda job_id, max_chars, helper_root=None, **kw: {"job_id": job_id}):
        return tools.wait_any(["job"], timeout)


class WaitAnyBackoffTests(unittest.TestCase):
    def test_sleeps_grow_to_cap_and_stop_at_the_deadline(self):
        clock = FakeClock()
        report = run_wait_any(clock, wait_any_stub(clock, float("inf")), 7.0)
        self.assertEqual(report["still_running"], ["job"])
        self.assertEqual(clock.sleeps, [1.0, 2.0, 2.0, 2.0])
        self.assertEqual(sum(clock.sleeps), 7.0)
        self.assertLessEqual(max(clock.sleeps), CAP)

    def test_last_sleep_is_trimmed_to_the_deadline(self):
        clock = FakeClock()
        run_wait_any(clock, wait_any_stub(clock, float("inf")), 2.5)
        self.assertEqual(clock.sleeps, [1.0, 1.5])
        self.assertEqual(clock.t, 2.5)

    def test_resets_after_a_status_change(self):
        clock = FakeClock()
        run_wait_any(clock, wait_any_stub(clock, 30.0, change_at=3.0), 8.0)
        # Ramp 1, 2 (t=3 sees the change) -> next sleep back to 1.
        self.assertEqual(clock.sleeps, [1.0, 2.0, 1.0, 2.0, 2.0])

    def test_a_flip_mid_backoff_is_seen_within_the_cap(self):
        clock = FakeClock()
        report = run_wait_any(clock, wait_any_stub(clock, 4.2), 30.0)
        self.assertEqual([item["job_id"] for item in report["finished"]], ["job"])
        self.assertGreaterEqual(clock.t, 4.2)
        self.assertLessEqual(clock.t, 4.2 + CAP)


REPLY = {"id": "r1", "reply_to": "q1", "text": "Spaces."}
OTHER = {"id": "o1", "reply_to": "other", "text": "unrelated"}


def run_wait_for_reply(clock, records_at, timeout, seen):
    def read(path):
        return [dict(record) for record in records_at(clock.t)]

    with patch.object(messages_module.time, "monotonic", clock.monotonic), \
            patch.object(messages_module.time, "sleep", clock.sleep), \
            patch.object(messages_module, "channel_dir", lambda job_id: Path("unused-channel")), \
            patch.object(messages_module, "_read", read), \
            patch.object(messages_module, "_mark_seen", lambda job_id, name, ids: seen.append(set(ids))):
        return messages_module.wait_for_reply("job", "q1", timeout)


class WaitForReplyBackoffTests(unittest.TestCase):
    def test_sleeps_grow_to_cap_and_stop_at_the_deadline(self):
        clock = FakeClock()
        seen = []
        result = run_wait_for_reply(clock, lambda t: [], 7.0, seen)
        self.assertIsNone(result)
        self.assertEqual(clock.sleeps, [1.0, 2.0, 2.0, 2.0])
        self.assertEqual(sum(clock.sleeps), 7.0)
        self.assertLessEqual(max(clock.sleeps), CAP)
        self.assertEqual(seen, [])

    def test_last_sleep_is_trimmed_to_the_deadline(self):
        clock = FakeClock()
        self.assertIsNone(run_wait_for_reply(clock, lambda t: [], 2.5, []))
        self.assertEqual(clock.sleeps, [1.0, 1.5])
        self.assertEqual(clock.t, 2.5)

    def test_resets_after_the_inbox_changes(self):
        clock = FakeClock()
        result = run_wait_for_reply(clock, lambda t: [OTHER] if t >= 3.0 else [], 8.0, [])
        self.assertIsNone(result)
        # Ramp 1, 2 (t=3 sees a new inbox entry) -> next sleep back to 1.
        self.assertEqual(clock.sleeps, [1.0, 2.0, 1.0, 2.0, 2.0])

    def test_an_answer_mid_backoff_is_seen_within_the_cap(self):
        clock = FakeClock()
        seen = []
        result = run_wait_for_reply(clock, lambda t: [REPLY] if t >= 4.2 else [], 30.0, seen)
        self.assertEqual(result["text"], "Spaces.")
        self.assertEqual(seen, [{"r1"}])
        self.assertGreaterEqual(clock.t, 4.2)
        self.assertLessEqual(clock.t, 4.2 + CAP)

    def test_an_answer_landing_inside_the_final_sleep_is_seen(self):
        # The poll after the deadline-trimmed sleep must still happen: the old
        # fixed-1s code saw a 5.5s answer (at its 6.0s poll) under a 7.0s timeout.
        clock = FakeClock()
        result = run_wait_for_reply(clock, lambda t: [REPLY] if t >= 5.5 else [], 7.0, [])
        self.assertEqual(result["text"], "Spaces.")
        self.assertEqual(clock.sleeps, [1.0, 2.0, 2.0, 2.0])
        self.assertEqual(clock.t, 7.0)

    def test_an_answer_landing_inside_the_only_sleep_is_seen(self):
        clock = FakeClock()
        result = run_wait_for_reply(clock, lambda t: [REPLY] if t >= 0.4 else [], 1.0, [])
        self.assertEqual(result["text"], "Spaces.")
        self.assertEqual(clock.sleeps, [1.0])


FAKE_PROBE = '''\
import json
import os
import sys
from pathlib import Path

folder = Path(os.environ["FAKE_PROBE_DIR"])
with open(folder / "count.log", "a", encoding="utf-8") as handle:
    handle.write(" ".join(sys.argv[1:]) + "\\n")
if "--version" in sys.argv:
    print("9.9.9 (fake)")
elif "auth" in sys.argv:
    if (folder / "fail").exists():
        print(json.dumps({"loggedIn": False}))
        sys.exit(1)
    print(json.dumps({"loggedIn": True, "authMethod": "oauth",
                      "subscriptionType": "pro", "configDirectory": "x"}))
else:
    sys.exit(3)
'''


class ProbeCacheTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name)
        script = self.folder / "fake_probe.py"
        script.write_text(FAKE_PROBE, encoding="utf-8")
        self._env = patch.dict(os.environ, {
            "FAKE_PROBE_DIR": str(self.folder),
            "CLI_SUBAGENTS_CLAUDE_COMMAND": json.dumps([sys.executable, str(script)]),
        })
        self._env.start()
        self.addCleanup(self._env.stop)
        self.clear_cache()
        self.addCleanup(self.clear_cache)
        self.clock = FakeClock()
        self.config = RuntimeConfig(runtime="claude", primary=self.folder / "primary")
        self.account = Account("a1", self.folder / "a1", is_primary=False)
        self.runtime = ClaudeRuntime()

    @staticmethod
    def clear_cache():
        clear = getattr(base_module, "clear_probe_cache", None)
        if clear is not None:
            clear()

    def count(self, needle):
        log = self.folder / "count.log"
        if not log.exists():
            return 0
        return sum(1 for line in log.read_text(encoding="utf-8").splitlines() if needle in line)

    def test_version_probe_runs_once_within_the_ttl_and_again_after_it(self):
        with patch.object(time, "monotonic", self.clock.monotonic):
            self.assertEqual(self.runtime.version(self.config), "9.9.9 (fake)")
            self.assertEqual(self.runtime.version(self.config), "9.9.9 (fake)")
            self.assertEqual(self.count("--version"), 1)
            self.clock.t += base_module.PROBE_TTL_SECONDS + 1.0
            self.assertEqual(self.runtime.version(self.config), "9.9.9 (fake)")
            self.assertEqual(self.count("--version"), 2)

    def test_auth_probe_runs_once_within_the_ttl_per_account(self):
        other = Account("a2", self.folder / "a2", is_primary=False)
        with patch.object(time, "monotonic", self.clock.monotonic):
            first = self.runtime.auth_status(self.config, self.account)
            self.assertTrue(first["loggedIn"])
            first["loggedIn"] = "tampered"  # callers must not poison the cache
            again = self.runtime.auth_status(self.config, self.account)
            self.assertTrue(again["loggedIn"])
            self.assertEqual(self.count("auth"), 1)
            self.assertTrue(self.runtime.auth_status(self.config, other)["loggedIn"])
            self.assertEqual(self.count("auth"), 2)  # a different account probes separately

    def test_failed_auth_probe_is_not_cached(self):
        (self.folder / "fail").write_text("", encoding="utf-8")
        with patch.object(time, "monotonic", self.clock.monotonic):
            self.assertFalse(self.runtime.auth_status(self.config, self.account)["loggedIn"])
            (self.folder / "fail").unlink()
            # The login fixed mid-process is seen at once, not after the TTL.
            self.assertTrue(self.runtime.auth_status(self.config, self.account)["loggedIn"])
            self.assertEqual(self.count("auth"), 2)


class ProbeFlightTests(unittest.TestCase):
    """Per-key single-flight: same key shares one probe, other keys never block."""

    def setUp(self):
        base_module.clear_probe_cache()
        self.addCleanup(base_module.clear_probe_cache)

    def test_unrelated_key_probes_while_another_key_is_blocked(self):
        release = threading.Event()
        started = threading.Event()
        results = {}

        def slow_probe():
            started.set()
            release.wait(timeout=10)
            return "slow"

        def call(name, key, probe):
            results[name] = base_module.cached_probe(key, probe)

        slow = threading.Thread(target=call, args=("slow", ("key-a",), slow_probe), daemon=True)
        slow.start()
        self.assertTrue(started.wait(timeout=5))
        try:
            fast = threading.Thread(target=call, args=("fast", ("key-b",), lambda: "fast"), daemon=True)
            fast.start()
            fast.join(timeout=2.0)
            self.assertFalse(fast.is_alive(), "unrelated-key probe blocked behind key-a's probe")
            self.assertEqual(results.get("fast"), "fast")
        finally:
            release.set()
            slow.join(timeout=5)
        self.assertEqual(results.get("slow"), "slow")

    def test_concurrent_same_key_calls_probe_once(self):
        release = threading.Event()
        started = threading.Event()
        calls = []
        results = []

        def probe():
            calls.append(1)
            started.set()
            release.wait(timeout=10)
            return "value"

        def call():
            results.append(base_module.cached_probe(("key-c",), probe))

        threads = [threading.Thread(target=call, daemon=True) for _ in range(2)]
        for thread in threads:
            thread.start()
        self.assertTrue(started.wait(timeout=5))
        time.sleep(0.2)  # let the second caller reach the key lock
        release.set()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(results), ["value", "value"])


HANGING_AGY = '''\
import sys
import time

time.sleep(30)
'''


class AgyUsageTimeoutTests(unittest.TestCase):
    def test_a_hanging_usage_command_probe_is_cut_off(self):
        from cli_subagents.runtimes import antigravity

        base_module.clear_probe_cache()
        self.addCleanup(base_module.clear_probe_cache)
        with patch.object(antigravity, "USAGE_VERSION_TIMEOUT_SECONDS", 2), tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "hanging_agy.py"
            script.write_text(HANGING_AGY, encoding="utf-8")
            config = RuntimeConfig(runtime="antigravity", primary=Path(folder) / "primary")
            with patch.dict(os.environ, {"CLI_SUBAGENTS_AGY_COMMAND": json.dumps([sys.executable, str(script)])}):
                start = time.monotonic()
                with self.assertRaisesRegex(antigravity.UsageUnavailable, "did not answer"):
                    antigravity.AntigravityRuntime().usage_command(config)
                elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 1.5)
        self.assertLess(elapsed, 10.0)


if __name__ == "__main__":
    unittest.main()
