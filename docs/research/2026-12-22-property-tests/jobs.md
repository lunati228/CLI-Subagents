# Property tests: job records, runner, messages, caps

Scope, set by the owner on 2026-12-22: lost work or messages, failures reported as success, jobs that block others or
can't be resumed, damaged records, and exceeded caps. The rest of the list of past fixes was left out on purpose.

## Properties

Every one was seen red by putting the named defect back, one at a time, and restoring it.

| Property | Past fixes it covers | Defects put back |
|---|---|---|
| `test_props_messages.py::test_a_follow_up_is_read_once_or_reported_never_lost_or_changed` | 22e12da, c69a025, 071d3c2 (CORE-6), 7ebfabf (CORE-20, CORE-21) | JSONL read with `splitlines()`; text stripped; the hook's hint counted as read; a failed start not returning its messages |
| `test_props_messages.py::test_a_broken_line_never_hides_or_blocks_the_messages_around_it` | c34d414, CORE-20 | red on the old code (bugs 1 and 2) |
| `test_props_jobs.py::test_a_damaged_job_never_blocks_others_and_keeps_its_conversation` | c34d414, 1e8a85d, 7dd8c74 (CORE-32), f268779 (CORE-11) | a torn status raises; the event log not searched for the session; red on the old code (bug 5) |
| `test_props_jobs.py::test_continuing_any_job_of_a_chain_continues_its_newest_conversation` | 41d4c31 (CORE-4), a5f39fa, f268779 (CORE-12) | chain not followed; never-started sessions accepted; red on the old code (bug 4) |
| `test_props_jobs.py::test_leases_hold_every_cap_and_never_refuse_a_free_slot` | 0c0d96d, 19c42d0, 9bb0566 | an orphaned worker frees its slot; override jobs not counted; the global cap skipped |
| `test_props_jobs.py::test_starts_are_refused_exactly_when_a_cap_is_full` | 408dc34, be446bf, c34d414 | a dead runner still counts; a continuation refused at a cap; a torn status raises |
| `test_props_runs.py::test_the_outcome_is_what_the_cli_reported_not_what_the_worker_wrote` | 3e9df4e, f30e3a5 (RT-25, RT-26), 7dc05d4 (L3) | exit code ignored (Claude, Codex, Antigravity); OpenCode errors ignored; `errors[]` ignored; storage errors read as a quota; L3 order; red on the old code (bug 6) |
| `test_props_runs.py::test_every_worker_knows_the_whole_task_and_the_job_ends_as_its_last_attempt` | a832269, 071d3c2 (CORE-6), c69a025, a6c621b (CORE-10), 9b95c95, 408dc34 | follow-ups dropped from the task; no note on unread messages; pending messages not returned; a pinned job fails over; a pause recorded as done; red on the old code (bug 3) |

## New bugs found and fixed

1. A message written after a line that was cut short (a full disk) was glued to it, and both were lost.
   Case: `{"id": "abc` without a line end, then a follow-up. `messages._write_line` now starts a new line.
2. A log line without a usable id (`{"id": ["x"]}`, `{"text": "no id"}`) made every later read of the channel fail.
   Such lines are now skipped.
3. Half an emoji in a worker's text (JSON `"\ud83d"`) could not be written as UTF-8. The status write raised and ended a
   healthy job as an error, and a message or a result with it could not be stored. It is now stored as `?`.
4. With an unreadable `continued-by.json` (empty, cut, zeros), resuming an old job started a second turn on a
   conversation that a newer job had already continued. The chain now falls back to the jobs' own `continues`.
5. A `spec.json`, `inbox-closed.json` or `continued-by.json` holding JSON that isn't an object (`"text"`, `[1]`) crashed
   the resume lookup. It now reads as empty.
6. Codex: `turn.failed` with the error as plain text was dropped, so a run that had completed a turn and exited 0 counted
   as a success.

## Left open

OpenCode sends no final event, so exit code 0 without an error counts as a success even if the last step asked for more
tool calls. Changing that needs a decision, so the outcome property leaves the case out.

## Run

`PYTHONPATH="src;tests" python -m unittest test_props_messages test_props_jobs test_props_runs`
