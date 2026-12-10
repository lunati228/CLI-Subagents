# Issue-2 core/cli findings: verification and fixes

Date: 2026-12-09/10. Machine: owner's Windows 11 PC. Base: csa 0.2.72
(6ca3606 + a9af6aa). Branch: `issue2-core-cli`. Input: `findings.md`
(54 medium/low findings from the 2026-11-28 static review of 0.2.49)
plus owner extras X-1..X-5. Verdicts with evidence: `verdicts.md`
(committed first, 33bdee5, before any fix).

## Counts

59 items verified by Investigator batches (Ember free), spot-checked
at the cited lines:

- real: 54
- already fixed: 3 (CLI-29, CLI-30, CLI-32)
- not real: 2 (CORE-24, CORE-30 — relay agents retired in 6a495eb made both moot)
- unclear: 0

Grades among the 49 real findings: 38 medium + 11 low originally;
after re-grade 26 medium + 23 low (12 downgraded: CORE-13, CORE-14,
CORE-18, CORE-22, CORE-23, CORE-27, CLI-11, CLI-13, CLI-16, CLI-23,
CLI-26, CLI-27). Extras X-1..X-5: 1 medium (X-1), 4 low. No highs.

## Fixed (51 of 54 real)

Each fix landed with a regression test seen failing before and passing
after (counts below). Small commits, ids in subjects:

| commit | ids |
|---|---|
| 9197074 | CORE-9, 11, 12, 13, 15 (resume-point correctness, phantom sessions, cancel-before-launch incl. prep window, watch neutral advice) |
| 3ec063c | CORE-10, 16, 17, 19, 28, 34 (recovery prompts, EOF/drain supervision, cooldown before lease release, bounded reads, known-zero cost) |
| dc54f13 | CORE-20, 21, 22, 23, 25, 26, 31 (JSONL physical lines, preserved live messages, legacy relay follow/failed-start ids, claim-after-flush, sync wait from runner deadline, quiet final-answer suppression) |
| 3307baa | CORE-14, 27, 32, 33 (queued-launch grace, streamed follow replay, created_at ordering, positive max_turns) |
| 36a8a68 | CLI-14, 16, 41 (staged directory refresh, manifest entry kept until removal lands, damaged-manifest tolerance) |
| 8574bd2 | CLI-17, 22, 23, 24 (cross-runtime account-home refusal incl. primaries and junction aliases, relative home resolved once, reviewer case preserved, agy canonicalized before effort check) |
| 87596b1 | CLI-11, 12, 25, 26, 27, 28, 33, 38, 39 (launch batch-arg guard, marketplace source verify, no settings on Codex-only machines, deferred-package agy skip, full quoted update command, per-probe doctor isolation, unknown plugin state fails, host primary-login hints, --home launch passthrough) |
| fd10edf | CLI-20, 40, X-3 (MCP cancellation honoured incl. no claim, invalid-UTF-8 frame survives, shadowed `progress` renamed) + riders: opencode in doctor hint tuple, suppress "no host" line beside unknown-check failures |
| 43acccd | CLI-31, 36, 37 (trusted Antigravity workspace MCP sharing via trustedWorkspaces gate, headersHelper servers skipped with warning, Windows env case-insensitive lookup) |
| bc25e87 | CLI-42, X-1, X-2 (foreground truncation announced with full path before claiming, streaming activity pass in jobs --json, verbatim outcome+message in JSON rows) |
| 07aa46c | CLI-13, 34, CORE-29, X-5 (rule replacement preserves file mode, POSIX relay inbox owner-only tighten-or-reject, setuptools>=77.0.3 + CI wheel build, examples updated to current flows) |
| be7f9e9 | ship-gate fixes: CLI-14 initial-copy staging + manifest saved after each placement, X-2 live-feed verbatim outcome, CLI-20 cancellation threaded into ask_parent, cancelled-id eviction, stale staging sweep |

Ship gate: two fresh phase reviewers per round. Round 1: PASS + FAIL
(sync crash windows, live outcome, ask_parent cancellation) → fixed
in be7f9e9. Round 2: PASS + FAIL (signature computed after rename)
→ fixed in 090f003. Round 3: FAIL + FAIL (adoption misses
link-containing trees; cancel eviction race) → fixed in c16f88e
(dereferenced-signature adoption, spawn-sequence cancel capture)
and 661fc5f (evict only when no captures remain); focused re-review
PASS (sync verified, cancel defect closed). The gate needed four
rounds; each FAIL was one narrow defect class, fixed at its cause.
Residual by design: if the source changes between a crash and the
next sync, the placed tree still conflicts (indistinguishable from an
account edit).

## Tests (sequential, one module at a time; full suite NOT run per RAM rule)

Command form: `PYTHONPATH=src python -m unittest discover -s tests -t tests -p "<module>.py"`

Orchestrator-run after all fixes: test_startup_imports 2 OK,
test_audit_fixes 33 OK (1 skipped), test_jobs_core_regressions 28 OK,
test_runner_core_regressions 19 OK, test_sync 11 OK, test_rules 28 OK
(3 skipped), test_mcp_translate 18 OK, test_config_files 19 OK,
test_json_feeds 21 OK, test_messages 10 OK, test_follow_window 17 OK.
Builder-run per batch (sequential): test_watch_peek 25, test_follow 27,
test_setup 60, test_core 35, test_live_feed 26, test_relay_input 31
(2 skipped), test_reviewer_effort 9, test_runner_robustness 29,
test_runner_identity 6, test_exit_codes 20, test_antigravity 30,
test_always_resume 15, test_damaged_records 10, test_antigravity_transfer
35, test_resume_alive 2, test_relay_messages 15, test_lifecycle 39,
test_review_fixes 12, test_account_policy 17, test_sandbox_install 30,
test_shared_context 17, test_antigravity_agents 13, test_codex_agents
10 (1 skipped), test_batch_arguments 7, test_spend 43, test_neutral_server 4.
POSIX-only integration tests (mode tightening, fchmod) skip on this
Windows host and run in CI. Wheel build not run locally (`build`
package unavailable, nothing installed); CI step added instead.
Machine: owner's Windows 11 PC, 2026-12-09/10. No push, so no CI run.

## Still open (3)

- CORE-8 (medium): lease ranking can pick an account admission
  excluded at the usage ceiling. Fix belongs in `accounts.py`/
  `limits.py`, owned by the parallel `issue2-acct-rt` loop.
  Cross-area note for that loop; not edited here.
- CORE-18 (low, POSIX-only): kill_tree signals only the original
  process group; a setsid descendant escapes (Windows is covered by
  the Job Object). Fix size L, needs POSIX testing this host can't
  give. Deferred.
- X-4 (low): relay-start modes (`--relay`, `--relay-file`, relay-path,
  relay inbox, `--window`, `relay-write` hook) are kept for pre-0.2.58
  relay installs (docs/claude-code.md:99). Nothing shipped uses them,
  but removal is a compat decision for the owner. Note CORE-22/23
  legacy-path fixes above already landed, so legacy relays behave.

## Decisions to confirm

1. X-4: remove relay-start compat (code+tests+docs, L) or keep?
2. CORE-18: attempt POSIX descendant tracking now (L, needs POSIX CI
   evidence) or leave deferred?
3. CORE-8: confirm the acct-rt loop owns the ranked-ceiling fix.
4. CLI-31 trust choice: Antigravity workspace MCP is shared only when
   the project root is in agy's `trustedWorkspaces` (fail-closed).
   Confirm that's the wanted boundary.
5. X-1 residual: jobs --json now streams (bounded memory); time is
   still O(log size) per call because exact cost needs every cost
   event and the CLI is one-shot (no cross-call cache). Accepted?
6. Stash entry `5ae62f4 review-core-inv1-check` left in the shared
   stash (drop was permission-denied; content is an already-applied
   pre-fix diff). Safe to drop manually.
7. Behaviour note (CORE-19): a usage-limit cooldown is now published
   even when a follow-up is pending, so that follow-up may fail over
   to another account instead of staying. Intended by the fix.

## Independent review round 1 fixes (2026-12-10)

On top of 3aa12fa: M1 cdc5ff5, L1+L2 494b911, L4+L5+L6 029eef7,
L3+L7+L8 bb7be5a (see verdicts.md round-1 section). M1 changed the
CLI-17 contract: shared account homes now WARN at load (stderr +
Config.warnings) instead of refusing to load; registration still
refuses. L3 residual: a fabricated .git/config origin can match the
directory-source heuristic (inherent; fail-closed everywhere else).
