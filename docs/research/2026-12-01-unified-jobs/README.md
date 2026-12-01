# One way to run jobs: heartbeat, peek, direct messages, viewer relays (0.2.58)

Branch `unified-jobs`, built on main at `2698d48` (0.2.57). Measured and checked on 2026-12-01 on a Windows 11
desktop with Python 3.12.10.

## Problem

Until 0.2.57 a Claude Code session started every csa job through a relay agent: a small Haiku agent that loops on
`csa follow --window` and copies the worker's messages. The manager saw the job, answered its questions and
continued it only through that relay. Three problems:

- Relays die. Of 415 relays of DeepSeek jobs since 2026-10-23, 30 did not finish normally: 16 were interrupted,
  5 hit the seat's usage limit, 5 never finished and 4 were refused by Anthropic's classifier
  (`reasoning_extraction`). When a relay dies, the manager no longer knows what its job is doing.
- Relays cost model calls: 46 Haiku requests per hour of DeepSeek work, 14,769 in all (measurement below).
- The manager has to talk to the job through the relay.

Two more problems came in with the same task:

- On 2026-12-01 a PC restart left one job's `status.json` as 1,311 bytes of blank padding. After that every new
  job on a spend-capped account was refused ("Cannot import spend ...; repair the job history") until the file
  was repaired by hand. `fsutil.write_private` wrote a temporary file and renamed it, without flushing it to disk
  first, so NTFS kept the rename without the data.
- Antigravity workers often keep running after a restart of the PC or the Claude app. A manager that resumes such
  a job starts a second turn on a conversation that is still running.

## Design

| Need | Command (Claude Code, any shell) | MCP tool (other hosts) |
|---|---|---|
| Start a job and wait for it | `csa run --watch ... --prompt-file <file>` as one background command | `subagent_start`, `subagent_wait` |
| Wait for a running job again | `csa watch <job>` | `subagent_wait` |
| Look without disturbing it | `csa peek <job>` (`--tools N`, `--no-text`, `--json`) | `subagent_peek` (new) |
| Follow-up, answer, continue a stopped job | `csa message <job> [--reply-to <id>] --watch "<text>"` (or `--text-file`) | `subagent_message` |
| Stop it, read the result | `csa cancel <job>`, `csa result <job>` | `subagent_cancel`, `subagent_result` |
| Show it to the user in the agent list | a viewer relay with the prompt `view=<job>` (high effort and up only) | native viewer agents |

**Heartbeat** (`src/cli_subagents/watch.py`). `csa watch` polls the job's status file and message outbox every
2 seconds and makes no model calls. While the job runs it prints at most one neutral line every `--every`
seconds (default 300, 0 for none), built from tool events with 0.2.57's `Activity` class, never from the
worker's words: `[csa] 12m 5s · DeepSeek: 42 steps, running tests`. It exits when the job finishes, fails or is
cancelled, or when the worker asks a question the manager hasn't been shown, and prints a capped summary: the
status line, the first 1,500 characters of the result (`--result-chars`) with the command for the rest, worker
notes (three, 300 characters each), the question with the exact answer command, or the exact command to continue
a stopped job. It never exits early while the job runs: no deadline unless `--max-wait` is given, and a
transient file error never ends it. A result it prints is claimed like `subagent_result`, so the wake-up hook
stays silent; a question it prints is marked shown, so the next watch doesn't stop on it again. `csa run --watch`
prints `[csa] started job <id>` first and then watches; `csa message --watch` sends, names the job it now
watches (a continuation when the job had stopped) and watches it. `--prompt-file` and `--text-file` keep long
text out of the command line (the Windows Bash tool fails above about 8,000 characters).

Claude Code fits this: a background Bash command in an interactive session (terminal, desktop app, VS Code) has no
time limit, and Claude is told when it exits. In a `-p` run background commands stop after 30 minutes (2 hours at
most), so `--max-wait` exists for those ([tools reference](https://code.claude.com/docs/en/tools-reference),
"Background commands", read 2026-12-01). The Monitor tool was not used: it turns every output line into an event
for the model and its watches end after 30 minutes at most.

**Peek** (`src/cli_subagents/peek.py`). Reads the job's spec, status, event log and message logs, and asks the OS
whether the runner and worker processes still run. It writes nothing, takes no lock, marks nothing delivered and
claims nothing; it doesn't even record a dead runner as lost (it reports `lost` and leaves the recording to
`csa watch` or `csa status`). It shows the state, the runner and worker PIDs with alive or gone, model, account,
elapsed time, the current step, the last N tool calls with a short result (first line, 160 characters), files
the worker edited (from its tool calls, never from `git status`, which can write the index), open questions, the
last worker message (1,500 characters, left out with `--no-text`), the continuation chain with its newest job's
state, the event log's path, and one verdict line: still running (watch or message it, don't resume it), its
worker still alive although the job stopped (don't resume it yet), continued by another job, or stopped
(continue it with `csa message --watch`). `subagent_peek` returns the same data. `subagent_status` keeps its
behaviour (it hands over new messages once), and its description now points to peek.

**Check before resume** (`jobs.py`). csa already refused to resume a job in an active state. It now also refuses
when the job stopped but its worker process is still the same running process (PID and start time both match),
and both refusals say "still running: watch it (`csa watch`) or message it (`csa message`) instead of resuming
it". A running job's follow-up is still queued for it, as before.

**Viewer relays** (`follow.py`, `agents/*.md`, both template folders). `csa follow --view` mirrors a job without
taking part: worker questions and notes are shown once from its own cursor (`outbox-viewed.json`), never marked
delivered and never ending the call, and the result is neither claimed nor printed ("The manager collects the
result"). The twelve relay definitions are now viewers (the Claude Code ones about 4,500 characters instead of 7,400): the prompt
is `view=<job>`, the only command is `csa follow <job> --from <offset> --window 100 --view`, the hand-back is the
status line only, and a message sent to a viewer is answered with "Message it with `csa message <job>`". The
copy rules (MESSAGES block, third person, titles, framing checks) are unchanged. Relays are for jobs at effort
high or above only, never for DeepSeek; csa still accepts the older relays' commands (`--relay-file`,
`resume=JOB`) until the plugin updates.

**Torn job records** (`fsutil.py`, `jobs.py`, `limits.py`, `spend.py`). `write_private` flushes and fsyncs the
temporary file before the rename. `jobs.load_status` treats a `status.json` that exists but can't be parsed (or
isn't UTF-8) as torn: while the runner named in `runner.pid` still runs (its start time must be before the PID
file was written, so a PID reused after a restart doesn't count), it returns a stand-in the runner overwrites on
its next update; otherwise it rebuilds the record from `spec.json` and the event log as a `lost` job (with the
session id when the log has one, so it can be continued), keeps the bytes as `status.damaged` and saves it.
`read_status`, `resume_point`, `update_status`, admission counting and the spend import use it; admission adds a
one-time warning naming the job. The spend import no longer refuses capped starts over a torn record: every
attempt is reserved in the ledger before it runs, and a dead reservation is settled at its whole grant, so the
rebuilt record (no attempts) hides nothing that wasn't already counted. A test checks that a torn job's
reservation still debits the cap.

## How a manager uses it (Claude Code)

```text
1. Write the task to <scratch>/task.md.
2. Bash, run_in_background: true:
   csa run --watch --runtime codex --model gpt-6.2-sol --effort high --access edit --cwd <project> --prompt-file <scratch>/task.md
   Read its output file once for the job id ("[csa] started job <id>").
3. Optional, effort high or above only: Agent tool, background, subagent_type cli-subagents:cli-subagents-codex,
   prompt "view=<id>" (the user can watch it; nothing depends on it).
4. Any time: csa peek <id>.
5. When the background command exits: read its summary. A question: csa message <id> --reply-to <qid> --watch "<answer>"
   in the background. Done: check the work. Stopped: csa peek <id>, then csa message <id> --watch "<follow-up>".
```

## Tests

New test files: `tests/test_watch_peek.py` (watch: silent while running, the neutral heartbeat line, exits and
summaries for done, failed, cancelled and lost jobs, a question once and not again, two open questions both shown
and only they marked shown, unanswered questions in the end summary, `--max-wait`, a continued job,
a capped long result; peek: the job folder is byte-for-byte unchanged after `peek`, `subagent_peek` and
`csa peek` three times each, nothing marked delivered, a dead runner reported but not recorded, tool calls with
results, files edited, last message, `--no-text`, the chain's newest job, a live worker after a stop, an
Antigravity log; the MCP tool; `csa run --watch` with `--prompt-file`, `csa message --watch` with `--text-file`
continuing a stopped job, `csa start --prompt-file`, flag conflicts), `tests/test_follow_view.py` (a viewer shows a question without taking
it, the manager's watch still stops on it, the result stays unclaimed and unprinted), `tests/test_resume_alive.py`
(resume refused while the worker process lives, allowed once it is gone; the running-job refusal names watch and
message), `tests/test_damaged_records.py` (fsync before the rename, a torn record with a dead runner marked lost
and not counted, the admission warning once, a spend-capped account not blocked, a torn job's reservation still
debited, a live runner's record still counted and left alone, a reused PID not taken for the runner, non-UTF-8
bytes, resuming the rebuilt job, a torn job without a conversation). Changed: the relay-instruction tests
(`test_relay_messages`, `test_codex_agents`, `test_antigravity_agents`, `test_relay_shells`, `test_override`) now
check the viewer text, its size (under 7,500 characters for all twelve) and that the twelve share one text apart
from their host sections; `test_spend_hardening` expects a torn record not to block; `test_always_resume` expects
the new continue hints.

Full suite, on this branch's code (`PYTHONPATH=src python -m unittest discover -s tests -t tests`), and the
adapter suite (`cd adapters/antigravity && python -m unittest discover -s tests`): see [raw/tests.txt](raw/tests.txt).
Only Python 3.12 on Windows ran here; CI's 3.11 and 3.13 on Linux and macOS did not (a syntax check found no
3.12-only constructs in the changed files).

## Review

An independent read of `git diff 2698d48..HEAD -- src/` by paid DeepSeek (job `20261201-173237-efbfc9`, read-only,
watched with this branch's `csa watch`: its heartbeat lines read "DeepSeek: 42 steps, searching max_wait") found:

- high: `csa watch` marked every unseen outbox entry delivered but printed only the first open question, so a
  second question (a worker that gave up waiting may ask again) reached no one. Fixed: it prints the newest
  question in full and earlier ones briefly, marks exactly what it printed, and lists unanswered questions in the
  end summary (`e4c60d5`, with a test).
- low: `csa start --prompt-file` failed because start's prompt argument was still required. Fixed (`3b8a0eb`).
- medium: a pre-ledger job whose status.json is torn before any snapshot imported its cost would go uncounted.
  Not changed: every attempt since the ledger exists is reserved in it before it runs and settled when it ends, and
  older history was imported by earlier snapshots; the comment now names the case (`44f16a1`).
- low: `_runner_pid_alive` compares the runner's start time with `runner.pid`'s modification time, so a clock
  step or coarse timestamps could misjudge a runner, and a rebuilt record has no worker PID for the resume check.
  Not changed: it only matters for a record that is already torn; noted under "Not verified".

A last check of my own found that the viewer descriptions held ": " inside an unquoted YAML value, which a strict
frontmatter parser can reject; fixed with a test (`406d16b`).

## Load test

`scripts/load_test.py` with `scripts/load_worker.py` (a fake `claude -p` and `opencode run`, no model calls).
Everything runs in a scratch folder with its own `CLI_SUBAGENTS_HOME` and config; the owner's
`~/.cli-subagents/config.toml` was not touched. Config: OpenCode capped at 2 jobs with `when_full = "queue"`,
Claude at 1 job per account on two accounts with `when_full = "refuse"`, `max_depth = 2`. Five OpenCode parents
start at once through `csa run --watch` (five concurrent admissions); four start a Claude helper (in the project,
in a registered `git worktree add` checkout of it, in an unrelated folder, and once more in the project) and
wait for it; every helper tries to start a third level. A torn `status.json` of a dead job is in the jobs folder
from the start. A monitor parses every `status.json` twice a second, counts running jobs per runtime and account,
and peeks every parent.

Result ([raw/load_test.txt](raw/load_test.txt), exit 0, no problems):

| Check | Result |
|---|---|
| OpenCode cap 2 | at most 2 running at once (reached); the other 3 queued 13.2 to 28.2 s, then ran |
| Claude 1 per account | at most 1 per account; in an earlier run of the same script both accounts ran a helper at once |
| Depth | all 3 helpers (depth 2) were refused a third level: "nested delegation is disabled (max_depth = 2)" |
| 0.2.56 worktree rule | the helper in the registered worktree ran (success); the one in the unrelated folder was refused ("outside the parent job's authorized folders") |
| Heartbeats | each of the 5 watches ended with `[csa] DONE · success` for its own job; 2 to 9 heartbeat or queued lines each (`--every 3`) |
| Peek | 364 peeks during the run, no error |
| Status files | 0 unparsable reads of live records in 74 scans (the one unparsable read is the planted torn file, before its repair); all parse at the end |
| Torn record | marked lost on the first admission, held no slot (the cap of 2 was reached) |
| Admission lock | all 5 starts returned within 0.9 s; the whole run took 39 s |

An earlier attempt set the fake binaries through `CLI_SUBAGENTS_*_COMMAND` variables. csa strips those from a
worker's environment, so the parents' nested `csa start` found the real `claude` on PATH: it started under the
scratch account folders, which have no login, and stopped at "Not logged in" before any model call. The harness
now names the fake in `config.toml` (`binary = ...`), which nested starts read too.

## Live checks

Raw output: [raw/live_checks.txt](raw/live_checks.txt). csa from this branch (`PYTHONPATH=src`) on the owner's
real setup.

1. Free DeepSeek through OpenCode, job `20261201-170546-eb76d0`: the free daily limit was already used up. The
   background `csa run --watch` exited after 3 s with `[csa] FAILED · usage_limit` and the continue command;
   `csa peek` showed `done · usage_limit`, the runner gone, and the continue verdict. As the task allowed, the
   end-to-end check moved to paid DeepSeek.
2. Paid DeepSeek (`claude` runtime, account `deepseek`, `deepseek/deepseek-v4.1-flash-1017`, effort max, read),
   job `20261201-170614-3cdcfa`, task: list the files in a 3-file folder, read each, call `check_parent_messages`
   before answering. Started with `csa run --watch` in the background. While it ran: `csa message` queued "Also
   name the longest file by character count" (message `761b859b`), and `csa peek` showed it running at 7 s with
   runner and worker alive, "DeepSeek: searching *", 2 tool calls (one `ls` refused by the read-only hook, one
   Glob) and the watch-or-message verdict. The watch exited at 14 s with `[csa] DONE · success · 7 steps` and the
   result, which named the longest file: the message reached the worker.
3. Continuing the finished job: `csa message 20261201-170614-3cdcfa --watch "Reply with only the number of
   files"` in the background continued the conversation as job `20261201-170639-d0ebec`, watched it and returned
   `3` after 2 s.
4. Antigravity with the cheapest Hydrogen model (`agy models`: `gemini-4-hydrogen-low`): csa refused the start
   before anything ran, because the Google accounts' `models` lists in `~/.cli-subagents/config.toml` allow only
   Neon and Opus 5.5. The config was not edited; see "For the owner". The Antigravity event format is covered by
   a peek test with an agy log.

Spend: three short paid DeepSeek turns, a fraction of a cent, well inside the key's weekly soft cap (csa checks
it at every start). No free-tier, Claude-seat or Google quota was used.

## Measurement: relays against the heartbeat

Method: `scripts/relay_cost.py` reads every Claude Code subagent transcript on this PC whose `.meta.json` names a
`cli-subagents:` agent type and whose description or first prompt names DeepSeek, counts its API requests
(assistant messages deduplicated by message id, Claude Code's `<synthetic>` notices left out) and their token
usage, and prices them at Haiku 5.5 list prices as recorded in `docs/research/relay-live-messages.md`. It prints
aggregates only; the transcripts stay private. Raw: [raw/relay_cost.txt](raw/relay_cost.txt).

| Per DeepSeek job | Relay (before) | Heartbeat (after) |
|---|---|---|
| Model requests | median 21 per relay, 46 per hour of relay time, 14,769 in all (415 relays, 320 h) | 0 |
| Tokens | median 360,922 per relay (mostly cache reads: 560 M of 582 M in all) | 0 |
| Cost at Haiku list prices | $0.032 per relay hour, $10.11 in all (on the subscription: plan usage, not a bill) | $0 |
| Ended without its job's end | 30 of 415 (refused 4, seat limit 5, interrupted 16, never finished 5) | exits only when the job does; the job keeps running if the watch is stopped, and `csa watch` picks it up again |

The heartbeat's own load is two small file reads every 2 seconds. What reaches the manager is about the same in
both designs: the relay's hand-back (status line and result) against the watch's summary (status line, the first
1,500 characters of the result, the next command).

Torn-file fix cost, `scripts/fsync_cost.py` (1,000 writes of a 962-byte record): median 0.410 ms without fsync,
1.001 ms with it, p95 0.565 against 2.638 ms ([raw/fsync_cost.txt](raw/fsync_cost.txt)). The runner writes its
status every 2 seconds at most.

## Not verified

- Python 3.11 and 3.13, Linux and macOS (CI covers them; it didn't run here).
- A viewer relay in the Claude desktop app, a Codex thread or an Antigravity conversation: the viewer text and
  `csa follow --view` are tested, but no live viewer ran.
- A torn record whose runner is alive is recognised by comparing the runner's start time with `runner.pid`'s
  modification time; a clock step between the two could misjudge it.

## For the owner

- The relays no longer start jobs. The `use-agents` skill (section 5: "start every CLI Subagents job with the Agent
  tool and the relay agent") and the global CLAUDE.md line "In Claude Code, start CLI Subagents jobs only through
  the Agent tool's relay agents. Never run `csa run`, `csa start` or `csa follow` yourself" now contradict the
  shipped flow. They need the new rule: `csa run --watch` in the background per job, `csa peek`, `csa message
  --watch`, and a viewer relay (`view=<job>`) only for effort high and above, never DeepSeek. Until they change,
  a session that follows them starts a relay that answers "This agent only shows a running job".
- Hydrogen isn't in the Google accounts' `models` lists, so the Antigravity live check was refused. Add
  `gemini-4-hydrogen-low` (or the Hydrogen pattern) to those lists if you want that check, then rerun one tiny job.
- Free DeepSeek was out for the day (resets 2026-12-02 00:00 UTC); the live check ran on paid DeepSeek.

## Reproduce

```bash
PYTHONPATH=src python -m unittest discover -s tests -t tests
(cd adapters/antigravity && python -m unittest discover -s tests)
python docs/research/2026-12-01-unified-jobs/scripts/load_test.py <empty scratch folder>
python docs/research/2026-12-01-unified-jobs/scripts/relay_cost.py            # reads ~/.claude/projects
python docs/research/2026-12-01-unified-jobs/scripts/fsync_cost.py 1000
```
