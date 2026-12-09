# Verdicts — issue2-acct-rt (verified 2026-12-09, csa 0.2.72 / a9af6aa)

Every finding in `findings.md` (46) plus X-1/X-2 checked against current code by
Ember Investigators (5 batches), spot-checked by the orchestrator (RT-22, X-1,
X-2, ACCT-6, RT-24, ACCT-26 confirmed by reading the cited lines).

**Counts: real 46 · already fixed 2 (RT-22, X-2) · not real 0 · unclear 0.**
No real finding graded high; 23 medium stayed medium, the rest downgraded to low.
ACCT-29 OpenCode half and ACCT-31 for current records are already fixed (Codex
half / legacy records remain real).

| id | original severity | verdict | new grade | evidence | fix size |
|---|---|---|---|---|---|
| ACCT-6 | medium | real | medium | plans.py:176-190 normalize_model only handles opencode `#variant`; antigravity `-high` suffix passes with effort=None so cap_effort is a no-op | M |
| ACCT-7 | medium | real | medium | accounts.py:278-296 cooldown_probe_due stays true until cooldown_until; nothing clears it on success, utilization returns None | S |
| ACCT-8 | medium | real | medium | limits.py:245-270,465-466 queued job gets account=None, no weekly reservation persisted | M |
| ACCT-9 | medium | real | medium | limits.py:222-237,450-458 spend refusal raised if any candidate spend-blocked, even if another only needs a slot | S |
| ACCT-10 | medium | real | medium | limits.py:399-420,467-473 continuation waits for capacity before ceiling/cooldown checks at 490/495 | S |
| ACCT-11 | medium | real | medium | quota.py:56-64 room_cap includes pool-cooled account's utilization (repro: cap 4 instead of 1) | S |
| ACCT-12 | medium | real | medium | limits.py:349-358 accounts.py:382-411 slots only recorded for caps enabled at launch; later cap sees busy=0 | M |
| ACCT-13 | medium | real | low | spend.py:156-166 reserve/_load run before configured check; corrupt ledger blocks uncapped runtimes (torn status half fixed) | S |
| ACCT-14 | medium | real | low | spend.py:205-210 existing reservation without ended_at skips finished_at fallback; recovered at read time | S |
| ACCT-15 | medium | real | low | spend.py:23,293 binary floats; 2.30-1.30=0.9999999999999998 < $1 minimum (repro confirmed) | S |
| ACCT-16 | medium | real | low | quota.py:25-29 job_pool recomputes pool from today's default_model for legacy unpooled jobs; new jobs save model+pool (jobs.py:282) | S |
| ACCT-17 | medium | real | medium | accounts.py:107-124 partial rate-limit event replaces whole windows dict (repro: seven_day erased) | S |
| ACCT-18 | medium | real | medium | accounts.py:189-222 set_cooldown overwrites deadline/probe unconditionally; 60s retry replaces weekly probe (repro) | M |
| ACCT-19 | medium | real | medium | usage_view.py:33-48 mtime sorted only within day folder; refresh breaks at first usable file (repro) | S |
| ACCT-20 | medium | real | low | usage_view.py:63,72-73 reads file before stat, compares outside lock; equal-ts snapshot discarded (repro) | S |
| ACCT-21 | medium | real | low | openrouter.py:87-90,148-160 cache keyed by account name only; key never resolved before cache hit (repro) | S |
| ACCT-22 | medium | real | low | jobs.py:279-280 admission-capped effort persisted; runner.py:569-575 only lowers, original request lost | S |
| ACCT-23 | medium | real | low | limits.py:119-125 count_active skips jobs without runner.pid even when status has runner_pid (repro) | S |
| ACCT-24 | medium | real | low | accounts.py:243-252 ranking uses max_utilization ignoring resets (repro: expired 99% outranks live 10%) | S |
| ACCT-25 | medium | real | low | accounts.py:21-23,127-135,178 numeric-only Retry-After; valid 0 discarded to 60-min default; HTTP-date unparsed (repro) | S |
| RT-15 | medium | real | medium | runtimes/codex.py:813-825 malformed merged TOML writes unvalidated primary text; new destination skips validation | S |
| RT-17 | medium | real | medium | runtimes/codex.py:862-868 final depth disables CSA MCP only, native multi_agent stays on (reviewer disables it) | S |
| RT-19 | medium | real | medium | runtimes/antigravity.py:164-172 GOOGLE_LOGIN_ENV lacks AGY_ADC_AUTH; grep finds it only in docs | S |
| RT-20 | medium | real | medium | runtimes/claude.py:504-521 _mcp_servers ignores disabledMcpServers (mcp_translate.py:254 already reads it) | S |
| RT-21 | medium | real | medium | runtimes/codex.py:185,861 launch ignores trust; untrusted malformed project TOML aborts launch (absent-name stub fixed) | S |
| RT-22 | medium | already fixed | - | runtimes/codex.py:886 edit resume emits writable_roots override; tests/test_continue_access.py:297 asserts it (2026-12-08) | - |
| RT-23 | medium | real | low | runtimes/claude.py:424-429 sidecar copied only if destination absent; existing partial dir treated as complete | M |
| RT-24 | medium | real | medium | runtimes/antigravity.py:482 last_text substituted for empty response before denied check at 485 (repro: denied reported success) | S |
| RT-25 | medium | real | medium | runtimes/claude.py:265-285 + codex.py:703-715 retry diagnostics classified before terminal auth; Claude errors[] ignored (repro) | M |
| RT-26 | medium | real | medium | codex.py:59, antigravity.py:117, opencode.py:72 bare `quota` in LIMIT_RE incl. stderr; disk quota → usage_limit (repro, all three) | M |
| RT-27 | medium | real | medium | runtimes/reviewers.py:73,109,133 find() without enabled check, unlike config.py:215 worker_accounts() | S |
| RT-28 | medium | real | medium | runtimes/reviewers.py:185-189 catches only Unavailable; PermissionError from fallback destroys chain (repro) | S |
| RT-29 | medium | real | medium | runtimes/opencode.py:478-483 restores only OPENCODE_* after scrub drops OPENAI_API_KEY etc. (repro) | M |
| RT-31 | medium | real | medium | runtimes/reviewers.py:150-151 forwards effort=max; agy_review emits model_reasoning_effort="max" (repro) | S |
| ACCT-26 | low | real | low | identity.py:254-262 SequenceMatcher ≥0.9 fallback accepts "Do deploy…" for "Do not deploy…" (repro) | S |
| ACCT-27 | low | real | low | identity.py:232-233 backward substring search; pending stores body only (follow.py:1124) (repro) | M |
| ACCT-28 | low | real | low | identity.py:127-128 opens only XDG default db, ignores OPENCODE_DB (repro with temp sqlite) | S |
| ACCT-29 | low | real | low | identity.py:376 raw effort compare; Codex max→xhigh mismatch (repro). OpenCode half fixed at jobs.py:271 | S |
| ACCT-30 | low | real | low | plans.py:127-129 inner .claude.json checked before sibling; runtime claude.py:163-166 sibling first (repro) | S |
| ACCT-31 | low | real | low | usage_view.py:132,213 age falls back to updated (bumped by leases); current writers set observed_at, legacy only | S |
| ACCT-32 | low | real | low | config.py:326-328 case-sensitive pool names; accounts.py:425 verbatim lock dir collides on Windows (repro) | S |
| ACCT-33 | low | real | low | quota.py:120-122 cutoff applied per attempt before dedup; follow-up extends charge (repro via pool_state) | S |
| RT-32 | low | real | low | claude.py:369,386 stdout+stderr JSON parse fails on trailing warning; codex.py:770,781 startswith fails (repro) | S |
| RT-33 | low | real | low | codex.py:242,353,886 bare json.dumps surrogates for non-BMP rejected by TOML (repro); _toml_value exists at :527 | S |
| RT-34 | low | real | low | antigravity.py:82,1288 counts Python chars (24000); Windows limit is UTF-16 units of whole argv (17k emoji repro) | S |
| RT-35 | low | real | low | opencode.py:733-746 STATUS_NOTE gated on thinks_aloud(None); plugin later picks csa DeepSeek default (follow.py:987) | M |
| X-1 | medium (owner) | real | medium | limits.py:390-393 admit() refreshes Codex/Antigravity only, never Claude; Room line uses stored usage (usage_view.py:394) while `csa usage` uses claude_usage.observation(refresh=True) | M |
| X-2 | medium (owner) | already fixed | low (residual) | No 1h cap: runner.py:316-332 + accounts.py:266-275 honor Google's stated reset to 7d (test_antigravity.py:46). Residual: parser misses wordings like "will reset in 5h" / clock times, falls back to 60m (config.py:528) | S |

Fix sizes: S = small/localised, M = touches admission/failover or several call sites.

## Addendum: independent review round 1 (2026-12-10)

A fresh Ember reviewer re-read the whole branch and found one medium and six
lows in the fixes above (no highs; tests not weakened). All fixed on top of
`3ff6e5d`, each Builder → fresh Reviewer, red-first tests:

| id | verdict on the phase-1 fix | new grade | fix commit |
|---|---|---|---|
| M1 | real regression: suffix-cap / rewritten-model refusals returned `ERROR`, so failover died instead of trying the next account | medium | `adad85a` (returns `NO_ACCOUNT` before start; test updated + full-run failover test) |
| L1 | `resets in 5 hours and 12 minutes` parsed as +5h only | low | `87e1433` |
| L2 | `will reset at 5:34 PM tomorrow` parsed as today | low | `87e1433` (tomorrow +1d; yesterday → None) |
| L3 | Codex terminal limit + stderr 401 classified `auth` | low | `35daef5` (terminal failure text before stderr auth) |
| L4 | Claude sidecar merge: dest link failed even with no source sidecar, after transcript copy; dest links written through | low | `7da0de3` (pre-flight before any copy) |
| L5 | Legacy records without `observed_at` lost `left%`/`updated_at` in `csa usage` | low | `87e1433` (one-time `observed_at := updated` backfill on load, persisted once) |
| L6 | `newest_rollouts` statted every rollout file on every admission | low | `35daef5` (bounded newest-first scan, stops after ≥7 day folders past the bound; documented residual for sessions writing into folders >7 folder-days old) |
| L7 | Identity line could compare against a preflight-blocked attempt's effective values | low | `adad85a` (record after preflight; follow skips before-start attempts) |

Probe scratch files from that review (`probe_review.py`,
`tests/test_probe_review.py`) are gone from the worktree (verified absent,
`git status` clean). Final test state after round 1 fixes: 740 tests OK across
36 modules (3 skipped), one module at a time; see `README.md`.
