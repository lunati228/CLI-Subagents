# Admission lock queue: before/after measurement

Date: 2026-12-10
Machine: Windows 11 (development PC)
Before: commit `74a1c4f` (unchanged code)
After: this unit's uncommitted change on top of `74a1c4f` (the manager commits it later)

## What was measured

`measure_admission_queue.py` (stdlib only) launches N separate child
processes that call the real `jobs.create_job` at the same moment (codex
against the fake runtime binary in `tests/fake_codex.py`, runner spawn
patched to a no-op in the child). Each child sleeps D seconds inside the
admission lock by wrapping `limits.admit`. Per case it prints how many
starts succeeded, how many raised `TimeoutError`, other failures, and the
wall time from the shared start signal to the last child exiting. It also
records the median wall time of 7 sequential uncontended `create_job`
calls, which is the single-admission hold time (the lock is held for the
whole call).

Script SHA-256: `7c675de76b6fb8d0942e204119774acf350eb266502571756c3ce33818e32169`

Commands (from the repository root):

```
python docs/research/2026-12-10-admission-lock-queue/measure_admission_queue.py --ns 4 8 12 16 --delays 0 3 --hold-runs 7
```

The BEFORE run used the same script and parameters in a scratch copy of
the checkout with `src/cli_subagents/fsutil.py`, `jobs.py` and
`accounts.py` restored from `74a1c4f`; the copy was deleted after the run.
Raw outputs: `before.txt` and `after.txt` beside this file.

## Results

Single-admission hold time (median of 7 sequential starts): before
0.0310s, after 0.0470s (first after-run included a 0.219s warm-up; see the
raw files for all seven times).

| N | D | Before: ok / timeout / wall | After: ok / timeout / wall |
|---|---|---|---|
| 4 | 0s | 4 / 0 / 0.375s | 4 / 0 / 1.031s |
| 4 | 3s | 4 / 0 / 12.500s | 4 / 0 / 12.969s |
| 8 | 0s | 8 / 0 / 0.719s | 8 / 0 / 1.547s |
| 8 | 3s | 8 / 0 / 24.891s | 8 / 0 / 25.391s |
| 12 | 0s | 12 / 0 / 1.110s | 12 / 0 / 2.016s |
| 12 | 3s | 10 / 2 / 31.015s | 12 / 0 / 37.937s |
| 16 | 0s | 16 / 0 / 1.454s | 16 / 0 / 1.672s |
| 16 | 3s | 10 / 6 / 31.078s | 16 / 0 / 49.907s |

Before the fix, a 3s-per-start queue longer than the 30s lock timeout
lost its tail to `TimeoutError` (10 of 16 succeeded, 6 timed out). After
the fix every start succeeds and the wall time is the serial sum of the
holds, as expected for a queue.

### Second, independent run

The manager re-ran the same script (same SHA-256) later the same evening on
the same PC, before in a fresh worktree checked out at `74a1c4f`, after on
the final change (which adds releasing the lock if writing the holder token
fails). Raw: `before-rerun.txt`, `after-rerun.txt`. It reproduces the table:

| N | D | Before: ok / timeout / wall | After: ok / timeout / wall |
|---|---|---|---|
| 12 | 3s | 10 / 2 / 31.297s | 12 / 0 / 37.688s |
| 16 | 3s | 10 / 6 / 31.484s | 16 / 0 / 50.125s |

All D=0 cases and N=4/8 with D=3s succeed in both, as above.

### Cost for uncontended starts

The holder writes a 64-byte token after taking the lock. Median single-start
hold time over 15 runs: before 0.016s, after 0.031s; Windows' timer ticks in
~15.6 ms steps, so that is one tick. Three repeats of N=4/8/16 with D=0
(`before-d0-repeats.txt`, `after-d0-repeats.txt`): before 0.52-0.58 / 0.81-0.83
/ 1.45-1.64s, after 0.53-0.70 / 0.81-1.11 / 1.53-2.09s.

### What it doesn't settle

The fake environment holds the lock for tens of milliseconds, while the real
failure (6 of ~12 starts, 2026-12-10) means real admissions held it for
seconds. That points at slow work inside the lock on a real setup (usage
refreshes, the OpenRouter usage fetch, the runner's own pooled `acquire`);
shrinking that section is a separate change.

## Tests

`tests/test_admission_queue.py` (RED on `74a1c4f`, see `red-before.txt`;
GREEN after the fix, 4 tests in 7.863s):

```
$env:PYTHONPATH="src;tests"; python -m unittest tests.test_admission_queue -v
```

Related suites after the fix (`tests.test_limits tests.test_quota_pools
tests.test_antigravity tests.test_spend_hardening tests.test_json_feeds`):
in the loop's sandboxed scratch copies, 180 tests with 13 failures and 2
errors, the same as the unchanged code there (Antigravity shared-setup links
the sandbox refuses).

Full suite on the final change, rebased onto `main` at `44bba02`, on the
development PC (2026-12-11, `python -m unittest discover -s tests -t tests`):
1783 tests, 1 failure, 8 skipped. The failure,
`test_agy_gate.GateJobTests.test_edit_job_cannot_modify_active_host_gate_package`,
depends on where the checkout lives: it fails on unchanged `main` too when
run from a worktree nested inside the main checkout, and passes with this
change from a worktree outside it.
