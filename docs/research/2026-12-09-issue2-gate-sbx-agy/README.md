# Issue-2 GATE / SBX / AGY loop — proof note

Date: 2026-12-10. Machine: owner's Windows 11 PC. Base: 0.2.72 (a9af6aa). Branch: `issue2-gate-sbx-agy`. Verdicts (committed before fixes): `verdicts.md` at a797d7e. Findings source: `findings.md` (Codex review of 0.2.49, 2026-11-28) + owner extra X-1.

## Counts

- Checked: 49 (48 findings + X-1).
- Verdicts: **48 real, 1 already fixed (AGY-35), 0 not real, 0 unclear.**
- Grades before → after (real ones): medium 14 → 31 graded medium (incl. X-1), low 34 → 17, high 0 → 0. Downgrades: SBX-15, SBX-23 medium→low; AGY-22, AGY-24, AGY-25, AGY-26, AGY-27 medium→low. No upgrades.
- Fixed: all 48 real, except AGY-14 which is **partial** (see Residuals). AGY-35 needed no change.

## Commits (fix commits all marked `[security]`)

| Commit | Findings |
|---|---|
| 43edea8 | SBX-14,17,18,23,24,25,26,27,28 |
| 449dca2 | SBX-15,16,20,21,22 |
| 664d1c6 | GATE-20,22,23,27,31 |
| 0204023 | GATE-21,24,25,26,28,29,30 |
| 8b0836a | AGY-17,19,20,22,25,28,29,32,33,34 |
| bf92844 | AGY-14 (partial),15,16,18 |
| e37bca4 | AGY-21,23,24,26,27,30,31 |
| 38fb84a | X-1 git identity copy |
| e9e99b7 | AGY-14 leftover runtime-secret cleanup (ship-gate fix) |

Each fix landed with regression tests written red-first (reported failing before the fix) and a fresh Reviewer per unit; GATE-29 needed four rounds (global→per-statement→newline→substitution/nested-backtick bypasses closed one by one). Ship gate: two fresh phase reviewers — first round FAILed only on docs/leftover cleanup (e9e99b7), second round PASS/PASS at e9e99b7.

## Round 1 review (2026-12-10)

Two independent reviewers re-checked the branch: 3 medium + 4 low (SBX/GATE/X-1) and 8 low (AGY, one note-only). The GATE-30 medium was a real regression vs main (manager-confirmed by probe): positioned matching missed keywords/wrappers/launchers/interpreter arguments, auto-approving e.g. `timeout 5 shutdown` in sandboxed edit jobs. All round-1 findings fixed with red-first tests and per-batch reviewers; table in `verdicts.md` (round-1 section).

| Commit | Round-1 findings |
|---|---|
| 7dd10c9 | GATE-30 regression (9 manager probes + adversarial variants, test per line), GATE-29 subcommand scope, pwsh positional tier loss |
| c2d194d | GATE-21 env-form redaction, GATE-20 hardlink identity checks |
| 0b3f955 | SBX-16 `return`, GATE-24 POSIX descendant kill, X-1 resolved `git` |
| 89e7467 | AGY lows B1–B5, B7 (B8 documented remnant, B6 note-only) |

Round-1 ship re-review at c29eb8e: PASS/PASS (both fresh phase reviewers re-probed every round-1 closure; one stale warning string in `capabilities.py` fixed after).

## Round 2 review (2026-12-10)

Independent reviewer vs main (5,855-case probe): round-1 manager probes fixed, but positioned matching still dropped whole wrapper families below main (M-1), left deny→review downgrades (M-2), and GATE-20 candidates missed `.git/config` et al. (M-3). Fixed structurally — branch tier is now `max(positioned, main anywhere-match floor, interpreter recursion)`, with lowering only for sure search/read argument cases (`rg/grep/cat/echo` args, `git log --grep=`, `command -v`); DENY/REVIEW pattern definitions untouched. L-1..L-4 fixed as smalls (table in `verdicts.md` round-2 section); deliberate residuals: spaced `mysql -p` (prompt form) unredacted, `StrictHostKeyChecking` over-redaction (log-only), L-3 mid-sentence buried commands route to reviewer, L-4 reparented descendants unreachable.

| Commit | Round-2 findings |
|---|---|
| c745cd9 | M-1, M-2, L-1 (39 reviewer probe lines as red-first tests) |
| 25eae83 | M-3, L-2 |
| 52f9663 | L-3, L-4 |

Round-2 ship re-review at 52f9663: PASS/PASS. Updated counts: `test_agy_review` 182 passed (513 subtests), `test_review_gate` 27 OK (1 skip), `test_mcp_server` 14 OK. Note: OpenCode free Ember hit its daily limit mid-round (2026-12-10); remaining batches ran on claude/ember.

Updated module counts after round 1: `test_agy_review` 165 OK (6 skipped; real `os.link` tests skip under the MXC sandbox, mock-covered — run on a normal runner/CI to exercise them), `test_command_sandbox` 65 OK and `test_antigravity` 39 OK (re-run unsandboxed by the orchestrator; inside the workers' sandbox their junction tests fail on `mklink` access, environment only), `test_review_gate` 25 OK (1 skip), `test_broker_security` 21 OK (1 skip), `test_mcp_server` 14 OK, `test_bootstrap_local` 14 OK (needs `USERNAME` set in the stripped sandbox env), `test_agy_adapter` 8 OK, `test_agy_pty` 10 OK, `test_model_catalog` 3 OK.

## Tests (one module at a time; full suite not run — RAM rule for this loop)

Final counts at/near tip e9e99b7 (last run of each module; ship-gate reviewers re-ran the src set at 38fb84a and adapter subset at e9e99b7):

- `test_sandbox` 57 OK · `test_sandbox_install` 33 OK · `test_claude_command_sandbox` 24 OK · `test_command_sandbox` 65 OK · `test_host_program_lookup` 7 OK
- `test_agy_review` 143 OK · `test_opencode_reviewer` 44 OK · `test_opencode` 44 OK · `test_opencode_docs` 2 OK · `test_opencode_integration` 9 OK · `test_gate_network_paths` 15 OK · `test_claude_read` 13 OK (1 skipped)
- `test_antigravity` 37 OK · `test_startup_imports` 2 OK
- Adapter (`PYTHONPATH="../../src;."` in `adapters/antigravity`): `test_broker_security` 19 OK (1 skipped, symlink privilege) · `test_review_gate` 23 OK (1 skipped) · `test_agy_pty` 10 OK · `test_mcp_server` 13 OK · `test_bootstrap_local` 13 OK · `test_settings_guard` 4 OK (1 skipped, POSIX) · `test_model_catalog` 3 OK · `test_agy_adapter` 7 OK · `test_executor_workspace` 3 OK · `test_reviewer_client` 9 OK

Commands: `PYTHONPATH=src python -m unittest discover -s tests -t tests -p "<module>.py"` (root); adapter form above. Tests use fakes/stubs only (no installed claude/codex/agy/opencode, no `mcp` package install, no live agy).

Not run: the full suite (task rule). CI checks beyond these modules were not run locally; this branch is not pushed, so CI has not run either. The manager should run the full suite before merging (several loops' branches land together).

## Round 3 review fixes (2026-12-10, branch `gate-fix3`)

An independent reviewer FAILed the round-2 gate fixes: 2 medium + 7 low, all with repros (main tier vs branch tier measured per command). Fixed on `gate-fix3` from b5cd0f9 (integrate = 0.2.75 + this gate branch, 4defaa4). Verdicts table: `verdicts.md`, round-3 section.

| Commit | Findings |
|---|---|
| af0fc1f | M-A abbreviation bypass (git grep pager, git log `--ext-diff`/`--textconv`, rg `--pre`/`--hostname-bin`), path-qualified sure programs, short-bundle `-O` evasion, `git -P` tier regression |
| cd1e918 | M-B hardlink candidates from protected-path definitions, ws protected dirs, L-2 redactions (podman, setx, mysql-family), L-3 nested/depth deny, L-4 pid-cap kill |
| 2876c65 | test wiring: mid-file `unittest.main()` guard hid `Round3PathsRulesTests` in script mode |

How it was checked: two builder units in parallel worktrees, each test-first (red counts in the unit reports), each with a fresh reviewer (commands: 1 FAIL round on short bundles, then PASS; paths/rules: 3 FAIL rounds, each on narrower boundary variants, last one on mysql-family siblings and the `cmdLine` key, then PASS). Combined check on the merged tree: FAIL only on the test-guard wiring above, fixed in 2876c65; production repros all passed there. Ship gate at 1128bd1: PASS/PASS (two fresh phase reviewers, ~105 s and ~227 s, both re-ran the original reviewer's probes plus fresh variants: spaced/equals abbreviations, bundles, wrappers, backslash paths, cap boundaries at exactly 256/1024, deep-20 nesting). Nits only, left as-is: a stale "another builder's file" comment at paths.py:57 (the duplicated literals in commands.py remain, accurate rationale), "Round 4/5/6" comments from fix sub-rounds inside the round-3 diff, and the no-production-caller `_darwin_descendants_bottom_up` wrapper kept for the locked depth test. This paragraph was added after the gate; no code changed since 1128bd1.

Counts after (combined tree): `test_agy_review` 211 OK (182 before; also 211 in script mode), adapter `test_review_gate` within discover: 118 OK (3 skipped). Commands: same forms as above (`cd tests && PYTHONPATH=../src python -m unittest test_agy_review`; adapter `PYTHONPATH="../../src;." python -m unittest discover -s tests`). Not run: full suite (task rule, one module at a time). This branch is not pushed.

New residuals noted during round 3, all pre-existing on main/b5cd0f9 (same tier there), so not regressions: quoted exec options (`git grep "--open-files-in-pag=shutdown" ...`) tier 0; `docker login -p123456` attached-digit leak (the digit exemption only masks mysql-family programs); hardlinks to home `~/.config/gh/hosts.yml` and ws `.github/workflows/ci.yml` approve. Documented round-3 residuals kept by design: prose buried mid-sentence (`please cat ~/.ssh/id_rsa` → reviewer), copied (not hardlinked) protected files, real macOS `/usr/bin/pgrep` kill path (tests mock it on this Windows host).

## Residuals / open

- **AGY-14 partial:** per-launch runtime identity is generated per server launch and passed via environment; approvals bind to it and stale approvals are rejected. Propagation server→agy→hook/broker relies on env inheritance, unverified live (no agy on this PC; live jobs need owner OK). If AGY strips it, the check fails closed (deny), never cross-launch.
- **X-1 npm/playwright-cli half:** unchanged by recorded decision (no narrow `agy --sandbox` grant exists). Git identity half fixed (38fb84a): only `user.name`/`user.email`/`user.signingkey` copied via host-side `git config --no-includes`; credential helpers/URL rewrites/aliases/includes never copied or followed.
- GATE-20 linked-instructions half: closed in round 1 (c2d194d) via hardlink identity checks; a *copy* of a protected file under an innocent name is still indistinguishable (documented limit).
- GATE-25: size enforced at write (launch fails clearly) instead of relocating the deny list; no entries dropped.
- GATE-23 uppercase attached clusters (`-QPx`): note-only (case-sensitive tools).
- GATE-21: credential tokens in URL *path segments* not redacted (no generic signal).
- AGY-16: check-then-unlink TOCTOU remnant for a non-cooperating swapper (loses only its planted file; HMAC/digest still gate execution). Approval `.lock` files never cleaned (litter only).
- AGY-23: secret scan covers path-named args + command text; hypothetical other field names fall through to the reviewer.
- AGY-26: lock-exclusion proven by code inspection (shared `settings_lock`), test proves re-read/merge.
- AGY-27 Windows: temp file `0o600` is advisory; best-effort `icacls` (original DACL not copied, documented).
- SBX-16 edge: final native failure preceded by suppressed PS error exits 1, not native code.
- SBX-25: signal-killed launcher surfaces as 128+sig exit (nonzero either way).
- Reviewers left red-check stash entries in the shared stash (harness denied drops): tags `rev1-redcheck-sbx14-28-20261210`, `sbx15-16-20-21-22-review-rev2-a7f3`, `gate-rev3-redcheck-20261210a`, `rev4-redcheck-7741`, `u4rev5-r2-redcheck-9c41`, `AGYREV9-RED-x7q2`, `U5R2-RED-a91f`, `agy14151618-redcheck-rev11-review`, `agy21-31-redcheck-review-20261210` — contents already applied in their scratch copies; safe to drop by tag after confirming. (One reviewer's drops succeeded; entries already gone need no action.)
