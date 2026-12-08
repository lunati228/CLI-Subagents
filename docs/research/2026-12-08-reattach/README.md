# Re-attach watchers after a restart

Date 2026-12-08, branch `csa-startup`, owner's Windows 11 PC.

Restarting Claude kills the manager's background `csa run --watch` / `csa message --watch` commands; the jobs keep
running, so nobody wakes the manager when they end. The `SessionStart` hook `csa hook pending` now also lists the
session's running jobs, each with `csa watch <job>` (which exits and wakes the manager when the job ends or asks a
question, like `--watch`), and tells the agent to run each as its own background command without asking, and to
`csa peek` first if unsure.

- Matching (`hooks.active_jobs`): spec `host_session_id` equals the payload `session_id`; a job with no recorded
  session matches on its cwd. Worker helpers (`parent_job`) and jobs whose runner is gone are skipped. Reads
  `status.json` / `spec.json` only: no network, no locks.
- `hooks/hooks.json` matcher is now `startup|resume|compact`. Claude Code's `source` values are `startup`, `resume`,
  `clear`, `compact`. On `startup` and `clear` only the running-jobs part is printed (no old uncollected results for a
  brand-new session); on `resume` and `compact` the finished-jobs part is unchanged and comes first.
- Tests `tests/test_reattach.py` (8): same session listed with command; other session not; cwd fallback; dead runner
  not listed; helpers skipped; finished part unchanged and first; `startup` shows running only; nothing prints nothing.
  Also passing: test_always_resume 15 (one assertion loosened: a queued continuation without a session may now be
  listed by the cwd fallback, the lost job itself is not), test_lifecycle 39, test_claude_command_sandbox 21.
