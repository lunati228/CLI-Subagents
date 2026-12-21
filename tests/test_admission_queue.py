"""Admission lock queueing: many concurrent starts wait instead of timing out.

A scaled fake clock (time.monotonic only; sleep stays real) makes each
admission's real 0.5s hold count as 6s, so a queue of 8 spans more than the
30s stall timeout, while one hold may still take 2.5s real on a slow machine. With the old fixed deadline the tail of the
queue raised TimeoutError; queued starts must instead wait for the holder
to change, while one stuck holder still raises it naming the holder's pid.
"""

import contextlib
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, fsutil, jobs, limits
from cli_subagents.config import Account, QuotaPool, load_config, save_config

REAL_MONOTONIC = time.monotonic
HOLD_SECONDS = 0.5
CLOCK_FACTOR = 12


@contextlib.contextmanager
def scaled_clock(factor=CLOCK_FACTOR):
    """fsutil's clock runs `factor`x real time; time.sleep is untouched."""

    anchor = REAL_MONOTONIC()

    def fake_monotonic():
        return anchor + (REAL_MONOTONIC() - anchor) * factor

    with patch.object(fsutil.time, "monotonic", fake_monotonic):
        yield


def wait_until(predicate, timeout=10.0):
    deadline = REAL_MONOTONIC() + timeout
    while REAL_MONOTONIC() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class AdmissionQueueTests(TempHome):
    def setUp(self):
        super().setUp()
        (self.root / "codex").mkdir(exist_ok=True)

    def codex_config(self, codex_extra=""):
        (self.home / "config.toml").write_text(
            f'[codex]\nprimary = {json.dumps(str(self.root / "codex"))}\n{codex_extra}\n'
            f'[claude]\nprimary = {json.dumps(str(self.primary))}\n',
            encoding="utf-8",
        )

    def run_concurrent_starts(self, count):
        results = []
        lock = threading.Lock()

        def start():
            try:
                outcome = ("ok", jobs.create_job(runtime="codex", prompt="x", cwd=str(self.project)))
            except Exception as exc:  # recorded, then classified by the assertions
                outcome = (type(exc).__name__, str(exc))
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=start) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # The fake runner pid is this process, so teardown would wait on
        # these queued records; they proved their point, mark them done.
        for kind, value in results:
            if kind == "ok":
                jobs.update_status(value["job_id"], state="done", outcome="success", finished_at=time.time())
        return results

    def slow_admit(self, seconds=HOLD_SECONDS):
        original = limits.admit

        def delayed(*args, **kwargs):
            time.sleep(seconds)  # real sleep: this module's time is not patched
            return original(*args, **kwargs)

        return delayed

    def test_many_concurrent_starts_queue_without_timeout(self):
        self.codex_config()
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()), \
                patch.object(limits, "admit", self.slow_admit()), \
                scaled_clock():
            results = self.run_concurrent_starts(8)
        kinds = [kind for kind, _value in results]
        self.assertEqual(kinds.count("TimeoutError"), 0, results)
        self.assertEqual(kinds.count("ok"), 8, results)
        self.assertEqual(len({value["job_id"] for kind, value in results if kind == "ok"}), 8)

    def test_caps_exact_under_concurrency(self):
        self.codex_config(codex_extra="max_jobs = 3")
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()), \
                patch.object(limits, "admit", self.slow_admit()), \
                scaled_clock():
            results = self.run_concurrent_starts(8)
        kinds = [kind for kind, _value in results]
        self.assertEqual(kinds.count("TimeoutError"), 0, results)
        self.assertEqual(kinds.count("ok"), 3, results)
        self.assertEqual(kinds.count("LimitError"), 5, results)

    def test_stuck_holder_times_out_naming_pid(self):
        self.codex_config()
        entered = threading.Event()
        release = threading.Event()
        holder_done = threading.Event()
        original = limits.admit

        def blocking_admit(*args, **kwargs):
            entered.set()
            release.wait()  # no timeout: the scaled clock must not shorten it
            return original(*args, **kwargs)

        def run(outcome, done=None):
            try:
                outcome.append(("ok", jobs.create_job(runtime="codex", prompt="x", cwd=str(self.project))))
            except Exception as exc:  # recorded, then classified by the assertions
                outcome.append((type(exc).__name__, str(exc)))
            if done is not None:
                done.set()

        holder, waiter = [], []
        with patch.object(jobs, "spawn_detached", return_value=os.getpid()), \
                patch.object(limits, "admit", blocking_admit), \
                scaled_clock():
            holder_thread = threading.Thread(target=run, args=(holder, holder_done))
            holder_thread.start()
            try:
                self.assertTrue(wait_until(entered.is_set), "holder never entered admission")
                waiter_thread = threading.Thread(target=run, args=(waiter,))
                waiter_thread.start()
                # 3s real is 36s on the scaled clock: past one holder's stall budget.
                time.sleep(3)
                self.assertTrue(wait_until(lambda: bool(waiter), timeout=10),
                                f"waiter never timed out: {waiter}")
                waiter_thread.join()
            finally:
                release.set()
            holder_thread.join()
            if holder and holder[0][0] == "ok":
                jobs.update_status(holder[0][1]["job_id"], state="done", outcome="success",
                                   finished_at=time.time())
        self.assertEqual(holder[0][0], "ok", holder)
        self.assertEqual(waiter[0][0], "TimeoutError", waiter)
        self.assertIn(str(os.getpid()), waiter[0][1])

    def test_pooled_acquire_queues_without_timeout(self):
        config = load_config()
        item = config.runtime("antigravity")
        item.primary = self.root / "antigravity"
        item.failover = "on-limit"
        item.max_jobs_per_account = 10
        item.include_primary = False
        item.accounts = [Account(name, self.root / "homes" / name) for name in ("a1", "a2")]
        item.pools = [QuotaPool("argon", ["gemini-4-argon-*"], per_account=1, total=2)]
        save_config(config)
        runtime = load_config().runtime("antigravity")

        original_acquire = accounts._acquire

        def slow_acquire(*args, **kwargs):
            time.sleep(HOLD_SECONDS)  # 6 holders span 36s on the scaled clock
            return original_acquire(*args, **kwargs)

        results = []
        lock = threading.Lock()

        def acquire():
            try:
                lease, _earliest, busy = accounts.acquire(runtime, model="gemini-4-argon-high")
                outcome = ("lease" if lease is not None else "busy", lease)
                if not busy and lease is None:
                    outcome = ("neither", None)
            except Exception as exc:  # recorded, then classified by the assertions
                outcome = (type(exc).__name__, str(exc))
            with lock:
                results.append(outcome)

        with patch.object(accounts, "_acquire", slow_acquire), scaled_clock():
            threads = [threading.Thread(target=acquire) for _ in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        try:
            kinds = [kind for kind, _value in results]
            self.assertEqual(kinds.count("TimeoutError"), 0, results)
            self.assertEqual(kinds.count("lease"), 2, results)  # pool total cap
            self.assertEqual(kinds.count("busy"), 4, results)
        finally:
            for kind, lease in results:
                if kind == "lease":
                    lease.release()


if __name__ == "__main__":
    unittest.main()
