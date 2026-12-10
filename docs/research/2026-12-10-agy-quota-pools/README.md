# Antigravity quota pools fix (2026-12-10)

Fix commit `5071890` on `agy-quota-pools` (base `3ff6e5d`). Machine: owner's
Windows 11 PC. Date: 2026-12-10.

## Causes

1. `csa usage` merged account and all pool cooldowns into one account state
   (pre-fix `usage_view.py:248-255,362-363`), so the opus pool cooling down
   labelled both Antigravity accounts `cooldown` while Gemini pools had quota.
2. The `Room:` headline took the worst window of any model group
   (`usage_view.py:422` pre-fix), so it led with the spent Claude-and-GPT week
   even for Gemini jobs. Groups: `accounts.py:373-381`.
3. Admission was already pool-scoped and correct (verified on snapshot-shaped
   state: Neon/Hydrogen/Flash admitted on both accounts, Opus refused until its
   pool end). One hole: `limits.room` called `ranked_accounts` without a pool
   (`limits.py:213` pre-fix); now passes `pool=`.
4. No double write: a refusal cools only the leased account
   (`runner.py:333-337`, `accounts.py:331-340`). Twin cooldown ends ~0.9 s apart
   are two writes (failover attempt or second job), not one write to both.
5. Primary's usage check was failing silently with stale figures: refresh
   discarded every error (`usage_view.py:105-149` pre-fix) and Antigravity rows
   carried no freshness fields. Root cause unproven (no live agy run made;
   suspected env divergence at `runtimes/antigravity.py:593-612`). The refresh
   now stores a sanitized `check_error`, stale windows are labelled, and
   `account_report` surfaces freshness fields.

## Fix

Snapshot keeps account vs pool cooldowns apart and renders e.g. "Opus cooling
down until 2026-12-12 18:40" with account state `ok`. `room_line` takes
`model=`/`model_runtime=`: headline follows the requested model's group for
Antigravity requests only (Gemini leads when no/unknown model), others listed
after. Refusal sites in `limits.admit` pass model+runtime; `(pool ...)` suffix
only for pool-sourced refusal times. `tools.py`/`follow.py` thread job runtime.

Reviews: R1 FAIL, R2 FAIL (residuals), R3 PASS (two minor non-blocking notes:
sanitizer multi-word quoted flag values; equal-timestamp pool suffix).

## Usage before / after

Run 2026-12-10 with `PYTHONPATH` at pre-fix scratch src, then this worktree src;
same live state, percentages drift between runs, labels are the change:

- Before: `Antigravity primary cooldown ... cooldown until 2026-12-12 18:40`
  (same for gemini-2)
- After: `Antigravity primary ok ... Opus cooling down until 2026-12-12 18:40`
  (same for gemini-2)

Full before/after blocks are in the orchestrator's final report for this task.

## Tests (2026-12-10, this worktree, one module at a time)

```
test_usage_render + test_antigravity_usage + test_startup_imports -> OK (9+8+2)
test_limits -> Ran 43 tests — OK
test_quota_pools -> Ran 47 tests — OK
```

In reviewer sandboxes test_quota_pools showed one pre-existing shared-setup
link failure in the fake-agy failover test; it passes here. Full suite not run
(RAM rule). New tests cover pool-vs-account state, model-aware headline
(flipped utilisation, unknown model, cross-runtime no-steer), admission through
`limits.admit`, stale labelling, and the sanitizer no-leak cases; each was red
before its fix.
