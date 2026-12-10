# Pane job controls: Pause, Resume and Cancel (2026-12-10)

Built by the loop-building orchestrator (Ember workers, effort max) on branch
`pane-job-controls`, based on `issue2-core-cli` at `3aa12fa`.
Machine: owner's Windows 11 PC. Date: 2026-12-10.
Commits: `1d996a0` (csa side), `ef67c1e` (pane side), `4f124cc` (session-id
inheritance fix). Version bumped to 0.2.73 (`pyproject.toml`,
`src/cli_subagents/__init__.py`, `.claude-plugin/plugin.json`).

The owner checks the buttons live after install; everything below the
"verified" line was checked with fake runtimes and the mod test harness, no
real model jobs. The mod API can run commands from a button: the pane already
ran `csa peek` via `$.process.run(['csa','peek',id,'--json'])`, and the new
buttons use the same mechanism with `csa pause|resume|cancel <id>`.

## What was built

csa side (`src/cli_subagents/`):

- `csa pause <job>`: stops the worker, keeps its conversation. Records
  `state="paused"`, `outcome="paused"`, `paused_at` in `status.json` (new
  `PAUSED` outcome in `runtimes/base.py`). Mirrors `jobs.cancel` with a
  `pause` marker file the runner polls (15s, then orphan-kill fallback);
  refuses when there is no session to resume, no-ops when finished, records
  done/lost for a lost runner with no session. `_switch` (access change)
  now pauses instead of cancelling. Cancel wins a pause/cancel race.
- `csa resume <job> [text]`: continues the same session as a new job
  (`continues=<old>`), default text "Continue the task from where you
  stopped." Works on paused, usage-limit, error and cancelled jobs; refuses
  active or worker-alive jobs. Claims the old job's pending delivery.
  Continuations inherit the previous job's `host_session_id` when
  `CLAUDE_CODE_SESSION_ID` is absent (env still wins).
- Cancel after pause: `jobs.cancel` ends a paused job for good
  (done/cancelled, marker dropped, `paused_at` cleared).
- Caps: paused is not in `ACTIVE_STATES`, so it does not count toward
  running caps, account leases or stale recovery (proven by test).
- Feeds: `paused` shows in `csa jobs --json --all`, `csa peek --json`
  (pane_state/verdict/elapsed anchored on `paused_at`), `csa status` and
  the live feed. Default `jobs --json` (no `--all`) still excludes it, as
  before for other non-active states.
- Parent notification: pause wakes the parent through the usual
  watch/hook path with PAUSED wording and resume guidance ("pause keeps
  the conversation; run `csa watch <old>` / `csa resume <old>`"), not a
  failure. `pending_jobs` includes paused; `wait_any`/`_result` treat it
  as finished/claimable; `follow` prints a PAUSED line. Resume mints a new
  job id, so no pre-existing watcher follows it automatically; the
  pause-wake text and SessionStart reattach list point the parent at it.
- MCP: `subagent_pause` / `subagent_resume` definitions, dispatch and
  `_COMMAND_TOOLS`; `hooks/hooks.json` matcher adds `subagent_resume`
  only (a pause matcher would double-wake the caller).

Pane side (`hooks/csa-status/`):

- Job details header: Pause on running jobs (queued/waiting/starting count
  as running), Resume on paused/usage-limit/error endings, Cancel on
  running/paused. Cancelled and done jobs get no Resume. Buttons use the
  host `Button` component; only this session's own jobs get buttons
  (own-job derivation excludes `chain_context`/`parent_job` entries).
- Cancel confirms inline: "Cancel job?" with Yes/No; pressing Cancel alone
  runs nothing. Pause/Resume run immediately.
- Commands run deferred (`$.clock.after`) via
  `$.process.run(['csa', verb, id], {timeoutMs: 20000})` (cancel waits up
  to 15s server-side). While running, the button shows
  "Pausing…/Resuming…/Cancelling…" and a second press is a no-op. Failure
  (exit code/stderr) shows inline in the details. Success refreshes the
  list and detail; Resume lands on the continuation job.
- Paused chip: new `paused` row result with the `warning` tone, distinct
  from cancelled (blue), done (green), failed/limit (error) and running
  (white). State-first precedence in `jobControls`/`jobOutcome`: a stale
  outcome never resurrects buttons on a cancelled/done/active job.
- Help line in the details: "Pause keeps the agent's conversation so you
  can resume it. Cancel ends it."

## State in each view

| View | Paused shows as |
|---|---|
| `csa jobs --json --all` | `state`/`outcome` paused |
| `csa peek --json` / live feed | pane-state `paused`, verdict with resume hint |
| `csa status` / watch / follow | PAUSED end with resume guidance, exit path unchanged |
| Agents pane list | Paused chip, warning tone, under Finished |
| Agents pane details | Resume + Cancel buttons, help line |

## Checks (raw output, this branch, 2026-12-10)

Python, one module at a time (`cd tests && PYTHONPATH=../src python -m unittest <module>`),
run by the orchestrator on the landed tree:

- `test_pause_resume` 15 OK (new; red-first: fixes 1-3 of the csa review
  and the session-inheritance test each failed before their fix)
- `test_startup_imports` 2 OK; `test_limits` 23 OK; `test_json_feeds` 20 OK
- `test_live_feed` 26 OK; `test_watch_peek` 25 OK; `test_resume_alive` 2 OK
- `test_continue_access` 23 OK (baseline at 3aa12fa in the worker sandbox:
  22 OK + 1 env ERROR from a silent `taskkill` failure; passes here)

Mod, from the worktree root:

- `CLAUDE_CONFIG_DIR=<scratch in .worktrees, deleted after> claude plugin test .`
  → 66 pass, 0 fail, 2 files
- `claude plugin validate .` → passed (only the pre-existing `ICON_MISSING`
  warning)
- Type check: copied `typecheck.ps1`, pointed `$repo` at this worktree,
  `powershell -ExecutionPolicy Bypass -File typecheck.ps1` → `tsc exit 0`

Not run: the full Python suite (owner rule: one module at a time, RAM).
Known baseline failures in the worker sandbox at 3aa12fa, unrelated env
issues: `test_lifecycle` 1 FAIL (shell-hook spawn), `test_always_resume`
1 FAIL (killed-runner timing), `test_follow.test_antigravity_run` 1 FAIL
(Antigravity CLI linking). Gate reviewers ran extra modules
(`test_plugin_hooks` 2 OK, `test_runner_core_regressions` 18 OK).

## Loop record

- Investigators: pane feasibility YES via `$.process.run` (same path as
  `csa peek`); csa map with baseline counts above.
- Builders: csa unit and pane unit in parallel worktrees, landed as
  `1d996a0` and `ef67c1e`.
- Task reviews: csa PASS with 3 minor defects (lost-pause recorded paused,
  resume did not claim pending delivery, stale `paused_at` after
  cancel-after-pause) — fixed in the same commit series, tests red-first.
  Pane PASS with 1 latent precedence defect (stale paused outcome) — fixed
  state-first with incoherent-pair tests; re-review PASS; one further
  low latent mismatch (failed/success+paused row) fixed the same way.
  Pane builder deviation accepted: `failed` state keeps the usage-limit
  row because `pane_state` emits limit endings as state=failed.
- Ship gate round 1: both reviewers PASS. One medium unproven risk
  (pane-spawned `csa resume` may lack `CLAUDE_CODE_SESSION_ID`, so the
  continuation would not read as this session's own) — fixed in `4f124cc`
  (continuations inherit the previous job's session id).
- Ship gate round 2 (repeat after the fix): both fresh phase reviewers
  PASS, no defects in the change. Gate 1 (Ember free, OpenCode) ran
  `test_pause_resume` 15 OK and `test_limits` 23 OK; gate 2 ran
  `test_pause_resume` 15, `test_limits`+`test_resume_alive`+
  `test_startup_imports` 27, `test_json_feeds` 20, `test_watch_peek`+
  `test_continue_access` 48 — all OK. Both noted the pane/mod numbers
  (66 pass, tsc 0) are the orchestrator's, gate-denied in their sandboxes,
  and that pre-4f124cc continuations with no session id stay
  `chain_context` (historical records, not fixable retroactively).

## Known minors left as-is

- Pane offers Pause on fresh queued jobs; `csa pause` refuses them (no
  session yet) and the error shows inline. Graceful, by design.
- `hooks.py` SessionStart header still says "jobs that finished" above
  paused entries; SKILL/docs tables say `subagent_resume` covers "paused
  or cancelled" though the code also resumes limit/error/lost endings.
- Cross-job pending race in the pane: starting a control on one job while
  another is pending is silently dropped; `askCancel` can overwrite
  another job's pending state. Low; single-pane use.
- Pre-existing: `csa watch`/`follow` exit 1 for every non-success outcome
  including paused (same as cancelled before); the PAUSED text is the
  signal. `quota.py` legacy weekly-count fallback does not list `paused`
  (attempt-less legacy records only). The 15s pause fallback race mirrors
  the pre-existing cancel pattern.
