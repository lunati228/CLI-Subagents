# Continue a stopped job on another account (2026-12-12)

Base commit 09fabe0 (Release 0.2.81); after commit e166620 (U3 docs-only on top of the measured code in 3960d8f). Machine: Windows 11, this PC. Python 3.12.10.
Date: 2026-12-12. Cost: $0, fakes only; no real job ran and no model was called.

Command (from the repository root):

```
python docs/research/2026-12-12-resume-other-account/measure.py
```

U1 (5ff92e6) let a stopped job continue on a named account with its conversation kept, and U2 (3960d8f)
sent limit failover only to enabled worker accounts. This note is the before/after proof for those two
changes, plus the doc and help text that now says the same thing (U3). The script
`measure.py` next to this file is the measurement: it seeds fake job records in a temporary
`CLI_SUBAGENTS_HOME`, never touching the real one. For the before side it runs a scratch worktree of
09fabe0 at `C:/GitHub/Personal/.worktrees/CLI-Subagents-resume-account-u3-before` (override with
`--before`); for the after side it uses this repository's `src`. One run is enough; timings and job
IDs differ per run, the account names, refusals and byte counts do not.

## Before (09fabe0) and after (e166620; U3 docs-only, measured code 3960d8f)

Verbatim output of one run:

```
Named-account continuation: before/after with fakes only (no model calls).
Before commit: 09fabe0 (C:\GitHub\Personal\.worktrees\CLI-Subagents-resume-account-u3-before)
After commit: e166620 (C:\GitHub\Personal\.worktrees\CLI-Subagents-resume-account)
Machine: Windows 11, this PC
Date: 2026-12-12
Cost: $0 (fake job records in temporary homes only)

## Before
$ PYTHONPATH=C:\GitHub\Personal\.worktrees\CLI-Subagents-resume-account-u3-before\src python.exe <temp>/worker.py before <temp-root>
origin job: 20261212-172413-bf9597
resume point: ('measure-session-1', 'explicit1')
named-account continuation refused: Resuming explicit-only account 'explicit1' requires account='explicit1'
refusal seconds: 0.0061
csa message --account exit code: 2
csa message --account stderr (verbatim):
usage: csa [-h] [--version] [--home CSA_HOME]
           {rules,context,mcp,accounts,setup,update,doctor,run,start,follow,status,result,cancel,pause,resume,wait,message,watch,peek,jobs,usage,launch,hook,_runner}
           ...
csa: error: unrecognized arguments: --account other
RESULT_JSON {"mode": "before", "origin": "20261212-172413-bf9597", "exit_code": 2}
worker exit code: 0

## After
$ PYTHONPATH=C:\GitHub\Personal\.worktrees\CLI-Subagents-resume-account\src python.exe <temp>/worker.py after <temp-root>
origin job: 20261212-172414-8791db
continuation job: 20261212-172414-094590
continuation account: other
continuation resume_account: explicit1
continuation resume_session: measure-session-1
resume create seconds: 0.0261
csa message --account exit code: 0
csa message account: other
csa message resume_account: explicit1
csa message changed: {'account': 'other'}
csa message seconds: 0.0531
transfer ok: True
transcript bytes seeded: 65536
transcript bytes copied: 65536
transcript copy intact: True
transfer seconds: 0.0098
fresh-start prompt bytes (same task text): 12
task text: map the area
RESULT_JSON {"mode": "after", "origin": "20261212-172414-8791db", "continuation": "20261212-172414-094590", "account": "other", "resume_account": "explicit1", "resume_session": "measure-session-1", "resume_create_seconds": 0.0261, "cli_message_account": "other", "cli_message_resume_account": "explicit1", "message_seconds": 0.0531, "transfer_ok": true, "seeded_bytes": 65536, "copied_bytes": 65536, "copy_intact": true, "transfer_seconds": 0.0098, "fresh_prompt_bytes": 12}
worker exit code: 0
```

Before: continuing a job that started on the explicit-only account `explicit1` while naming another
account was refused outright, and `csa message` had no `--account` at all (argparse exit 2). After: the
same fake origin continues on `other` with `resume_account` still `explicit1` and the same session, and
`csa message --account other` on a stopped fake job exits 0 with `changed: {'account': 'other'}`.

## Continuation against a fresh start (fakes)

The after side also times the transfer path and counts bytes, all with fakes:

- A seeded Claude transcript of 65536 bytes in the origin account's folder was copied to the named
  account by `transfer_session`: 65536 bytes copied, byte-for-byte intact, in 0.0098 s. That copy is
  what lets the resumed worker pick up the full conversation instead of re-reading the work.
- Creating the continuation record (`create_job` with `resume_job` and `account`) took 0.0261 s;
  `csa message --account` end to end took 0.0531 s. Both are local record writes in a temp home; a
  runner was patched out, so no worker process and no model call is in these numbers.
- A fresh start for the same task text (`map the area`) would send 12 prompt bytes and none of the
  history: the conversation so far exists only as the copied transcript. The continuation therefore
  spends a copy (65536 bytes here, whatever the real transcript weighs) instead of re-sending or
  re-deriving that history as prompt text, and keeps the worker's context intact.

These are fake-setup numbers only: they say the record-and-copy path is fast and byte-exact locally.
They say nothing about a real CLI resuming across accounts, which the fake CLIs in the test suite
cover instead (`tests/test_continue_access.py`, `tests/test_same_account.py`, `tests/test_core.py`).

## Docs and help (U3)

The text now matches the code. `skills/cli-subagents/SKILL.md` (continuing and switching a stopped job,
limits, outcomes) and `docs/configuration.md`, `docs/design.md`, `docs/gemini.md` say: a stopped job can
continue on a named other account with its conversation kept (Claude and Antigravity transfer the
session; the other runtimes stay on the owner account and the continuation says so); onto an
explicit-only account requires naming it, and an explicit-only origin moves when another account is
named; a continuation onto the caller's own account is allowed while fresh starts there stay refused;
limit failover goes only to another enabled worker account (never explicit-only, never the caller's),
and with failover off the job stops with its final message naming
`csa message <job> --account <name>`. `csa message --help` and `csa resume --help` already carried the
`--account` wording from U1, so `src/cli_subagents/cli.py` needed no text change for U3.
