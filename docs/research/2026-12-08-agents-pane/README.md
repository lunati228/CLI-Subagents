# Agents pane redesign

> Redacted on 2026-12-10: screenshots that showed the maintainer's own spend or account names were removed, so some file names below no longer have a file. See [REDACTIONS.md](../REDACTIONS.md).

Measured on 2026-12-08 on the test PC, Windows build 26300. Base `68bf5b0` (0.2.66); the implementation commit is the one that adds this note on branch `agents-pane`. Claude Code 2.1.332, Node 24.19.0, TypeScript 5.9.3, playwright-cli 0.1.22.

Scope: the Agents pane and the job detail it opens (`hooks/csa-status/views.tsx`, their press handlers and the All feed in `register.tsx`, two state types in `types/index.d.ts`, the mod tests). The band, Usage, Spend, `data.ts` and Python are unchanged.

## Before and after

| | Live 0.2.66 | Preview after |
|---|---|---|
| Running | Live running list (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Cards with the model first in amber (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) |
| Whole pane, one row under the pointer | Live pane with a grey pressed row (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Finished open, one card under the pointer (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) |
| Job detail | ![Live job detail](screenshots/live-10.png) | ![Detail with model, state and tool calls](screenshots/detail-869.png) |

At 540 CSS px: [running](screenshots/agents-540.png), [Finished open with a card under the pointer](screenshots/agents-expanded-540.png), [All](screenshots/agents-all-540.png), [keyboard focus](screenshots/agents-focus-540.png), [detail while it loads](screenshots/detail-loading-540.png), [detail](screenshots/detail-540.png).

The live shots are 1086 px wide. At the band-polish scale (1.25) that is 869 CSS px, so the preview renders both 869 px and the 540 px the brief gives. Colours are sampled from `live-12.png`: pane `#191919`, text `#efefef`, muted `#9c9c9c`, success `#53c556`. The amber is the band-polish calibration `#eca82e`.

## What changed, and the rule behind each

| Change | Values | UI engineering rule |
|---|---|---|
| The model and effort lead each card, in the band's running-count amber | body size, semibold, theme `warning`, before the title on the first line | One focal point per view; weight and colour do more than size; reuse the existing token, one accent |
| Title, then where it runs, then the live line | title body/medium/primary; runtime, account and duration footnote/muted; live line footnote/primary after a `●` (green running, amber waiting) | Text hierarchy in four levels; states are not optional |
| One grid per card | every line in one column with one left edge (measured: all lines start at the same x in every card); age or outcome in one right column (measured: one right edge for all cards) | Inconsistent spacing is the clearest sign of no system; proportions and alignment |
| Cards like the app's own task list | fill `rgba(128,128,128,0.10)` (on `#191919`: `#232323`, about 4 points lighter); under the pointer `0.18` (`#2c2c2c`) and a 1 px outline in theme `suggestion`; `borderStyle="round"` for the band's 8 px button radius; `sm` between cards (8 px), `lg` between sections | Subtle layering: each surface step a few points of lightness; whisper-quiet elevation; one depth strategy |
| Quiet section lines | `Running 4` footnote/semibold/muted; Finished folds into `Finished 5 · 1 failed ›`, failure count in red, opens to ten rows with `Show N more` | Colour communicates status only; bounded lists |
| Amber means the model | finished `done` and `hit a usage limit` are muted, `failed` stays red, `needs an answer` stays amber | Multiple accent colours dilute focus |
| Detail view on the same tiers | title heading/semibold; model amber + state muted; section labels footnote/semibold/muted; tool name medium, the rest muted and cut at the line's end | Same hierarchy system across views |

## Clicks that needed several tries

Two causes, both in 0.2.66:

1. Hit area. Only the title was a Button, a plain one sized to its text. The grey hover fill (`backgroundColor: 'subtle'`, a text grey, which is why it read as a flat light block) covered the whole row, so the model line, the heartbeat and the age looked pressable and did nothing. Now every line of a card is a plain Button with the same press (a Button may hold only Text, so each line is its own).
2. The press held for the peek. `openRow` awaited `csa peek` before returning. With the feed delayed by a measured latency, the press returned after 295 ms (280 ms latency) and 811 ms (800 ms latency). A second click in that window raised the request counter, which threw away the first read and restarted the wait. Now the press writes the loading state and returns in 2 to 3 ms; the peek runs after it (`$.clock.after(1)`), and the pane shows the title and the model at once with `Reading job details…`.

In the harness the detail was drawn at 15 to 16 ms in both versions, because the loading state was written before the peek even in 0.2.66. Whether the app redraws during a press that is still running is the host's call: only a live check shows how much of the old delay came from cause 2.

Test: `clicking a csa job without a viewer reads one peek and allows refresh and return` presses a row, checks the pane already shows the job with no `csa peek` call yet, then advances the clock and checks the details. `each card leads with the model and effort in the accent, and every line of it opens the job` presses the second and third lines.

## The slow switch to All

Cause: the press awaited `tick()`, which read `csa jobs --json --all` with nothing kept, while the pane showed `Reading csa jobs…` and an empty Running list. When a session poll was already running, the shared `pollingJobs` guard skipped the All read, and All waited for the next 10 s poll.

Fix: opening the pane reads All once in the background; the switch draws the kept list and returns; the All read has its own guard; a list older than two polls (20 s) shows a quiet `Updating…` until its fresh read lands. The All feed stays bounded by csa's 20 newest jobs, and Finished shows ten at a time. The slowness was in the mod, not in the Python `csa jobs` path, which is unchanged.

| Scenario (feed delayed by) | 0.2.66: press returns / All shown | After: press returns / All shown |
|---|---|---|
| First switch after opening the pane (280 ms) | 293 ms / 293 ms | 0 ms / 1 ms |
| First switch after opening the pane (800 ms) | 809 ms / 822 ms | 0 ms / 1 ms |
| Switch while a session poll runs (280 and 800 ms) | 0 ms / not shown (waits for the next 10 s poll; the harness runs none and gave up at 15 s) | 0 ms / 0 ms |

Real feed latency, 10 runs each just before the measurement: `csa jobs --json --all` 259 to 305 ms, `--session` 310 to 353 ms ([feed-timings.tsv](feed-timings.tsv)). Earlier the same day, with several workers running, single runs took 610 to 1079 ms, and the first call of the session took 20.2 s. [Raw timings](switch-timings.txt)

## Checks

- `claude.cmd plugin test .` passed 42 tests across 2 files, 0 failures (39 before: three new tests, seven updated).
- `claude.cmd plugin validate .` passed with the existing `ICON_MISSING` warning.
- TypeScript 5.9.3 over the hooks, types and mod tests: zero diagnostics.
- The capture script checked, at both widths and in every state: one left edge for all lines of each card, one right edge for every age and outcome, the model in `rgb(236, 168, 46)`, no overflow, and the keyboard order (scope toggle, then each card's lines) with a visible ring. [Recorded geometry](layout.json)
- CI (`.github/workflows/tests.yml`) runs the Python unittest suites only. No Python changed, so they were not run.

[Recorded test, validation and type-check output](checks.txt)

Commands, from the repo root in PowerShell (the type check is the band-polish one, with `work/agents-pane` as its scratch folder):

```powershell
$scratch = 'work/agents-pane'
$proof = 'docs/research/2026-12-08-agents-pane'
$env:CLAUDE_CONFIG_DIR = (Resolve-Path "$scratch/claude").Path   # an empty folder
claude.cmd plugin test .
claude.cmd plugin validate .
npm.cmd exec --cache "$scratch/npm-cache" --yes --package typescript@5.9.3 -- tsc --project "$scratch/tsconfig.json" --noEmit --pretty false
npm.cmd exec --cache "$scratch/npm-cache" --yes --package typescript@5.9.3 -- tsc --project "$proof/preview/tsconfig.json"
node "$proof/preview/render.mjs"
# Screenshots: serve work/agents-pane/html on 127.0.0.1:18766, then
playwright-cli.cmd -s=csa-agents-pane open http://127.0.0.1:18766/agents-540.html --config=docs/research/2026-12-07-band-v3/preview/playwright.json
playwright-cli.cmd -s=csa-agents-pane --raw run-code --filename="$proof/preview/capture.js"   # from work/agents-pane
# Timings: 0.2.66 compiled from `git show 68bf5b0:hooks/csa-status/*` into work/agents-pane/before-js
foreach ($js in 'before-js','js') { foreach ($ms in 280, 800) { foreach ($s in 'all-first','all-during-session-poll','row-press') {
  node "$proof/preview/measure-switch.mjs" "$scratch/$js" $ms $s } } }
```

| Input | SHA-256 |
|---|---|
| `screenshots/live-9.png` | `508dad0600c567aff120a76afe101b5b456a528a86361ac3199fa15e8d83f595` |
| `screenshots/live-10.png` | `99ea4c93c545584bb8b8cf7cfe03e9a9ec849d29fe1e4e0d8517d61054b66d2a` |
| `screenshots/live-11.png` | `6a33017a4935963d56dff76f352c087878b84dabeb05741dabef99fb3f27fab2` |
| `screenshots/live-12.png` | `148d8edd3889192f80002cf90d4aae2316c32c600affd9507222f96ef2474606` |
| `preview/fixtures.mjs` | `983cd3b4c56e920af18f1ff70c7d67b1ec4bb5fd5e58bf0010c495070ecc1d3b` |
| `preview/render.mjs` | `5f9c03e4ca1f8736c79c903e397d37404752726a07cf254ec3ed6cf5497e9577` |
| `preview/capture.js` | `d05ede6cf72f45aa0cc2ba8a568111a268c6bc71c53880899681108e35bbf177` |
| `preview/measure-switch.mjs` | `39adc8d5aa01f627d55a340dd86dcb1ea043122b47a6ebc2f3277d1bdddee368` |

## Not done: a continued job still shows twice

A job continued with `csa message` is a new job, and `csa jobs --json` has no field that links it to the job it continues. csa stores the link (`continues` in each job's `status.json`; `csa jobs` without `--json` prints it), but `job_feed` in `src/cli_subagents/peek.py` leaves it out. Folding the two into one card needs that field in the feed and in the mod's parser (`data.ts`), both outside this change.

## Live check

The preview approximates what the host draws. Only the app shows:

- whether a plain Button's inset is the same for every line, and whether it spans the card's width (the preview stretches it);
- whether `borderStyle="round"` gives the 8 px radius and a 1 px edge, and whether a raw `rgba()` fill and the hover `borderColor` are drawn;
- the focus ring on each line and the pointer inversion of a plain Button;
- whether the app redraws while a press is still running (see cause 2 above).
