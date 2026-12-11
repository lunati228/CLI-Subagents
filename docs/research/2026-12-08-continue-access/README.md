# Continue a job with other access, folder or extra folders (2026-12-08)

Branch `continue-access`, from main f101a0a (csa 0.2.70). Code: commits 29309bc (Codex resume folder) and 1e12344 (the switch); tests ran on 1e12344. Machine: a Windows 11 PC, Python 3.12.10.
Date: 2026-12-08. No real job ran and no model was called; the CLI checks below ran without a login.

## Incident

A manager session ran four Codex Sol 6.2 xhigh jobs read-only to map areas of a repo (phase 1), then continued
them with `csa message <job>` for phase 2: edits, each in its own worktree. The continuations kept phase 1's
`access=read` and the main checkout as their folder, so they couldn't write. One asked after two minutes; the
manager cancelled all four and started fresh jobs, losing their context and the prompt cache.

## Cause

1. `continue_job` in `src/cli_subagents/tools.py` (lines 486-512 at f101a0a) built the continuation from the old
   job's spec: `access=spec.access`, `cwd=spec.cwd`, `add_dirs=spec.add_dirs` (lines 505-509). Neither
   `csa message` nor `subagent_message` had a way to change them. `csa run --resume-job` takes `--access`,
   `--cwd` and `--add-dir`, but only for a stopped job, and the relay option `resume=JOB` refuses them.
2. Codex only: `CodexRuntime.launch` (`src/cli_subagents/runtimes/codex.py` line 873 at f101a0a) passed no `-C`
   on `codex exec resume`. Codex then keeps the thread's saved folder, whatever the process cwd is (see below),
   so even a continuation with a new `cwd` in its spec would have worked in the old folder.

## What each runtime does on a switch

Checked against each CLI's own docs, `--help` or source.

| Runtime | Access on resume | Folder on resume | Extra folders on resume | csa now |
|---|---|---|---|---|
| Codex (codex-cli 0.172.0) | `-c sandbox_mode=...` counts as an explicit choice and replaces the thread's saved sandbox | kept from the thread unless `exec -C DIR` is given; `-C` must come before `resume` | restored from the thread unless explicit writable roots are given | passes `-C <cwd>` before `resume`; for `edit` also `-c sandbox_workspace_write.writable_roots=[...]` |
| Claude Code (2.1.332) | `claude -p --resume` starts in the mode a new `-p` run would; `--permission-mode` applies | `--resume <id>` searches the current project, then every other project (since 2.1.223) | `--add-dir`, `--allowedTools`, `--disallowedTools`, `--settings` are not restored and must be passed again | already rebuilds all of these from the spec on every launch; no copy of the transcript (a copy would make the cross-project lookup ambiguous) |
| Antigravity (agy) | `--mode`, `--dangerously-skip-permissions`, `--sandbox`, `--add-dir` are per invocation; the review gate's context is written per job | not documented; each conversation stores `workspace_uris` and `project_id` | per invocation | access and extra folders switch; a folder change is refused until checked |
| OpenCode (v2.4.2) | `--auto`, the worker agent and csa's permission plugin are per invocation | `run -s <id>` resolves the session's saved folder, not the caller's | permission rules and the gate's workspaces are per invocation | access and extra folders switch; a folder change is refused |

Sources:

- Codex: `codex exec resume --help` (local 0.172.0) lists no `-C`, `-s` or `--add-dir`; `codex exec --help` lists them.
  Source at tag `rust-v0.172.0` (commit fc3036d), `codex-rs/exec/src/cli.rs` 186-192: only `model`,
  `dangerously_bypass_approvals_and_sandbox`, `bypass_hook_trust` and `worktree` are global, so the others belong to
  `exec`. `codex-rs/exec/src/lib.rs` `thread_resume_params_from_config` (around line 1664): the resume request
  carries `cwd` only when `overrides.cwd.is_some()` (an explicit `-C`) or explicit writable roots were given, and
  sets the sandbox only when `sandbox_mode` was chosen explicitly (`-s` or `-c`). Line 1155: "Resume already
  chose the cwd and environments, including any explicit -C." `codex-rs/app-server/src/request_processors/thread_processor.rs`
  around 4331-4380: without explicit `runtimeWorkspaceRoots`, a resumed thread restores its saved roots, with
  the old cwd swapped for the new one, so dropped extra folders would stay. Same code on main at a35a6bc (2026-12-08).
- Codex, run locally with an empty temporary `CODEX_HOME` (no login, no model call):
  `codex exec -C <B> --add-dir <A> -s read-only resume <uuid> --json ... -` parses and stops at "No prompt provided
  via stdin"; `codex exec resume <uuid> -C x` fails with "unexpected argument '-C' found".
  `codex exec -C <B> resume <uuid> ... -c sandbox_mode=workspace-write -c sandbox_workspace_write.writable_roots=["<A>"]`
  gets as far as "thread/resume failed: no rollout found", while `writable_roots=notalist` fails at config load
  ("expected a sequence"), so the array value is read as one.
- Claude Code: <https://code.claude.com/docs/en/sessions.md> ("Resume by session ID or name": lookup order, a
  duplicate copy makes it report not-found; "Permission mode on resume": `claude -p --resume` starts in the mode
  a new `-p` run would; "Flags to pass again when you resume": `--add-dir`, `--settings`, `--allowedTools`,
  `--disallowedTools`, `--mcp-config`, `--plugin-dir`). <https://code.claude.com/docs/en/agent-sdk/sessions>
  ("You can resume from any working directory ... Before v2.1.223, the lookup was scoped to the current project
  directory"). Accessed 2026-12-08. The local 2.1.332 bundle passes the loaded file's path as the transcript path
  of the resumed run (`transcriptPath: ... re.fullPath`), so it most likely keeps writing the same file; this is
  an inference from minified code.
- Antigravity: `agy --help` (local) lists `--conversation`, `--mode (accept-edits, auto, plan)`, `--add-dir`,
  `--sandbox`, `--dangerously-skip-permissions`, `--project` and says nothing about the folder of a resumed
  conversation. Read-only look at the schema of `~/.gemini/antigravity-cli/conversation_summaries.db`:
  `conversation_summaries` has `workspace_uris` and `project_id` columns.
- OpenCode: `opencode run --help` (local v2.4.2): `--session, -s` "Session ID to continue, or to create if it does
  not exist". Source at tag v2.4.2 (commit fc31a48), `packages/cli/src/session-target.ts`, `resolveSessionTarget`:
  an explicit session is found with `session.get`, then `resolveLocation(..., { directory: selected.location.directory })`,
  so the session's own folder wins. MIT license; nothing copied.
- Sandbox: csa's Windows command sandbox (`wxc-exec`/MXC) applies only to OpenCode `edit` jobs
  (`sandbox.applies`), and its grants are built from `spec.cwd` and `spec.add_dirs` at each launch
  (`OpenCodeRuntime._plugin`, `command_policy([spec.cwd, *spec.add_dirs])`), so a continuation's grants follow its
  new values. Codex's own sandbox follows `-C` and the writable roots above.

## The pause

csa has no pause of its own. The safest stop it already has is the cancel path: `jobs.cancel` writes the
`cancel` marker, the runner kills the worker tree at its next check (within about half a second), records the
session id in its final status and closes the inbox; after 15 seconds without a reaction it stops the tree
itself. The session id is also saved while the worker runs (runner heartbeat), so `resume_point` finds it. The
switch checks the new values first (access, folders, parent cap, runtime folder rule), then refuses a running
job with no session yet, and only then cancels. The old job's status message says
`paused to continue as job <new> with ...`, its result is claimed so the wake-up hook stays quiet, and the
continuation links to it with `continues` / `continued-by.json` as any continuation does.

## Safety rules kept

- The new values go through the same checks as a new job (`jobs._checked_access`, shared by `create_job` and the
  new `jobs.check_access`): access level, existing absolute folder that is not a drive root or the home folder,
  existing extra folders, and for a helper: never above its parent's access and never outside its parent's
  folders. `full` has no gate beyond these today (the docs say it is for an explicit user request); the switch
  keeps exactly that.
- Explicit-only accounts, account pins, limits and overrides: unchanged, because the continuation still goes
  through `create_job` with `resume_job`.
- Antigravity workers get the note as `[note] ...` (the existing `neutral_text`), not `[csa] ...`.

## Tests

Fake CLIs only (`tests/fake_codex.py`, the runtimes' `launch` with temp homes). New module
`tests/test_continue_access.py` (23 tests): new access/folder/extra folders on a stopped job, the note, down
switches, dropping extra folders, unchanged values, bad folder, `reply_to` combination, OpenCode and Antigravity
folder refusal, neutral note, running job paused then continued (real runner with the fake Codex), running job
without a session refused and left running, refusals before the pause, parent cap and `full`, helper outside
its parent's folders, `csa message` options, `peek` and `jobs --json` showing the new access, MCP schema, help
text, and each runtime's resumed argv. `tests/test_codex.py::test_resume_uses_config_overrides` now expects `-C`
before `resume` instead of no `-C`.

Commands, from the worktree root, one module at a time:
`PYTHONPATH=src python -m unittest discover -s tests -t tests -p "<module>.py"`

Before the fix (new module only): `Ran 23 tests` `FAILED (failures=1, errors=22)`. The Claude, Antigravity and
OpenCode argv tests passed already, because those runtimes rebuild access and folders from the spec on every
launch. The 22 errors were the missing `access`/`cwd`/`add_dirs` arguments and Codex's missing `-C`; the one
failure was the missing `csa message --access` help.

After the fix:

| Module | Result |
|---|---|
| test_continue_access | Ran 23, OK |
| test_messages | Ran 7, OK |
| test_always_resume | Ran 15, OK |
| test_codex | Ran 15, OK (skipped=1) |
| test_codex_sandbox | Ran 12, OK |
| test_core | Ran 29, OK |
| test_override | Ran 23, OK |
| test_startup_imports | Ran 2, OK |
| test_job_visibility | Ran 6, OK |
| test_nested_worktrees | Ran 12, OK |
| test_resume_alive | Ran 2, OK |
| test_opencode | Ran 44, OK |
| test_antigravity | Ran 30, OK |
| test_lifecycle | Ran 39, OK |
| test_watch_peek | Ran 22, OK |
| test_relay_neutral | Ran 10, OK |
| test_opencode_docs | Ran 2, OK |

The full suite was not run here (the manager runs it). No speed was measured.

## Open points

- Antigravity folder change: refused, not proven impossible. Checking it needs one real agy job.
- Claude Code before 2.1.223 can't find a session from another folder; such a continuation fails with
  "No conversation found" and can be continued again in the old folder.
- With `[sandbox.claude]` main-session containment turned on for a Claude worker, a resumed session keeps the
  PowerShell roots of its first folder by design, so commands in a new folder are refused (fails closed).
- On a Codex `edit` continuation the job's extra folders replace any `writable_roots` from the user's own
  `config.toml` for that run.
