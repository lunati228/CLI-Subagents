"""How long one job start holds admission.lock, with fakes only (no runner, no model).

Usage: python admission_hold.py <src dir> <tests dir> [starts] [seed]
Reuses the admission-queue tests' temp home and Codex config; spawn_detached is
patched, so nothing runs. `seed` fake entries are written to the session index
first (the owner's real job folder held ~5,000 jobs on 2026-12-12). Prints the
median, p90 and max lock hold over `starts` starts.
"""

import contextlib
import os
import statistics
import sys
import time
from unittest.mock import patch

src, tests = sys.argv[1], sys.argv[2]
starts = int(sys.argv[3]) if len(sys.argv) > 3 else 200
seed = int(sys.argv[4]) if len(sys.argv) > 4 else 0
sys.path[:0] = [src, tests]

import test_admission_queue  # noqa: E402
from cli_subagents import jobs  # noqa: E402

case = test_admission_queue.AdmissionQueueTests("test_caps_exact_under_concurrency")
case.setUp()
try:
    case.codex_config(codex_extra=f"max_jobs = {starts + 10}")
    if seed:
        jobs._write_session_index({f"20260101-000000-{n:06x}": jobs._session_index_entry("s", None, None)
                                   for n in range(seed)})
    holds = []
    real_lock = jobs.progress_file_lock

    @contextlib.contextmanager
    def timed_lock(*args, **kwargs):
        with real_lock(*args, **kwargs):
            began = time.perf_counter()
            try:
                yield
            finally:
                holds.append(time.perf_counter() - began)

    with patch.object(jobs, "spawn_detached", return_value=os.getpid()), \
            patch.object(jobs, "progress_file_lock", timed_lock):
        for _ in range(starts):
            jobs.create_job(runtime="codex", prompt="x", cwd=str(case.project))
    holds.sort()
    print(f"starts={starts} seed={seed} median_ms={statistics.median(holds) * 1000:.2f} "
          f"p90_ms={holds[int(len(holds) * 0.9)] * 1000:.2f} max_ms={holds[-1] * 1000:.2f}")
finally:
    case.tearDown()
