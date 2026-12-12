# A session lists only its own jobs (2026-12-12)

A session working beside many others could not tell which csa jobs were its own:
`csa jobs` and `subagent_list` listed every session's jobs, so it had to read task
names and start times to guess, and one session gave up on cancelling its own
OpenCode jobs because "other sessions' OpenCode jobs share the same list". csa did
record Claude Code's session id on each job, but that id changes when the desktop
app restarts or a conversation is rewound (this session's changed twice on
2026-12-12), and only `csa jobs --json --session <id>` filtered by it.

Now each top-level job records `owner_session`: the desktop app's session id
(`CLAUDE_CODE_HOST_SESSION_ID`, which stayed the same for this session from
2026-11-26 on, through restarts, rewinds and compactions), else Claude Code's
session id, else Codex's thread id (`CODEX_THREAD_ID`). Helpers carry none and
belong to their root job's owner. A continuation started without those variables
(the pane's `csa resume`) keeps the previous owner. `csa jobs` and `subagent_list`
list the caller's jobs and their helpers by default; `--all-sessions`
(`all_sessions: true`) lists everyone's. Workers keep their existing scope (their
own helpers). Jobs from before this change match on Claude Code's current session id.

## Measurement

`measure.py` (this folder), fakes only: a temporary `CLI_SUBAGENTS_HOME` from the
test fixture, finished job records, no runner and no model, $0. It seeds 50
sessions with 10 jobs each, then lists as session 0 after an app restart (same
desktop id, new Claude Code id): `csa jobs --limit 1000` and `subagent_list` with
limit 100.

- Before: commit `950fa41` (0.2.84), exported with `git archive`.
- After: this change, on top of `950fa41`.
- Machine: Windows 11 (10.0.26300), Python 3.12.10. Date: 2026-12-12.

```text
python measure.py <before>/src <before>/tests 50 10
python measure.py src tests 50 10
```

Two runs each, interleaved:

```text
== before (950fa41)
sessions=50 jobs=500 own=10
csa jobs: rows=500 own_rows=10 bytes=35000 seconds=17.434
subagent_list(limit=100): rows=100 own_rows=0 bytes=34283 seconds=1.399
== after
sessions=50 jobs=500 own=10
csa jobs: rows=10 own_rows=10 bytes=803 seconds=0.725
subagent_list(limit=100): rows=10 own_rows=10 bytes=3528 seconds=0.347
== before (950fa41)
sessions=50 jobs=500 own=10
csa jobs: rows=500 own_rows=10 bytes=35000 seconds=14.623
subagent_list(limit=100): rows=100 own_rows=0 bytes=34282 seconds=0.644
== after
sessions=50 jobs=500 own=10
csa jobs: rows=10 own_rows=10 bytes=803 seconds=0.245
subagent_list(limit=100): rows=10 own_rows=10 bytes=3525 seconds=0.141
```

Before, the session read 500 rows (35 KB) to find its 10 jobs in `csa jobs`, and
`subagent_list` returned 100 rows with none of them, because its jobs were older
than the newest 100. After, both return exactly its 10 jobs (0.8 KB and 3.5 KB).
The listing also got faster (15-17 s to 0.25-0.7 s for `csa jobs`), since only the
session's own folders are opened; the session index supplies the owners.

Behaviour is covered by `tests/test_own_jobs.py`: the owner survives a new Claude
Code session id, helpers follow their root job, workers have no owner, Codex uses
its thread id, pre-owner jobs match on the current session id, continuations keep
the owner, an index written before owners still reads, and the CLI and MCP opt-outs.
