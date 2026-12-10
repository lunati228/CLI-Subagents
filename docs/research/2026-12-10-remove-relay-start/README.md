# Remove relay-start modes (X-4, 2026-12-10)

Owner approved 2026-12-10. Relay-start modes and the dead code serving only them are removed;
the manager runs every job itself (`csa run --watch`, `csa watch`, `csa message --watch`, MCP tools).

## What was removed, per commit area

Code (landed before this docs unit):

- `6f214ed` — cli, hooks, setup: `csa run --relay` / `--relay-file`, `csa relay-path`
  (`cmd_relay_path`), relay-prompt parsing (`_relay_prompt`, `_RELAY_KEYS`), `relay_input.py`
  deleted, the plugin's `relay-write` hook (`hooks.py`, `hooks/hooks.json`), and setup's relay
  inbox allow-rule. Deleted tests: `test_relay_input.py`, `test_relay_shells.py`.
- `6a4a2de` — follow, identity, config, constants: the `--window` relay framing in `follow.py`,
  `identity.py` relay identity machinery, the `[relay] worker_text` setting (`config.py`:
  `relay_worker_text`, `_relay_from`, `RELAY_WORKER_TEXT`, dump support), and `DEFAULT_WINDOW`
  (`constants.py`). Deleted tests: `test_follow_window.py`, `test_relay_framing.py`,
  `test_relay_messages.py`, `test_relay_neutral.py`, `test_relay_reask.py`; `test_follow.py`
  gained window-less framing/security cases ported from them.

Docs/comments (this unit): stale relay passages in `docs/claude-code.md`, `docs/configuration.md`
(including the deleted "Follow windows" and "Relay worker text" sections), `docs/delegation.md`,
`docs/gemini.md`, `docs/hosts.md`, `AGENTS.md`; comment-only rewording in `messages.py`,
`runner.py`, `runtimes/base.py`, `runtimes/claude.py`, `runtimes/antigravity.py`; one
`## Unreleased` CHANGELOG line. `README.md` had no relay-start passages.

## Grep evidence (no live caller)

After this unit, in the worktree:

- `rg -n -- "--relay|relay-file|relay-path|DEFAULT_WINDOW" src tests docs/*.md README.md AGENTS.md`
  → no matches (exit 1).
- `rg -n "worker_text" src` → no matches; the setting has no reader left.
- `rg -n "status_text" src tests` → definition at `src/cli_subagents/follow.py:108` and its
  comment at `:49` only; every caller is in `tests/test_think_aloud.py`. (Gate-fix round:
  `status_text`, `STATUS_MESSAGE_CHARS` and `_FILLER` deleted from `follow.py`, and the three
  `status_text` tests from `test_think_aloud.py`; `thinks_aloud` tests unchanged.)

Measurement (same glob both runs:
`rg -i relay src tests hooks docs skills AGENTS.md README.md CHANGELOG.md adapters --glob '!docs/research/**' --glob '!docs/evidence/**'`):
before this unit 24 files / 57 lines; after 16 files / 37 lines. The 21 removed lines are the
target docs/comments above; the CHANGELOG Unreleased line adds 1 back. (There is no top-level
`templates/` dir; templates live under `src/cli_subagents/templates/`.)

## Keep-list (remaining relay mentions, with reasons)

- `CHANGELOG.md` history entries (pre-Unreleased): record of past releases; untouched. The new
  Unreleased line names the removed options on purpose.
- `docs/research/**`, `docs/evidence/**`: history and proof records; untouched.
- `docs/claude-code.md:74`, `skills/cli-subagents/SKILL.md:14` — "no relay in between": the live
  manager-runs-it-itself statement.
- `cli-subagents-relays` plugin folder name: `src/cli_subagents/setup.py` (`ANTIGRAVITY_RELAYS`,
  retired-viewer cleanup), `src/cli_subagents/templates/antigravity-plugin/plugin.json`,
  `docs/gemini.md:20`, `docs/hosts.md:76`, `skills/cli-subagents/hosts/antigravity.md:20`.
  Earlier installs used that folder name, so setup keeps it.
- `tests/csa-panel-data.test.ts` — generic Agents-pane fixture with `agentId: 'relay'`; not a
  relay-start reference.
- Other test mentions (`test_setup.py`, `test_antigravity_agents.py`, `test_codex_agents.py`,
  `test_always_resume.py`, `test_follow.py`, `test_override.py`, `test_watch_peek.py`): retired
  viewer/relay fixtures, comments about the deleted relay tests, a `relay_file=None` namespace
  stub, and the `test_schema_and_all_relays_document_user_authorization` name.

## Test counts from the code units (after removal)

- cli unit: `test_always_resume` 13, `test_setup` 56, `test_exit_codes` 20,
  `test_claude_command_sandbox` 24, `test_antigravity_transfer` 35.
- follow unit: `test_follow` 42, `test_watch_peek` 25, `test_live_feed` 26,
  `test_think_aloud` 7, `test_identity` 3.

## Ship-gate fix round (2026-12-10)

Two phase reviewers: one PASS with low defects, one FAIL on dead code left behind. Fixes:

- Dead identity chain removed from `identity.py`: `worker_identity`, `Worker`,
  `_account_home`, `SOURCES`, `transcript_model`, `opencode_settings`, `display_model`
  (and `_CLAUDE_MODEL`). Grep evidence before deleting, across `src/`, `tests/`,
  `adapters/`, `src/cli_subagents/templates/`: `worker_identity` had no caller outside
  `identity.py` (its only caller was the removed follow relay framing);
  `transcript_model`/`opencode_settings` were called only inside `worker_identity`;
  `display_model` was test-only. Kept, with live callers: `WorkerRecord` (`peek.py`),
  `clean` (`follow.py`, `live.py`, `peek.py`, `job_cost.py`), `rollout_settings`
  (`job_cost.py:240`). `tests/test_identity.py` keeps the `WorkerRecord` and `clean`
  tests; the `display_model`/`opencode_settings` tests went with their symbols.
  After: `rg "worker_identity|transcript_model|opencode_settings|display_model|status_text" src tests adapters src/cli_subagents/templates`
  → no matches.
- `status_text` deleted (see grep evidence above).
- Coverage port: `ModelNameTests` (`model_name` friendly names, `test_summary` counts)
  ported verbatim from `test_relay_neutral.py` at `4cc7013` into `tests/test_follow.py`;
  both functions are live (`live.py`, `peek.py`, `watch.py`, `follow.py` Activity).
  No HEAD case was dropped: the ported cases never tested neutral suppression
  (that was the window tests, ported earlier in `6a4a2de`).
- Stale allow rule cleanup: installs from before `6f214ed` still carry
  `Edit(~/.cli-subagents/relay-inbox/**)` in `permissions.allow` of Claude
  `settings.json`. `sync_claude_sandbox_hooks` in `setup.py` now strips
  `Edit(<home>/<...>/relay-inbox/**)` entries via `_without_stale_relay_inbox_rule`
  in the same settings merge (other rules preserved, backup kept);
  `tests/test_setup.py::test_stale_relay_inbox_allow_rule_is_removed_and_other_rules_kept`
  covers it. `relay-inbox` in `src/` now occurs only in that removal code.
- Gate-fix test runs (this worktree, `cd tests && PYTHONPATH=../src python -m unittest <module>`):
  `test_identity` 2 OK, `test_think_aloud` 4 OK, `test_setup` 57 OK, `test_follow` 44 OK,
  `test_watch_peek` 25 OK, `test_live_feed` 26 OK.

## Known losses accepted

- `status_text` (`follow.py`) had no production caller after the relay removal and is
  now deleted outright (gate-fix round above), tests included.
- The `[relay] worker_text` config setting and relay-prompt option lines (`model=`, `resume=`,
  `window=`, …) are gone; managers pass CLI flags or MCP fields instead.

## Pending

- Full suite run by the manager at the end of X-4.
- This unit's checks: `py_compile` on the five comment-edited files (pass);
  `tests/test_opencode_docs.py` (2 passed, 31 subtests — it reads `docs/hosts.md` and
  `docs/configuration.md`); `test_override.py::test_schema_and_all_relays_document_user_authorization`
  fails in `setUp` at `tests/helpers.py:63` (`usage_view` has no attribute `refresh_claude` in
  this environment's import) — untouched by this unit's diff, pre-existing here.
