# Auto-continue a job whose helpers are still running — proof note

Date: 2026-12-11. Commit: `b0265dd1628b6f948218d51657e958dbada6dee8` (base; the change itself is uncommitted in the worktree).
Machine: DESKTOP-4SSJMVR, Windows 11 (10.0.26300), Python 3.12.10. No real model calls, no network, no spend; all runs use fake attempts and a temporary `CLI_SUBAGENTS_HOME`.

## Problem

A worker that starts helper jobs and then ends its turn successfully ended its own job too, even though its helpers were still running. Whoever waited for the worker then found the helpers orphaned (and on Windows an attempt's job object can take a helper with it — see "Helper death" below).

## Design

In `Runner.run()`'s SUCCESS branch, before `messages.close_or_continue` (which closes the inbox when nothing is pending), the runner now checks for active helpers:

- `jobs.active_children(job_id)` (new, `jobs.py`) scans `jobs_dir()` for specs with `parent_job == job_id` whose stored state is queued/starting/running (`ACTIVE_STATES`). "Waiting" is a derived view (active + open question), not a stored state, so a waiting child counts as still running. A `recover=False` variant reads stored states without writing, for read-only callers.
- Auto-continue happens only when all hold: the turn succeeded and has a session to resume, `auto_continue_with_helpers` is on for the runtime, no open question to the parent (`messages.open_questions`), and the job is under its auto-continue cap. It then loops the same job id with the same session (the existing resume-in-place path every runtime already feeds), reusing the current lease's account as owner.
- The prompt is fixed text naming each still-running helper (`job_id (state)`) and telling the worker to wait with `subagent_wait` and carry on until its task is done, finishing only when the task is done or every helper has finished. Follow-ups that arrived meanwhile ride along on that turn.
- Each continue increments `auto_continue_turns` (kept in the job status and restored by a restarted runner, so the cap survives restarts), and writes a `csa.auto_continue` event to `events.jsonl` whose byte offset is published in the status first — the same authentication pattern as `csa.capacity_retry`, so `csa follow` prints it as a control line and no worker-supplied line can fake one. `csa peek` shows `auto_continue_turns`, `auto_continue_helpers` and the currently active helpers (additive snapshot fields).
- Cap interaction (decision): auto-continues are counted separately from follow-up turns. `MAX_FOLLOW_UP_TURNS` never blocks an auto-continue, and follow-ups consumed on an auto-continue turn do not count as follow-up turns; the auto-continue cap alone bounds the loop. Rationale: the two caps guard different things (parent-sent turns vs. the runner holding a job open for its own helpers), and the follow-up path keeps its exact old behaviour when no helper is active.
- Config (every runtime, following the existing `_flag`/validation/dump patterns): `auto_continue_with_helpers` (bool, default `true`) and `auto_continue_max_turns` (int ≥ 0, default 20; dumped only when non-default). `0` disables the loop.
- Timeout: a job is never auto-continued past its timeout. `finish()` appends a report-only note (mirroring `_undelivered_note`) naming the helpers still running and saying they keep running after the job ends; the same note covers the cap-reached and switched-off endings, and other non-success endings while helpers run.

## Prior art (shape, not imported code)

Keeping a supervisor loop alive until its children reach a terminal state is the standard shape: Claude Code/Codex background agents re-invoke the parent when a child completes, LangGraph/CrewAI loops run until a terminal node, and supervisor patterns re-prompt a worker that stops early. This change is the bounded csa-native version of that: re-prompt in place, same session, hard cap, off switch.

## Helper death (finding, not fixed here)

Nothing in csa deliberately kills a job's helpers when the job ends. But on Windows each attempt runs in a Job Object closed with `KILL_ON_JOB_CLOSE` at attempt end (`fsutil.py`); a helper started from inside an attempt tries `CREATE_BREAKAWAY_FROM_JOB` and silently falls back when refused, in which case the parent's attempt-end close kills it. That is the likely mechanism when helpers die with a parent that ends early — which auto-continue makes rare (the parent's attempt no longer ends while helpers run, except at timeout/cap, where the note now names them). `fsutil.py` is untouched in this change; surfacing the breakaway fallback there is a separate, larger decision.

## Measurement

Script: `measure_auto_continue.py` in this folder (fake orchestrator + fake helper, temporary home, no model calls). The "before" baseline is the same code with `auto_continue_with_helpers` off — the setting the change adds — so before/after differ only by that switch.

Command (from the repository root):

```
PYTHONPATH=src python docs/research/2026-12-11-auto-continue/measure_auto_continue.py
```

Raw output:

```
before-off: exit=0 orchestrator_turns=1 auto_continue_turns=0 helper_state_at_job_end=queued job=done/success
after-on: exit=0 orchestrator_turns=3 auto_continue_turns=2 helper_state_at_job_end=done job=done/success
```

Before: the orchestrator's job ended after its 1st turn while the helper was still queued. After: the job was auto-continued twice and ended only after the helper finished (the helper finishes on the orchestrator's 3rd turn by script).

Red first (written before the fix, `tests/test_auto_continue.py`):

```
cd tests && PYTHONPATH=../src python -m unittest test_auto_continue.AutoContinueTests.test_success_turn_continues_while_helper_still_running
FAIL: AssertionError: 1 != 2   (the job was called once and ended)
```

Green, targeted (from `tests/`, `PYTHONPATH=../src`):

```
python -m unittest test_auto_continue                                   # 16 tests OK (19.9 s)
python -m unittest test_runner_robustness test_messages test_limits test_config_files   # 110 tests OK (139.8 s)
python -m unittest test_follow test_json_feeds                         # 68 tests OK (129.1 s)
```

The new tests cover: continue lists the helper id/state and says to wait with `subagent_wait`; no continue without an active child; no continue with an open question; no continue at the cap; no continue with the setting off; the timeout note lists the still-running helper; config parse/round-trip/defaults/bad-cap rejection; a waiting child (its own open question) still counts as an active helper; a follow-up rides along on an auto-continue turn; the auto-continue counter is restored from status when a runner restarts; peek excludes a helper whose runner died without writing anything, and rejects a boolean `auto_continue_turns`; follow prints an authenticated `csa.auto_continue` line and ignores malformed records.

## Files

`src/cli_subagents/runner.py`, `jobs.py`, `config.py`, `peek.py`, `follow.py` (event authentication/display); `docs/configuration.md`; `CHANGELOG.md` (Unreleased); `tests/test_auto_continue.py` (new); this folder. Nothing else.

## Peek cost (manager check before landing)

The first version computed `active_helpers` in every `csa peek` by scanning every job folder's `spec.json` for children. The status pane's live view calls `csa peek <job> --json` every few seconds, so that cost lands on every poll. Measured on 2026-12-11, Windows 11, about 4,600 job folders, one real job, `python -m cli_subagents peek <job> --json` three times each (Python `time.perf_counter` around `subprocess.run`):

| Code | Seconds |
| --- | --- |
| 0.2.79 (`b0265dd`), same invocation | 0.491, 0.433, 0.471 |
| Loop's first version (folder scan in peek) | 0.898, 1.118, 1.241 |
| Landed version (checks only the helpers recorded at the last automatic continue) | 0.190, 0.180, 0.181 |

Peek now reads only the job ids stored in `auto_continue_helpers`, so a job that never auto-continued reads no other job. The runner still scans job folders once at the end of each successful turn, which is when it has to find new helpers. `test_peek_checks_only_recorded_helpers` guards against the scan coming back. After the change: `test_auto_continue test_json_feeds test_follow` ran 85 tests, OK.
