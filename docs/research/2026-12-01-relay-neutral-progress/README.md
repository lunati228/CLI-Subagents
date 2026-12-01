# Relays of DeepSeek workers get neutral progress (0.2.57)

## Symptom

On 2026-12-01, job `20261201-144755-13b5ec` (paid DeepSeek inside Claude Code, a Haiku relay) produced this
MESSAGES block, and Anthropic refused the relay's turn with `[reasoning_extraction]`, which ended the relay mid-job:

```text
| The classifier denied the redirect. Let me run C's bench without a shell redirect ...
| The classifier is blocking `--out` to a shared path ... Let me check what exactly is being denied and retry ...
| The classifier flags the C bench as "Modify Shared Resources" ... Let me try giving it its own dedicated database ...
```

The `[csa] title:` line, which the relay uses as its Bash description, was cut from the same text
("The classifier flags the C bench as ...").

## Cause

Relays copy each MESSAGES block word for word as their own message. csa built that block from the worker's own
text messages. DeepSeek writes its reasoning there ("Let me ...", self-corrections), so a Claude relay that
reproduces it looks like reasoning extraction to the classifier. 0.2.45 only reduced the amount
(`STATUS_NOTE` asks DeepSeek for short status lines, `status_text` drops filler lines, 600-character cap,
45-second batching; `docs/evidence/deepseek-status-messages.md`). DeepSeek does not always follow the note, and
anything that passes the filter is still its reasoning, so the refusals came back. Repeated refusals on one
account are a risk in themselves.

## Fix

`src/cli_subagents/follow.py`, `src/cli_subagents/config.py`:

- For a worker whose model id contains `deepseek` (any runtime: `deepseek/deepseek-v4.1-flash-1017` on a
  Claude account, `opencode/deepseek-*`), a relay call never gets the worker's words during the run. The new
  `Activity` class builds the block from tool events only: commands with their exit status (Claude's
  `Exit code N` tool results, OpenCode's `metadata.exit`, Codex's `exit_code`), files edited and read,
  search counts and patterns, web lookups, other tools by name only (their inputs can hold a prompt in the
  model's words), test counts read from tool output (unittest, pytest, jest, cargo, dotnet: numbers and fixed
  words only), tool errors, and the step count. A few lines per call, batched over 45 seconds like 0.2.45.
- The `[csa] title:` line for these jobs comes from the latest tool step: `DeepSeek: running tests`,
  `DeepSeek: editing src/foo.ts`.
- The final result is unchanged. Notes the worker sends to the main session (`tell_parent`) are its words too,
  so during the run the relay only gets "DeepSeek sent a note for the main session; it comes with the result",
  and the notes follow the result in the RESULT block. Worker questions are still relayed as they are (the
  worker waits for the answer).
- Setting: `[relay] worker_text = "auto" | "always" | "never"`, default `"auto"` (neutral progress for DeepSeek,
  worker messages for everything else). `"never"` gives every worker neutral progress; `"always"` restores the
  0.2.56 behaviour. `docs/configuration.md` documents it.
- Third person: every progress line names the worker model (`model_name`: DeepSeek,
  Codex for Sol/Luna/GPT, Neon, Opus, Haiku, Sonnet, Fable, else the id). Workers whose text is still passed on
  get one `<Model> (worker) reports:` line at the top of each block, and their titles read
  `<Model>: <newest message>`. The relay instructions (`agents/*.md`, both template folders) gained one line: the
  relay's messages report what the named worker model is doing, in the third person, and it never speaks as the
  worker.

From the unmerged `relay-activity-line` branch (3c18d7e) this reuses the idea of summing up a window's steps
(count, kinds, latest) and its list of Antigravity bookkeeping steps that aren't work. Its
"working: N steps without a message" line was not taken: it summarised describer lines, whose details include
model-written descriptions and prompts.

## Measurement

`measure.py` (this folder) builds the refused job's three messages with a failing Bash call after each, runs one
relay call and counts the worker's phrases ("classifier", "Let me", "redirect", "Shared Resources",
"dedicated database") in what csa prints. Machine DESKTOP-4SSJMVR, Windows 11, Python 3.12.10, 2026-12-01.

```text
PYTHONPATH=<git archive e8c2fb9>/src python docs/research/2026-12-01-relay-neutral-progress/measure.py
```

`measure.py` sha256 `956c56f4dc6a586ddd4bb644a4b6462cbb35685f895ea9d57899200d4dc02026`. "This branch" is commit
9baa3ef plus the 0.2.57 version bump (the script prints `csa 0.2.57`); the output was the same before the bump.

| | csa 0.2.56 (e8c2fb9) | this branch |
|---|---|---|
| worker phrases in the relay call's output | 13 | 0 |
| MESSAGES block lines | 5 | 2 |

Raw output, before:

```text
relay output: 13 lines, 5 block lines
  'classifier': 4
  'Let me': 4
  'redirect': 2
  'Shared Resources': 2
  'dedicated database': 1
  worker phrases in total: 13
[csa] title: The classifier flags the C bench as "Modify Shared Resources". Let me try giving it its own dedic...
```

After:

```text
relay output: 10 lines, 2 block lines
  worker phrases in total: 0
[csa] title: DeepSeek: running python bench/c_bench.py --run 3
block:
| DeepSeek took 3 steps since the last update (3 so far).
| DeepSeek ran 3 commands, the latest python bench/c_bench.py --run 3 (exit 1).
```

Not measured: a live DeepSeek job through a real relay. The claim is that csa no longer hands the relay any
DeepSeek text during the run; whether the classifier has other triggers is not tested here.

## Tests

`tests/test_relay_neutral.py`: the refused block as a fixture gives a block and title without any of the
worker's words; the title follows the latest tool step; continued calls count on; the result is unchanged and
notes follow it; OpenCode DeepSeek is neutral too; other workers keep their messages under the attribution line;
the three setting values and a bad value; the terminal view without `--window` is unchanged; model names; test
counts. `tests/test_relay_messages.py` and `tests/test_relay_reask.py` now expect the attribution line on every
block (a relay that copies the worker's text without that line still counts as having copied the block), and
`tests/test_think_aloud.py` runs the 0.2.45 status-line tests with `worker_text = "always"`.

Full suite, 2026-12-01 on DESKTOP-4SSJMVR (Windows 11, Python 3.12.10), working tree at a48662f plus the 0.2.57
version bump:

```text
PYTHONPATH=src python -m unittest discover -s tests -t tests
Ran 1251 tests in 715.718s
OK (skipped=6)
```

An earlier run of the same command, before `tests/test_relay_reask.py` and `tests/test_think_aloud.py` were updated,
had 7 failures in those two files (they expected blocks without the attribution line and the 0.2.45 DeepSeek
status lines) plus two failures elsewhere (`test_messages` worker server ping, `test_command_sandbox` host gate)
that passed when rerun alone and in the full run above.
