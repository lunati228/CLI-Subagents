# Open items loop (2026-12-10): CORE-8, CORE-18, stale plan label, AGY-14 residual

Date: 2026-12-10. Machine: owner's Windows 11 PC. Base: b5cd0f9
(`integrate` tip at loop start: 0.2.75 + issue-2 merges). Branch:
`open-items`. Not pushed; no CI run (another loop owned merge-failure
fixes on `integrate` meanwhile; relay code untouched here).

Loop: 4 Investigators, 4 Builders (own worktrees), 4 fresh Reviewers,
fix rounds for reviewer lows/nits, 1 combined reviewer, 2 ship-gate
reviewers — all Ember free (`meta/muse-ember-1.1:free`, effort max,
account `ember`, standing override to 2026-12-15). No full suite run
(task RAM rule): one test module at a time, sequential.

## Fixes

### CORE-8 (medium) — lease path could lease a ceiling-excluded account

`limits.room` admission excluded accounts at `usage_ceiling`, but
`accounts._acquire` only demoted them in ranking and leased the next
one when the eligible account was busy (or when pinned / all at
ceiling). `_acquire` now applies the identical ceiling check
(`accounts.py`, mirroring `limits.py:264-270`: expiry-aware windows
utilization, pool cooldown-probe bypass, `>= ceiling`, skipped when an
explicit `override` is given), counted like budget-blocked:
eligible-busy + ceiling → `busy=True`; all-ceiling →
`(None, earliest, False)`. `ranked_accounts` untouched.

Red first: `AssertionError: 'a1' is not None` /
`'a1' != 'a2'` (0.99 account leased over a 0.9 ceiling). Antigravity
note: records carry `groups`, not `windows`, so admission's ceiling
never fires for antigravity and the lease mirrors that — pre-existing
divergence in both paths, unchanged (reviewer-verified).

### CORE-18 (low, POSIX) — kill_tree missed setsid/reparented descendants

Spawns already used `start_new_session`, but a descendant calling
`setsid` escaped the original process group that POSIX `kill_tree`
signalled. `fsutil.kill_tree` on POSIX now snapshots descendants via
the `/proc` ppid walk **before** signalling (`_descendant_pids`),
then TERM → grace → KILL to the root pid+pgid and each descendant
pid+its own pgid (`_kill_tree_posix`); `pid <= 1` never signalled;
sleep only when a TERM landed; no `/proc` (macOS) falls back to
killpg-only. Windows `taskkill /T /F` byte-identical. Honest limit in
the docstring: a double-forked daemon whose ancestors all exited
before the call is undiscoverable.

Red first: mocked tests failed pre-fix (helpers absent; reviewer also
proved a killpg-root-only mutant fails the mocked test, and added an
order assert snapshot-before-first-signal). POSIX integration test
(setsid grandchild killed, asserted dead) skips on Windows and runs
on Linux CI — **not run on this host**.

### Stale plan label — `csa usage` showed Team seat as max-5x

`plans.detect_claude_plan` returned the first matching tier with
`userRateLimitTier` before `organizationRateLimitTier`. Live-shape
primary `.claude.json` (non-secret fields): stale
`userRateLimitTier=default_claude_max_5x`, unmapped
`organizationRateLimitTier=default_raven`, `organizationType=
claude_team`, `seatTier=team_tier_1`, no `subscriptionType`
(`claude auth status` reports `None` too, so it is not spawned).
Detection order is now: team/enterprise organization markers
(`organizationType`/`seatTier`) → known `subscriptionType` →
`organizationRateLimitTier` → `userRateLimitTier`; `default_raven`
stays unmapped; personal logins unchanged. `docs/configuration.md`
sentence updated to match. No credential files read.

Red first: 3 of 4 new tests failed (`'max-5x' != 'team'`), personal
control passed throughout. Reviewer probed 21 synthetic edge cases
all correct (unknown spellings fall through to tiers, no crash).

### AGY-14 residual — env-inheritance proof (test-only)

No subprocess-level test existed that the per-launch identity
(`ANTIGRAVITY_BRIDGE_RUNTIME_SECRET`) reaches hook/broker through
environment inheritance. Added to `test_broker_security.py`: fake-agy
spawns hook with no `env=` → hook issues; broker child inherits →
consumes; stripped env → broker denied with the exact missing-secret
`ValueError`, approval unconsumed (inherited retry then succeeds);
stripped hook fails closed, no approval file. Honest note: the
inherited case passed immediately (behaviour existed, was untested);
strength is in the stripped asserts. Reviewer mutation probe was
classifier-denied (could not weaken `broker_security` in scratch);
bite rests on exact-message + unconsumed assertions. **Real-agy hop
still unverified live** (no agy run, per task).

## Tests (sequential, one module at a time; full suite NOT run)

Commands: `cd tests && PYTHONPATH=../src python -m unittest <module>`;
adapter: `cd adapters/antigravity && PYTHONPATH="../../src;."
python -m unittest tests.test_broker_security`.

Combined-change reviewer (all modules, this checkout):
test_limits 46 OK (44 baseline + 2 CORE-8), test_claude_plan_label
4 OK, test_kill_tree_posix 4 ran OK (1 skipped POSIX integration),
test_host_program_lookup 7 OK, test_override 23 OK,
test_account_policy 17 OK, test_fallback_accounts 3 OK,
tests.test_broker_security 23 OK (1 skipped; baseline 21).

Per-unit reviewers re-ran their modules plus red-checks (new tests
fail with the fix stashed in scratch: CORE-8 both, plan label 3/4,
kill_tree mocked mutant fails; AGY-14 strip asserts read-verified).

Pre-existing, not this loop (verified HEAD-identical by builder +
reviewer swap tests): `test_quota_pools` —
`test_each_quota_threshold_is_strict` 10 subtest failures
(`room_cap` threshold; owned by the parallel merge-fix loop);
`test_json_feeds` 1 `pool_cooldowns` failure. `test_override` flaked
once in two runs (fail 1, pass on re-run ×2).

CI checks: none run on GitHub (branch not pushed, per task). Locally:
the targeted modules above, sized to the change; full suite
deliberately not run (RAM rule from task). Linux CI still needs to
run the POSIX kill_tree integration test.

## Reviewers

Investigators: CORE-8 (full), plan label (full), AGY-14 (full, probe
chain proven), CORE-18 (partial — kept stopping after a few tools;
orchestrator read `fsutil.py:630-665` and briefed the builder
directly). Builders: all Ember free; CORE-8 builder needed several
continuations (antigravity probe `KeyError: 'pools'` from its first
ranking-key version — fixed to mirror admission; quota-threshold
failures proven pre-existing by HEAD swap). Reviewers (fresh, task
review): plan PASS (docs nit fixed), CORE-18 PASS (3 lows fixed:
root direct kill, sleep economy + pid-reuse note, snapshot-order
assert), AGY-14 PASS (case-insensitive strip nit fixed), CORE-8
PASS clean. Combined reviewer: PASS on code/tests, FAIL only on
this README's absence at that time (now written). Ship gate: see
final report / commits below.

## Commits

On `open-items`, one per unit plus evidence (no push):
CORE-8 accounts+tests; CORE-18 fsutil+tests; plan label plans+docs+
tests; AGY-14 adapter tests; CHANGELOG lines ride with each unit.
Hashes: `git log --oneline b5cd0f9..HEAD` on this branch.

Ship gate: PASS/PASS (two fresh phase reviewers, Ember free). Accepted
lows, none blocking: a descendant born after kill_tree's snapshot and
setsid before TERM still escapes (same undiscoverable class as the
double-fork daemon); CORE-8 tests don't lock window-expiry and plan
tests don't lock substring traps (`teamwork`/`steam`) — both probed
safe in code by the gate reviewers; `_acquire` loads usage even on
override (perf only).
