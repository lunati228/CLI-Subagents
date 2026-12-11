# OpenCode jobs could not run any shell command

Date: 2026-12-10. Machine: a Windows 11 PC. OpenCode v2.4.2, csa 0.2.72 (97bca19).

## Symptom

Every shell command in a sandboxed OpenCode job (read or edit access) failed with "non-interactive run cannot ask
the user for permission, so the request was rejected", even after csa's gate approved it. Job
`20261210-015447-283fb2`: `review.jsonl` has `approve run_command echo hi`; `stderr-1.log` has
`permission requested: external_directory (C:/Users/me/.cli-subagents/jobs/20261210-015447-283fb2/*); auto-rejecting`.

## Cause

The shell hook (`hook_source` in `src/cli_subagents/sandbox/integrations/opencode.py`) parks each invocation in the
job folder with a failing command before it checks anything, so an error can never leave the original runnable. On
approval it swapped in the sandbox launcher's shell and command but left the folder parked. OpenCode 2.4 checks the
invocation's folder after `shell.create.before`; the job folder is outside the project, so it asked for
`external_directory`, and a headless run rejects every ask.

## Fix

`prepare()` marks its answer `"approved": true`; the hook restores the original folder only for such an answer.
`prepare()` already refuses a folder outside the writable workspaces (and UNC paths), and the launcher runs the command
in the request's folder anyway. A refusal also answers with a (failing) shell command, so it keeps the job folder
(`test_rejected_unc_cwd_is_replaced_with_trusted_local_cwd` caught that in the first version of the fix).

## Proof

- New `SandboxShellCwdTests` in `tests/test_opencode_reviewer.py`: fails without the fix (`FAILED (failures=1)`: the
  approved command's folder was the context folder, not the project), passes with it.
- Modules after the fix, one at a time: `test_opencode_reviewer`, `test_command_sandbox` (57), `test_opencode`,
  `test_opencode_integration`, `test_sandbox`: all OK.
- Live, csa run from this branch's source: OpenCode `opencode/muse-ember-1.1-free`, effort max, edit access, job
  `20261210-020535-855492`. `echo hi` → `hi`; `git log --oneline -1` → `97bca19 …`; `python --version` →
  `Python 3.12.10`. Before the fix the same kind of job got every command refused.
