# issue2-acct-rt: verified and fixed (2026-12-10)

Branch `issue2-acct-rt`, from main `6ca3606`/`a9af6aa` (csa 0.2.72).
11 commits to `3ff6e5d` (`1d7b2a3` verdicts, then B1–B7 fixes `310a30e` `e926c8e`
`05ca4bf` `35ad941` `7ce5540` `ad53fa4` `0dcae0a`, ship-gate fix `4a2ac61`,
legacy-cache migration `2ce2233`), then 4 independent-review fix commits on top
(`adad85a` `87e1433` `35daef5` `7da0de3`). Not merged or pushed (owner lands).

## Counts

48 items checked (46 findings + X-1, X-2), each verified against current code by
an Ember Investigator and spot-checked by the orchestrator; full table in
`verdicts.md` (committed first, `1d7b2a3`).

- **real: 46, all fixed.** Grades before → after: medium 36 → 23, low 12 → 23,
  high 0 → 0. Nothing was upgraded; 13 mediums were downgraded to low on actual
  impact (ACCT-13/14/15/16/20/21/22/23/24/25, RT-23, X-2 residual counts as fixed
  below). ACCT-29 was real only for Codex (OpenCode half already fixed) and
  ACCT-31 only for legacy records without `observed_at`.
- **already fixed: 2.** RT-22 (Codex resume `writable_roots`, 2026-12-08,
  `codex.py:886` + `test_continue_access.py:297`) and X-2's main claim (no 1-hour
  cap exists; Google's stated reset is honoured — residual: wordings like
  "will reset in 5h", word units and clock times now parse too).
- **not real: 0 · unclear: 0.**

Every real fix landed with a regression test written red first. Each batch went
Builder → fresh Reviewer → fix rounds until PASS (B2 needed three review rounds:
ceiling-refusal overreach mirroring ACCT-9, blind agy suffix rewrite, runner
allowed-models re-check). Cross-batch ship gate then ran twice: first gate split
(1 PASS / 1 FAIL — capped jobs got false identity mismatches, ACCT-22×29; feed
`updated_at` still fell back to `updated`), fixed in `4a2ac61`, second gate
2× PASS. Gate 2 also spotted the ACCT-21 legacy-cache regression, fixed in
`2ce2233` and re-reviewed PASS.

## What was fixed (by batch)

- **B1 `310a30e`** ACCT-7 probe clearing on fresh observation, ACCT-11 room_cap
  skips pool-cooled accounts, ACCT-15 spend rounding to 6dp, ACCT-16 stored pool
  wins over recomputation, ACCT-17 partial usage events merge windows, ACCT-21
  OpenRouter cache keyed by key fingerprint + week, ACCT-25 `Retry-After: 0` and
  HTTP-date parsing, ACCT-32 casefold-colliding pool names rejected, ACCT-33
  earliest start per job/account/pool before the weekly cutoff, X-2 residual
  reset wordings (incl. "2 months" never parsing as 120 s).
- **B2 `e926c8e`** ACCT-6 agy effort suffixes surface as effective effort, capped
  by rewriting the suffix (low/medium/high only; minimal/xhigh caps refuse) with
  allowed-models re-checked at admission and in the runner; ACCT-8 queued jobs
  reserve their weekly start; ACCT-9/10 spend and ceiling refusals only when no
  waitable account remains (pinned continuations still refused); ACCT-12 execution
  slots always recorded; ACCT-22 spec keeps requested effort, runner caps per
  leased account; ACCT-24 ranking uses expiry-aware utilization; X-1 `admit()`
  refreshes Claude usage via the throttled `claude -p /usage` observation, so the
  refusal `Room:` line no longer shows figures from days ago.
- **B3 `05ca4bf`** ACCT-13 corrupt spend ledger no longer blocks uncapped
  runtimes (capped still fail closed); ACCT-14 recovery settles at the job's
  recorded `finished_at`; ACCT-18 overlapping cooldowns keep the later
  deadline/probe; ACCT-19/20 Codex refresh ranks rollouts across day folders by
  mtime and binds the timestamp to the content read (append-during-read retries);
  ACCT-23 `count_active` falls back to validated `runner_pid` in status;
  ACCT-31 usage age is observation-based only.
- **B4 `35ad941`** RT-24 agy denied actions judged on the raw terminal response;
  RT-25 terminal errors (incl. Claude `errors[]`, terminal 401 text, Codex
  stderr 401) classified before retry diagnostics; RT-26 disk-quota/stderr
  storage errors no longer classify as `usage_limit` in any adapter; RT-32 auth
  probes keep stdout/stderr separate; RT-34 Windows argv measured in UTF-16
  units (17 000-emoji prompt rejected before spawn).
- **B5 `7ce5540`** RT-15 malformed primary Codex config never overwrites the
  destination; RT-17 final-depth Codex workers get `features.multi_agent=false`
  (+v2); RT-19 `AGY_ADC_AUTH` scrubbed for extra agy accounts/reviewers; RT-20
  failover respects `disabledMcpServers`; RT-21 untrusted project config ignored
  at launch; RT-23 Claude session sidecars merged on every transfer; RT-33 all
  Codex `-c` TOML values via the TOML encoder (non-BMP paths parse); RT-35
  OpenCode's effective model (native default, else csa DeepSeek fallback from one
  shared constant) gates the status note and the relay policy.
- **B6 `ad53fa4`** RT-27 disabled accounts rejected as named reviewers; RT-28 a
  broken optional reviewer (permission/lock errors) is left out with a warning
  instead of killing the worker; RT-29 OpenCode workers receive env vars their
  provider config explicitly references (`{env:NAME}` in the provider subtree,
  JSONC included); RT-31 Codex reviewers map effort `max`→`xhigh`.
- **B7 `0dcae0a`** ACCT-26 relay copy check is exact after quote/spacing
  normalisation (no fuzzy match); ACCT-27 deliveries bound in order (a later
  block cannot acknowledge an earlier skipped one; legacy pending entries sort
  before sequenced ones); ACCT-28 OpenCode identity honours `OPENCODE_DB`;
  ACCT-29 identity line compares adapter-normalised spellings; ACCT-30 plan
  detection follows the runtime's state-file precedence.
- **Gate fix `4a2ac61`** runner records per-attempt `effective_model`/
  `effective_effort`; identity compares against what actually launched, so
  legitimately capped jobs show no false mismatch. Feed `updated_at` is
  observation-only.
- **`2ce2233`** pre-ACCT-21 OpenRouter cache entries (no fingerprint) are accepted
  once (migration); fingerprinted entries still require the matching key.

Known accepted residuals (documented in batch reports): RT-35 follow recomputes
the effective model from user config — project-config build models on
full-access jobs are not mirrored (guarded jobs disable project config);
RT-29 env refs in `OPENCODE_CONFIG`/`OPENCODE_CONFIG_DIR` alternate files and in
non-provider sections are not passed; ACCT-7 probe clearing also clears pool
probes on fresh account observation (bounded: probe was already due).

## Independent review round 1 (2026-12-10)

A fresh Ember reviewer re-read the branch (3ff6e5d) and found 1 medium + 6 lows
in the fixes above; table in `verdicts.md` addendum. Fixed on top, Builder →
fresh Reviewer each, red-first tests:

- **M1** (`adad85a`): suffix-cap and rewritten-model refusals in the runner now
  return `NO_ACCOUNT` before start, so failover excludes that account and tries
  the next (previously `ERROR` ended the job). The test asserting terminal
  `ERROR` was updated, plus a full-run failover test (a1 refuses → a2 runs).
- **L7** (`adad85a`): `effective_*` recorded only after preflight passes, and
  follow's identity pick skips before-start attempts.
- **L1/L2** (`87e1433`): reset durations joined by "and"/commas sum fully;
  clock times accept trailing "tomorrow" (+1 day) and "yesterday" (no deadline).
- **L5** (`87e1433`): legacy usage records get a one-time
  `observed_at := updated` backfill on load (persisted once, writers keep
  judging guards on the raw stored stamp), so pre-`observed_at` records show
  figures again instead of unknown.
- **L3** (`35daef5`): Codex terminal failure text (limit/auth) is classified
  before stderr auth; stderr-only 401 still wins over retry diagnostics.
- **L6** (`35daef5`): `newest_rollouts` walks day folders newest-first with a
  bounded heap and stops after at least 7 folders scanned past the date bound,
  instead of statting every rollout file on every admission. Documented
  residual: a session writing into a folder more than 7 folder-days old can be
  missed (stated in the docstring at `usage_view.py:43-52`).
- **L4** (`7da0de3`): Claude sidecar transfer pre-flights before copying
  anything: a destination sidecar link only fails the transfer when a source
  sidecar exists, and any link inside the destination sidecar tree refuses the
  transfer before the transcript is touched.

The reviewer's probe scratch files (`probe_review.py`,
`tests/test_probe_review.py`) were already gone from the worktree when checked
(verified absent, `git status` clean); nothing to remove. RB1 was first given
to an OpenCode-pool Ember worker, which timed out after an hour having made
7 tool calls and no edits; it was re-run on the claude/ember pool per the
fallback rule and completed. The other loops' branches from `3ff6e5d` were not
touched; these fixes are plain commits on top.

## Tests (proof)

Run on a Windows 11 PC, 2026-12-10, one module at a time (never in
parallel, never the full suite), command per module:
`PYTHONPATH=src python -m unittest discover -s tests -t tests -p "<module>.py"`.
`adapters/antigravity` untouched by this diff. No test depends on the installed
claude/codex/agy/opencode (fakes/mocks in `tests/`).

Combined run at `0dcae0a`: 35 modules, **700 tests OK** (3 skipped):
test_spend 46 · test_spend_hardening 16 · test_damaged_records 10 ·
test_quota_pools 45 · test_lifecycle 46 · test_openrouter_cap 16 ·
test_limits 42 · test_claude_usage 4 · test_codex_usage 5 · test_override 23 ·
test_runner_robustness 30 · test_agy_effort 3 · test_capacity 13 ·
test_ceiling_windows 8 · test_continue_access 23 · test_antigravity_usage 4 ·
test_antigravity 37 · test_agy_gate 21 · test_codex 31 (1 skipped) ·
test_opencode 46 · test_core 38 · test_opencode_reviewer 43 ·
test_mcp_translate 13 · test_exit_codes 20 · test_follow_window 8 ·
test_claude_read 13 (1 skipped) · test_codex_agents 10 (1 skipped) ·
test_reviewer_effort 7 · test_reviewer_availability 10 · test_account_policy 17 ·
test_review_fixes 12 · test_review_round4 11 · test_relay_reask 14 ·
test_identity 13 · test_startup_imports 2.

After the gate fix `4a2ac61` the touched modules were re-run green
(test_identity 16, test_runner_robustness 32, test_limits 43, test_follow_window
8, test_relay_reask 14, test_claude_usage 4 — both ship-gate reviewers re-ran
identity/runner_robustness/limits independently, 91 tests OK each), and after
`2ce2233`: test_json_feeds 18 OK, test_openrouter_cap 17 OK (fresh focused
review PASS). That state was 725 tests OK across 36 modules.

After the round-1 fixes (RB1–RB4, each batch re-run green by its Builder and
its fresh Reviewer): test_runner_robustness 35, test_limits 44, test_identity
17, test_lifecycle 46, test_claude_usage 4, test_codex_usage 10, test_codex 33
(1 skipped), test_core 41, test_claude_read 13 (1 skipped). Final state:
36 modules, **740 tests OK** (3 skipped).

Not run: the full suite (owner RAM rule — run it on the combined landing), and
`adapters/antigravity` tests (no changes there). CI has not run (branch not
pushed); check it after the owner lands this on main.
