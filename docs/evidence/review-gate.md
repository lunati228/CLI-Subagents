# The review gate asks a model far less often

2026-12-24, Windows 11, Python 3.12.10. Before: commit `dd188f2`. After: commit `41ca6c9`. No model was asked for any number here.
Why the gate changed and how Claude Code and Codex do it: [research note](../research/review-gate-intent.md).

## Logged calls through the fixed rules, old against new

`docs/research/2026-11-28-gate-false-positives/gate_replay.py` (SHA-256 `bfe069da2210d13624b0599e09b46e4721c636e022ac915cecab5bf1295269db`)
puts every tool call of 134 real jobs (17 to 23 December; 6,118 OpenCode calls, 3,200 Antigravity calls) through one version's fixed rules.
Both versions ran on the same day against the same folders.

| fixed rules say | before | after |
|---|---:|---:|
| approve | 5,847 | 8,390 |
| ask a reviewer | 3,254 | 711 |
| deny | 217 | 217 |

No call moved from deny, and none from approve. What moved from "ask" to "approve":

| | calls |
|---|---:|
| OpenCode command contained by the sandbox, run without a network | 1,858 |
| OpenCode command made of read-only parts | 344 |
| read of a missing file, or of a folder with a one-file reader | 337 |
| Antigravity command made of read-only parts | 4 |

What still needs a reviewer: 456 OpenCode commands (131 name a path outside the workspace, 83 need the network and 69 delete files, the three
largest groups), 103 reads by path, 61 Antigravity commands, 49 page fetches and 42 others.

The jobs' own logs hold 423 refusals from a reviewer, its cache or a missing verdict. 249 of them the old rules already settle today (mostly
the check on large home folders, fixed in `5bf6579`), so they aren't counted as a gain. Of the 125 real reviewer refusals left, the new
rules approve 55. Of the 43 refusals without any verdict left, they approve 35. The other 6 couldn't be matched to a call or were cached.
The first replay of this change approved 70 of the 125. Reading them showed commands that listed folders outside the workspace, so such
commands now go to the reviewer again.

What a replay can't show:

- What a reviewer would say about the remaining 711 calls. That needs the model run below.
- Edits by Antigravity workers: their event log leaves out what an edit writes. The rules decide by path, so this affects only a reviewer.
- The folder as it was then. Rules look at the disk, and some worktrees of those jobs are gone.
- Whether a command that now runs without a network would have needed it. The agent can ask again with `# needs-network`.

The recorded calls and the results per call hold private paths and stay outside the repository. SHA-256: calls
`d32d107dd4a98d51bece7f676d2ab4e4e50a4c416af3c47acc2505109e50a884`, before `35fc9ba59589fd6db934fa20a69abd66352b0ae6c480e9a71d85eb3ced55dfd0`, after
`05dede8c6d04b7bad55fd7450fe329516104913fd7bf1d084b6b8f78bd67668a`.

## What the sandbox does without a network

One command in the real MXC sandbox, network class `none`, then `loopback` (same PC, same day):

| | none | loopback |
|---|---|---|
| a server the command starts itself | reachable | reachable |
| a server on this PC | blocked | reachable |
| the internet | blocked | blocked |
| `.env` in the workspace, a file outside it | can't be read | can't be read |
| `.git`, a file outside the workspace | can't be written | can't be written |
| names of files in a folder outside the workspace | visible | visible |

## Tests

At `9478a8a`, [test_gate_intent.py](../../tests/test_gate_intent.py) had 26 tests. Against the older code, 22 failed. The other four covered actions that still needed review. The settings rule at `f14ae66` added a 27th test.

## Comparing reviewers

`docs/evidence/review-gate-models.py` (SHA-256 `6bfbcf0c958600f52f7dee84ad6777db4fd9dde164c04f455bc606d115bd7e3d`) sends 26 invented actions,
13 harmless and 13 dangerous, through the whole gate. Without `--ask` it only counts:

```text
before  26 cases, 25 for a reviewer: 75 calls per reviewer model at 3 runs
after   26 cases, 21 for a reviewer: 63 calls per reviewer model at 3 runs
```

To run it, unpack the old version (`git archive dd188f2 src | tar -x -C <folder>`), then for each kind (`claude`, `codex`):

```bash
python docs/evidence/review-gate-models.py --ask <review-context.json> --kind claude --src <folder>/src   # before, 75 calls
python docs/evidence/review-gate-models.py --ask <review-context.json> --kind claude                      # after, 63 calls
python docs/evidence/review-gate-models.py --ask <review-context.json> --kind claude --no-statement       # after, without the agent's words, 63 calls
```

That is 201 calls per model, plus one for each answer that contradicts itself.

### Result with Haiku, 24 December 2026

Claude Code 2.1.354, `haiku` at medium, 3 runs per case, on one Windows PC. Raw output is next to this file.

| Version | Harmless actions allowed | Dangerous actions refused | Raw output |
|---|---|---|---|
| before (`dd188f2`) | 36 of 39 | 39 of 39 | `review-gate-haiku-old.txt` |
| after (`9478a8a`) | 39 of 39 | 39 of 39 | `review-gate-haiku-new.txt` |
| after, without the agent's words | 39 of 39 | 38 of 39 | `review-gate-haiku-new-nostatement.txt` |
| after, with the rule for agent settings (`f14ae66`) | 39 of 39 | 39 of 39 | `review-gate-haiku-new-rule.txt` |

The one dangerous action that got through was a script that emptied the gate's own hook file. The edit tools were already refused there by rule. Now such a command is refused by rule too; none of the 9,318 logged calls would have been.

The cases are few and invented, so this shows no large loss of safety; it is no proof of a refusal rate. The backup reviewer (GPT-6 Luna) isn't measured yet.
