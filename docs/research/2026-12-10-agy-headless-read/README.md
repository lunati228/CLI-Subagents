# agy headless jobs fail reading a worktree's `.git` file — cause, fix, proof

Date: 2026-12-10 · Machine: owner's Windows 11 PC · Fix commit: `b1b8332` ("Allow agy jobs to read their workspace .git folder") on branch `agy-headless-read` (base `a9af6aa`, csa 0.2.72). This note is committed on top of the fix commit it names.

## Failing input

Job `20261210-015140-8f6282` (under `~/.cli-subagents/jobs/`): an edit-access agy job in a git worktree, where `.git` is a file. agy 1.5.27, updated 2026-12-09.

- `review.jsonl:16` — csa's gate **approved** step 21's `read_file` of `<worktree>\.git` (rule "read inside the workspace", `src/cli_subagents/agy_review/rules.py:246`).
- `events.jsonl:39` — agy then denied it natively: "permission check failed for read_file …/.git: user denied permission"; `:40` empty response with `denied_actions:[read_file]`.
- `stderr-1.log:1` — "jetski: no output produced — a tool required the "read_file" permission that headless mode cannot prompt for, so it was auto-denied. Add an allow-rule under permissions.allow in settings.json (e.g. read_file(<target>))."

## Cause

agy ≥1.5.24 stopped letting non-strict modes (default / accept-edits / auto) bypass its built-in protections on sensitive workspace paths (`.env`, `.git`, …) — seen in `agy changelog` output during investigation; this job ran accept-edits. The protection targets the `.git` path segment, not file-vs-folder.

csa itself was correct and generated no allow rule: `_write_settings` (`src/cli_subagents/runtimes/antigravity.py:1017-1041` pre-fix) → `gated_settings` (`src/cli_subagents/agy_review/install.py:61-66` pre-fix) only forced `toolPermission=request-review` and copied user settings verbatim — no `permissions.allow`. csa's own rules also treat `.git` as write-protected only (`paths.py:205`) and secret only for `.git/config` reads (`paths.py:189-191`); reading the `.git` pointer file is legitimate (`paths.py:256` even discovers relocated gitdirs from such files). So a headless native denial aborted the whole run empty.

Item 5 answer (not built): agy has no flag to soft-deny one native permission denial and continue. Soft deny exists only through the hook (`deny` verdict returns its reason and the run continues). `--dangerously-skip-permissions` is all-or-nothing and stays full-access-only (`antigravity.py`).

## Fix (`b1b8332`)

- `src/cli_subagents/agy_review/install.py:61` `_read_allow_rules`: per job folder, `read_file(<folder>)` + exact `read_file(<folder>/.git)`. Roots keep their slash (`read_file(C:/)`, `read_file(C:/.git)`; `:77-86`).
- `install.py:93` `gated_settings(user_settings, read_folders=())`: preserves user `permissions.allow`/`deny`, dedupes, adds reads only. Malformed user `permissions` (non-dict, or dict with non-list `allow`) is preserved verbatim and gets no new rules (`:100-113`).
- `src/cli_subagents/runtimes/antigravity.py:920-921`: per-job attempts pass `[spec.cwd, *spec.add_dirs]`; the account-sync/shared-setup path passes none and rebuilds from user settings each prepare (no accumulation).
- Tests: `tests/test_agy_review.py:1367,1407,1414,1421` (job folders, roots, paren skip, malformed permissions), `tests/test_agy_gate.py:194` (generated settings for read/edit/full via a fake agy home + fake command, no live binary).
- `CHANGELOG.md` under `## Unreleased` (one entry, incl. the parenthesis limit below).

Deliberately not changed: `adapters/antigravity/settings_guard.py` (its headless path already writes a workspace rule; different trust model, no reported failure). No `--dangerously-skip-permissions` added anywhere; no write/command/network rules added; no `.env`/`.git/config`/credential rules added.

## Known limits (decisions to confirm)

1. **Folder-prefix rule**: `read_file(<folder>)` covers all reads inside the job folders headless, per the brief. Residual risk, untested live: if agy ever skips the review hook on an allow match, in-workspace secrets could bypass the gate's soft deny. The research note (`docs/research/antigravity-auto-review.md`) says the hook runs on every tool call; the exact `read_file(<folder>/.git)` rule alone would avoid this risk but would not meet the folder-reads goal. Manager's post-merge smoke test should include a `.env` read attempt.
2. **Parenthesis paths**: a folder path containing `(` or `)` gets no rule (agy's syntax cannot express it; the adapter refuses `)` too, `settings_guard.py:105`). Documented loudly at `install.py:69-72` and in the CHANGELOG. Such a cwd can still hit the original abort.
3. **Concurrent same-account jobs** share `antigravity-cli/settings.json`; a second job's prepare can overwrite the first job's folder rules mid-run (gate still scopes reads per job). Pre-existing storage pattern; per-job content makes it newly visible. Not restructured in this fix.
4. Nit (reviewer-2): an empty/`'.'` folder would yield `read_file(.)` — unreachable via validated `JobSpec` absolute dirs.

## Before / after (commands run 2026-12-10, owner's Windows 11 PC)

Root module form: `PYTHONPATH=src python -m unittest discover -s tests -t tests -p "<module>.py"` (one module at a time; full suite not run — RAM).

Before (unpatched code, new tests only):

- Builder RED: `test_gated_settings_read_allow_for_job_folders` → `TypeError: gated_settings() takes 1 positional argument but 2 were given`; `test_generated_settings_allow_reads_in_job_folders` → `FAILED (errors=3)`, `KeyError: 'permissions'` (read/edit/full).
- Investigator baseline: `test_agy_gate.py` pre-change → `Ran 21 tests OK`.
- Fix-round RED (root + malformed defects): `Ran 5 tests FAILED (failures=6)` — `read_file(C:)`, `read_file(//.git)`, malformed permissions replaced.

After (fix commit `b1b8332`):

- Builder: `test_agy_gate.py` → `Ran 22 tests in 19.864s OK`; `test_agy_review.py` → `Ran 129 tests in 11.937s OK`; spot-check one `test_antigravity.py` account-sync test → `Ran 1 test OK`.
- Reviewer 1 (fresh scratch, stash-RED reproduced): gate `Ran 22 OK`, review `Ran 126 OK` (before fix round).
- Reviewer 2 (fresh scratch after fix round): gate `Ran 22 OK`, review `Ran 129 OK`; RED vs HEAD reproduced (old signature absent); probes for roots, parens, malformed `permissions`, UNC folder, deny preservation all matched the claims above.

No live agy model run was made (per brief; manager smoke-tests after merging). `agy --help`, `agy --version` (1.5.27) and `agy changelog` were run read-only during investigation.

Loop workers: Muse Ember 1.1 free via OpenRouter (`meta/muse-ember-1.1:free`, account `ember`) — Investigator `20261210-020012-932ad3`→`20261210-020143-9d57bc`, Builder `20261210-020352-c867f1`→`20261210-020518-ac183c`→fix round `20261210-021558-2aa5ee`, Reviewers `20261210-020901-c818e1`→`20261210-021036-52d051` (PASS) and `20261210-021842-8b78c8` (PASS). Cost: free model; csa's Claude-priced estimate for the Investigator was $0.81 (OpenRouter bills nothing for the free model).

## Narrowed after review (manager, 2026-12-10)

The first version also allowed `read_file(<folder>)` for each job folder. Only the `.git` entry is blocked, and
ordinary workspace reads already worked, while a folder-wide allow could let agy skip the gate for `.env` and other
secrets in the workspace (untested live either way). Now only the exact `read_file(<folder>/.git)` rule is added; a test
asserts the folder itself gets no rule. `test_agy_gate`, `test_agy_review`, `test_antigravity`: OK after the change.
