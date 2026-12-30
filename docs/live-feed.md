# Live job feed: `csa peek <job> --json --since <cursor>`

A live view (the Agents pane's job detail, or any tool that polls) reads a job with this command every
2-3 seconds while the job is open. Each read returns only what is new since the cursor: the worker's
thinking, its messages, its steps, and its notes and questions for the manager. It also returns the job's
state, heartbeat, step count and cost, and a new cursor. A read starts at the cursor's byte offset in
the job's `events.jsonl`, so a poll costs about the same at minute 1 and at hour 3.

`csa peek <job> --json` without `--since` is unchanged: the full snapshot.

For [remote jobs](remote-status.md), a poll returns a status notice only when the observed state changes.

## Reading

```text
csa peek <job> --json --since 0            # first read: everything so far, newest 100 items
csa peek <job> --json --since <cursor>     # later reads: only what is new
csa peek <job> --json --since 0 --limit 50 # at most 50 items per read (1-500, default 100)
```

Pass back the `cursor` of the previous read. Stop polling when `running` is false: that read already
holds the last items and the final cost. A cursor that isn't csa's exits with code 2.

## Shape

```json
{
  "job_id": "20261208-101500-a1b2c3",
  "cursor": "eyJ2IjoxLCJvIjo0MDk2LC4uLn0",
  "reset": false,
  "running": true,
  "state": "running",
  "outcome": null,
  "heartbeat": "Opus: running tests",
  "heartbeat_at": 1765190000,
  "steps": 42,
  "elapsed_seconds": 318.4,
  "items": [
    {"kind": "thinking", "text": "The parser drops the timezone...", "offset": 3811},
    {"kind": "step", "text": "tool: Bash · python -m pytest -q", "offset": 3990},
    {"kind": "message", "text": "Two tests fail; fixing the parser next.", "offset": 4012},
    {"kind": "note", "text": "Halfway: parser fixed.", "id": "a1b2c3d4"}
  ],
  "skipped": 0,
  "open_questions": [],
  "cost": {"usd": 0.41, "kind": "api_estimate", "tokens": {"input": 1200, "output": 800, "cache_read": 90000, "cache_write": 4000}}
}
```

| Field | Meaning |
|---|---|
| `cursor` | Opaque. Pass it to the next read. Never parse it. |
| `reset` | `true` when the log no longer matches the cursor (truncated or replaced): clear the view; `items` start from the beginning of the log again. |
| `running` | Keep polling while `true`. It stays `true` while the job's worker process is still alive. |
| `state` | `running`, `waiting` (an open question), `queued`; `done`, `failed`, `cancelled`, `paused` once stopped. The same words as `csa jobs --json`. |
| `outcome` | Stopped jobs: `success`, `failed`, `cancelled`, `paused` or `usage_limit`; else `null`. |
| `heartbeat` | One line about what the worker does now, from the newest step or thinking: `"<Model>: running tests"`, `"<Model>: editing parser.py"`, `"<Model>: thinking"`. When a read brings nothing new it repeats the last one. `null` once the job stopped, or before its first step. |
| `heartbeat_at` | Unix time of the newest event (the log's modification time). |
| `steps` | Tool steps so far, the same count as `csa peek`. |
| `items` | New items, oldest first. See below. |
| `skipped` | Items left out of this read by `--limit` (the oldest ones). |
| `open_questions` | All of the job's unanswered questions, `{id, text}`, every read. |
| `cost` | The same object as in `csa jobs --json`. Present on the first read, after a reset, when a new usage record arrived, and on every read of a stopped job. Absent means unchanged: keep the last one. |

### Items

| `kind` | What it is |
|---|---|
| `thinking` | The model's reasoning: Claude thinking blocks (summarized for Claude models, full for DeepSeek), Codex reasoning summaries, OpenCode reasoning parts. Antigravity streams none. |
| `message` | Text the worker wrote between steps, or its final answer. |
| `step` | A tool call or command, sometimes with a second line: `tool: Read · src/app.py`, `$ pytest -q` then `  exit 1`, `edited: a.py, b.py`, `tool error: ...`, `plan: ...`. |
| `notice` | Run events: `started: Claude Code 2.1.332 · claude-opus-5-5 · ...`, `retrying the API call ...`, `step finished: ...`, `turn failed: ...`. |
| `note` | A `message_parent` note for the manager (with its `id`). |
| `question` | An `ask_parent` question (with its `id`); it also stays in `open_questions` until answered. |

`text` is display text: terminal escapes and control characters are removed and it is capped at 4,000
characters (ending in `...` when cut), like every worker text csa shows. `offset` is the byte offset of
the event in `events.jsonl` (not on notes and questions). An Antigravity reply arrives in pieces; the feed
shows it once it is complete.

## Which runtimes give thinking

Checked on the 822 job logs on the test PC, 2026-12-08 (`docs/research/2026-12-08-live-view/README.md`):

| Runtime and model | Thinking in the feed |
|---|---|
| Claude Code: DeepSeek through OpenRouter | Yes, the full reasoning (10,726 of 10,726 blocks had text). |
| Claude Code: Opus, Sonnet, Fable, Haiku 5.5 (Anthropic accounts) | Summaries: csa asks Claude Code for them (`showThinkingSummaries` in the job's settings). Without it, these models' default `display: "omitted"` leaves the blocks empty (387 of 401 Opus 5.5 blocks were empty). Anthropic bills thinking the same either way. |
| Claude Code: the `haiku` alias | None recorded (no thinking blocks in 15 jobs). Steps, messages and the heartbeat show. |
| Claude Code: Muse Ember 1.1 through OpenRouter | None readable: its 3 thinking blocks (1 job) were empty. |
| Codex (Sol, Luna) | Yes: reasoning summaries (csa sets `model_reasoning_summary`), at every effort seen (medium to xhigh). |
| OpenCode | Yes: reasoning parts (`--thinking`). |
| Antigravity | None: `agy --output-format stream-json` has no thinking events (none among 16,471 step events in 25 runs). Steps, finished replies and the heartbeat show. |
