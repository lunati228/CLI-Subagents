# Session feed reads: before/after measurement

Date: 2026-12-12. Machine: this PC, Windows. Baseline commit: `a28b6e0`
(the clean checkout at `C:/GitHub/Personal/.worktrees/CLI-Subagents-pane-session-reads`,
read-only). After: this worktree with the session index change. The real
session id is written `<session>`; it owns 2,364 jobs (2364 rows in both
runs, identical byte length, so the feed output is unchanged apart from
`generated_at`).

Input descriptor, computed at amend time (2026-12-12): 5,002 job folders
under `~/.cli-subagents/jobs`; sha256
`e03d943e169bd81c9530a624861e01620181eeb5b33907f50b2d02cef14f66ae` over the
sorted folder names joined with `"\n"` plus a trailing `"\n"`, UTF-8. The
folder set drifts as jobs are created and cleaned up, so the count and hash
move over time; both runs below saw 5,002 folders.

## Harness (exact, runnable against either checkout via PYTHONPATH)

Save as `measure.py` in any empty folder and run it from there:

```python
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path


def find_session():
    home = Path.home() / ".cli-subagents"
    counts = Counter()
    for spec_path in (home / "jobs").glob("*/spec.json"):
        try:
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        sid = spec.get("host_session_id") if isinstance(spec, dict) else None
        if isinstance(sid, str) and sid:
            counts[sid] += 1
    print(counts.most_common(1)[0][0] if counts else "")


def cli_runs(src, sid):
    import os
    env = dict(os.environ, PYTHONPATH=src)
    env.pop("CLI_SUBAGENTS_HOME", None)
    for run in range(1, 4):
        start = time.perf_counter()
        done = subprocess.run(
            [sys.executable, "-m", "cli_subagents", "jobs", "--json", "--all", "--session", sid],
            capture_output=True, text=True, env=env, cwd=tempfile.gettempdir())
        elapsed = time.perf_counter() - start
        rows = len(json.loads(done.stdout)["jobs"]) if done.returncode == 0 else -1
        print(f"run {run}: {elapsed:.3f} s, exit={done.returncode}, rows={rows}, bytes={len(done.stdout)}")
        if done.returncode != 0:
            print(done.stderr[-500:])


def inprocess_runs(sid):
    from cli_subagents import peek
    from cli_subagents.config import jobs_dir
    root = jobs_dir()
    folders = sorted((p for p in root.iterdir() if p.is_dir()), reverse=True)
    for run in range(1, 4):
        start = time.perf_counter()
        selected, own = peek._session_jobs(folders, sid)
        elapsed = time.perf_counter() - start
        print(f"run {run}: {elapsed:.3f} s, folders={len(folders)}, selected={len(selected)}, own={len(own)}")


mode = sys.argv[1]
if mode == "find":
    find_session()
elif mode == "cli":
    cli_runs(sys.argv[2], sys.argv[3])
elif mode == "inprocess":
    inprocess_runs(sys.argv[2])
```

Commands (the session id is picked by the harness and held in `$SESSION`, so
it never appears in this note):

```text
SESSION=$(python measure.py find)
python measure.py cli <src> "$SESSION"
PYTHONPATH=<src> python measure.py inprocess "$SESSION"
```

`<src>` is `C:/GitHub/Personal/.worktrees/CLI-Subagents-pane-session-reads/src`
for before and this worktree's `src` for after.

## Before (a28b6e0)

Before CLI run 1 was a cold first touch of the ~5,000 folders after an idle
gap (74.092 s); runs 2-3 are the warm steady state.

```text
run 1: 74.092 s, exit=0, rows=2364, bytes=2269613
run 2: 2.472 s, exit=0, rows=2364, bytes=2269613
run 3: 2.421 s, exit=0, rows=2364, bytes=2269613
run 1: 1.066 s, folders=5002, selected=2364, own=2364
run 2: 1.049 s, folders=5002, selected=2364, own=2364
run 3: 1.104 s, folders=5002, selected=2364, own=2364
```

## After (session index)

After CLI run 1 includes an index rebuild (seven folders had been created
since the index was last built); runs 2-3 are the indexed steady state. The
in-process runs came after that rebuild, so all three are indexed.

```text
run 1: 2.832 s, exit=0, rows=2364, bytes=2269613
run 2: 1.770 s, exit=0, rows=2364, bytes=2269613
run 3: 1.735 s, exit=0, rows=2364, bytes=2269613
run 1: 0.475 s, folders=5002, selected=2364, own=2364
run 2: 0.473 s, folders=5002, selected=2364, own=2364
run 3: 0.477 s, folders=5002, selected=2364, own=2364
```

In-process `_session_jobs`: ~1.07 s before, ~0.48 s after. This session owns
about half the folders, so its own spec+status reads dominate what is left;
a session with few jobs skips the other folders' reads entirely (covered by
`tests/test_session_index.py`, which counts the reads). The CLI time also
includes building every row (event-log streaming for cost), which this
change does not touch.

## Follow-up: the index write moved out of the admission lock

CI on 0.2.83 (`70d6eda`) failed one job, Windows / Python 3.11, in
`test_admission_queue.test_caps_exact_under_concurrency`: five starts timed out
on `admission.lock`. That test runs fsutil's clock 40x fast, so a holder that
sits still for 0.75 s real time counts as stuck. 0.2.83 had added the index
write (lock, read, rewrite of the whole index) inside the admission lock, so
every start held it longer, and the index grows with every job. It was the only
failure of this test in the last 40 failed CI runs. The write now happens right
after the lock is released; a session read in between sees a folder the index
lacks and rebuilds it.

Measurement: `admission_hold.py` (in this folder) times how long each start
holds `admission.lock`, with fakes only (temp home, `spawn_detached` patched,
no runner, $0). The index is seeded with 5,000 entries, about the size of the
owner's real job folder. Before = `70d6eda` exported with `git archive`; after =
the fix. Windows 11 (10.0.26300), Python 3.12.10, 2026-12-12, run while the full
test suite was running on the same machine (noisy; three runs each,
interleaved):

```text
python admission_hold.py <before>/src <before>/tests 100 5000
python admission_hold.py src tests 100 5000

before starts=100 seed=5000 median_ms=108.19 p90_ms=246.70 max_ms=505.91
after  starts=100 seed=5000 median_ms=67.78 p90_ms=218.36 max_ms=393.16
before starts=100 seed=5000 median_ms=90.88 p90_ms=158.38 max_ms=510.00
after  starts=100 seed=5000 median_ms=41.55 p90_ms=72.40 max_ms=92.89
before starts=100 seed=5000 median_ms=103.80 p90_ms=148.67 max_ms=269.67
after  starts=100 seed=5000 median_ms=52.78 p90_ms=73.72 max_ms=178.01
```

Median hold per start: 91-108 ms before, 42-68 ms after. With an empty index
(200 starts, no seed) the difference was within the noise.
