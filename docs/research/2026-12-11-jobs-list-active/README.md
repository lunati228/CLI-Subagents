# Jobs list hid an active job behind the finished limit

Date: 2026-12-11. Machine: DESKTOP-4SSJMVR (Windows 11). Code: worktree
`CLI-Subagents-jobs-list-active` at commit `5c92e77` plus the fix described
below (uncommitted in this worktree). No commit/push was made by this task.

## Bug

`csa jobs --json --all` (default history: limit 20) walked job folders newest
first and stopped after 20 rows counting finished and active alike
(`peek.job_feed`). A still-running older job therefore vanished from the list
as soon as 20 newer finished jobs existed — the pane/chat showed no agent
for it. Reported case: job `20261211-140352-e2e605` still running but absent.

## Fix (`src/cli_subagents/peek.py`)

- The limit now caps **finished rows only**; every active job always appears,
  however far back its folder sits.
- Past the finished cap the scan no longer breaks. Each remaining folder gets
  only a cheap check — `status.json` alone (`load_status(repair=False)`, or the
  already-loaded `selected` status when `--session` filters) — and only a job
  whose effective state is still active gets the full row (spec + cost/activity
  pass). Finished jobs past the cap cost one small status read, not a full row.
- `_effective_state(job_id, status)` wraps `_liveness` for `ACTIVE_STATES`, so
  an active-but-stale job that collapses to `lost` counts as finished in both
  the full row and the cheap tail check.
- `--session` filtering and chain-history rows are unchanged (ancestors are
  still appended past the cutoff on the default-history path).
- Paused counts as finished for the limit. Verified before deciding:
  `hooks/csa-status/data.ts:232` `activeJob` is only
  queued/running/waiting, `hooks/csa-status/register.tsx:251` `LIVE_STATES`
  matches, and a paused job's status state is `paused` — not in
  `jobs.ACTIVE_STATES` (`src/cli_subagents/jobs.py:55`). The pane treats
  paused as a stopped state that can be resumed, so it is capped like other
  finished rows rather than always shown.

## Tests (`tests/test_json_feeds.py`)

Red first, before the fix:

- `test_active_job_beyond_the_finished_limit_still_appears` — 25 folders,
  oldest (`job-00`) running, 24 finished; `job_feed(20, include_finished=True,
  include_chain_history=True)`. Failed as expected:
  `AssertionError: 'job-00' not found in {...20 finished ids...}`.
- `test_paused_job_counts_toward_the_limit_like_a_finished_one` — same shape
  with the oldest job paused; passed before and after (guard for the paused
  decision above).

After the fix both pass: running `job-00` is the last row, exactly 20 finished
rows, 21 total. Two pre-existing assertions encoded the old counting and were
updated to the new contract (active always shown, finished capped at the
limit): `--all --limit 2` now yields the waiting job plus 2 finished (was 2
total), and the chain-history `--limit 20` case now includes all 21 ids
(20 finished + the running latest; was 20 excluding the oldest finished).

Checks run (2026-12-11, this worktree):

```
cd tests && PYTHONPATH=../src python -m unittest test_json_feeds test_follow test_limits
Ran 114 tests in 132.133s  OK
```

## Live measurement: `csa jobs --json --all`

Command (read-only; Python timing wrapper around a subprocess):

```
PYTHONPATH=src python -m cli_subagents jobs --json --all
```

| When | Elapsed | Rows | `20261211-140352-e2e605` present |
| --- | --- | --- | --- |
| Before fix, 2026-12-11 ~15:54 +01 (orchestrator measurement, pre-fix code) | 0.706 s | 20 | No — missing although still running |
| After fix, 2026-12-11 16:11–16:14 WEST (this worktree) | 2.302 s first run, then 0.928 s / 0.821 s warm | 47, then 46 / 46 | Yes |

After-fix row states on the first run: 22 done, 19 running, 2 waiting,
2 failed, 2 cancelled (finished rows above 20 come from the preserved
chain-history ancestors on the default path). One job finished between the
first and second after-fix runs (47 → 46 rows).

Note on comparability: the before number stopped after 20 rows and streamed
no tail; the after numbers scan every folder's `status.json` and stream the
full activity pass for every active job (21 active at measurement time), so
the warm ~0.8–0.9 s is the cost of the always-show-active guarantee, not a
slowdown of the same read. The cheap tail check keeps the hundreds of older
finished jobs at one small status read each instead of a full row.
