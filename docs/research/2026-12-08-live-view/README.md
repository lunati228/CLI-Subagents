# Live job feed and the end of the viewer relays (2026-12-08)

Branch `live-view`. The owner asked for one live view of every job, any runtime, model or effort, with the
worker's thinking where its CLI gives it, to replace both the heartbeat line and the viewer relay agents.

What changed:

- `csa peek <job> --json --since <cursor>` (new `src/cli_subagents/live.py`): reads `events.jsonl` from the
  cursor's byte offset and returns only the new thinking, messages, steps, notices, notes and questions, plus
  state, heartbeat, step count and cost. Shape and rules: `docs/live-feed.md`. Plain `peek --json` is unchanged.
- Claude jobs on Anthropic accounts get thinking summaries (`showThinkingSummaries` in the job's settings).
- The four viewer agents, their Codex roles and Antigravity templates are gone; `csa setup`/`update` remove the
  installed copies. `csa follow --view` is gone. The Agents pane's job detail reads the feed every 2.5 s.

## Which runtimes give thinking, and why Opus showed none

Counts from every job log on the test PC (822 job folders, 2026-12-08), made by `scan_reasoning.py` and
`scan_antigravity.py` in this folder. They print counts and event shapes only, never content. Raw output:
`scan-reasoning.txt` (sha256 `557b7e9f…caf65`) and `scan-antigravity.txt` (sha256 `d496c3c8…5b389`).

| Runtime and model | Reasoning in the log |
|---|---|
| Claude Code, Opus 5.5 high (11 jobs) | 401 thinking blocks, 387 empty |
| Claude Code, Opus 5.5 xhigh (1 job) | 3 blocks, all empty |
| Claude Code, DeepSeek V4.1 Flash via OpenRouter (558 + 28 jobs) | 10,726 + 524 blocks, all with text |
| Claude Code, default model, max (2 jobs) | 15 blocks, all with text |
| Claude Code, `haiku` alias, max (15 jobs) | no thinking blocks |
| Claude Code, Muse Ember 1.1 via OpenRouter (1 job) | 3 blocks, all empty |
| Codex Sol 6.2 high / xhigh / medium | 2,671 / 2,304 / 354 reasoning items, all with text |
| Codex Luna high / xhigh | 762 / 551 reasoning items, all with text |
| OpenCode, free DeepSeek max / high | 669 / 172 reasoning parts, all with text |
| Antigravity (25 runs) | 16,471 `step_update` events: `agent_response` 12,544, `tool` 3,833, `system_message` 56, `user_input` 25, `error_message` 7, `checkpoint` 6. No thinking type. |

Root cause for the empty Opus blocks: on Claude 5 models the API's thinking `display` defaults to `"omitted"`,
which returns thinking blocks with empty text; `"summarized"` returns summaries, billed the same. Source:
Anthropic, "Building with extended thinking", section "Controlling thinking display"
(https://platform.claude.com/docs/en/build-with-claude/thinking, read 2026-12-08). Claude Code 2.1.332 asks
for summaries when the `showThinkingSummaries` setting is true (the setting's description in the binary:
"Request API-side thinking summaries…"; unset means omitted). It also has a hidden `--thinking-display` flag;
csa uses the setting because it lives in the job's own settings file and needs no flag support check. csa sets it
only for accounts without a custom `ANTHROPIC_BASE_URL` (DeepSeek through OpenRouter already sends full text),
and a `false` the user set stays (`setdefault`).

The other runtimes needed no change: csa already runs Codex with `model_reasoning_summary` and OpenCode with
`--thinking`. `agy --help` (agy 1.5.26 on this PC) has no option to show thinking (its one reasoning option is `--effort`),
and its stream-json has no thinking events, so the feed says Antigravity has none instead of faking it.

Not measured yet: an Opus job with the setting on. That needs one real job, which uses the owner's quota, so it
waits for the owner's OK. The after-figure to record: thinking blocks with text out of all blocks.

## Cost of a poll: full peek against `--since`

Command: `python docs/research/2026-12-08-live-view/measure.py --events N --runs 10`, run at commit `bd39c37`
on a Windows 11 PC, Python 3.12.10, 2026-12-08. The script builds a throwaway job home in a temp
folder with one running Claude job whose synthetic `events.jsonl` holds N events (thinking, tool calls, results,
messages), takes a cursor at the end, appends 3 events, then times each read 10 times as separate processes (as
the pane runs them) and in one process. Nothing outside the temp folder is touched; no model runs. Raw output:
`measure-raw.txt` (sha256 `8b4c149b…f8d6e`), three runs: 5,000 events twice, then 20,000.

| Read | 5,000 events (1,574,705 bytes, sha256 `c57e63f2…bcfc1a`) | 20,000 events (6,332,204 bytes, sha256 `289a965d…f1dcb`) |
|---|---|---|
| Process: `peek --json` | median 277 ms, p90 565 ms (first run 269 / 315) | median 380 ms, p90 415 ms |
| Process: `peek --json --since <cursor>` | median 220 ms, p90 565 ms (first run 225 / 535) | median 194 ms, p90 206 ms |
| In process: full snapshot | median 57 ms, p90 71 ms | median 190 ms, p90 202 ms |
| In process: feed `--since` | median 1 ms, p90 1 ms | median 1 ms, p90 1 ms |

Each `--since` read returned the 2 new items; `--since 0` returned the newest 100. Python's start-up (about
200 ms) is most of a process read, so the feed's own cost stays at 1 ms whatever the log size, while the full
snapshot grows with the log (57 ms at 1.6 MB, 190 ms at 6.3 MB). The p90 of the 5,000-event process runs is
noise from other load on the PC (the same 565 ms showed for both reads in one run).

## Tests

Python, one module at a time (`PYTHONPATH=src python -m unittest discover -s tests -t tests -p <module>.py`), on the
final branch:

| Module | Tests | Result |
|---|---|---|
| `test_live_feed` | 25 | OK |
| `test_startup_imports` | 2 | OK |
| `test_setup` | 45 | OK |
| `test_codex_agents` | 10 | OK (1 skipped) |
| `test_antigravity_agents` | 13 | OK |
| `test_follow` | 24 | OK |
| `test_follow_window` | 7 | OK |
| `test_relay_messages` | 15 | OK |
| `test_relay_shells` | 11 | OK |
| `test_watch_peek` | 22 | OK |
| `test_json_feeds` | 18 | OK |
| `test_messages` | 7 | OK |
| `test_think_aloud` | 10 | OK |
| `test_claude_read` | 13 | OK (1 skipped) |
| `test_claude_command_sandbox` | 21 | OK |
| `test_core` | 29 | OK |
| `test_rules` | 25 | OK (1 skipped) |
| `test_hosts` | 3 | OK |
| `test_plugin_hooks` | 2 | OK |
| `test_opencode_docs` | 2 | OK |
| `test_override` | 23 | OK |
| `test_always_resume` | 15 | OK |
| `test_shared_context` | 17 | OK |
| `test_runner_identity` | 6 | OK |
| `test_runner_robustness` | 29 | OK |
| `test_codex` | 15 | OK (1 skipped) |
| `test_opencode` | 44 | OK |
| `test_antigravity` | 30 | OK |

28 modules, 483 tests, all OK, 4 skipped (platform or optional-tool skips that were there before).

Mod (`hooks/csa-status`), with `CLAUDE_CONFIG_DIR` set to a fresh temp folder:
- `claude plugin test .`: 58 pass, 0 fail (55 before the branch; relay tests replaced by live-feed, end-notice
  and parse tests).
- `claude plugin validate .`: passed (one existing warning: no plugin icon).
- Type check (`tsc --noEmit` with the mod API's types, TypeScript 5.9.3): exit 0.

Not run: the full suite (RAM on this PC; the owner asked for one module at a time), the Antigravity adapter
suite (not touched), any real job.

## Kept on purpose

`--relay`, `--relay-file`, `csa relay-path`, the relay inbox, `run --follow`, `message --follow` and `--window`
stay. Relays from before 0.2.58 still call them, and docs/claude-code.md promises they keep working until the
plugin updates; `run --follow --window` also uses the window code. Only `follow --view` and the viewed-message
markers were used by the viewer agents alone, and those are removed.
