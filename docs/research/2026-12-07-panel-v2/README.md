# csa status panel, version 2

> Redacted on 2026-12-10: screenshots that showed the maintainer's own spend or account names were removed, so some file names below no longer have a file. See [REDACTIONS.md](../REDACTIONS.md).

The desktop band, the Agents pane and the Usage pane are redesigned so that two questions get a fast answer: how much quota is left on every account, and what the running agents are doing. This change touches only the mod (`hooks/csa-status/`, `types/index.d.ts`, the mod tests). It reads the data contract that the `panel-data` branch adds to `csa usage --json` and `csa jobs --json`. Older feeds without the new fields still parse, and the panel falls back where a field is missing.

## Prior art

- [CodexBar](https://github.com/steipete/CodexBar) (MIT), a menu bar app for Codex, Claude and Gemini limits. Its [UI notes](https://raw.githubusercontent.com/steipete/CodexBar/main/docs/ui.md) settle several choices we copied: bars show percent remaining by default, resets are countdowns, digits are tabular, a stale bar keeps its last value in a neutral tint, and a compact row keeps the label and the percentage. No code is reused.
- [ccusage](https://github.com/ryoppippi/ccusage) (MIT) reports Claude Code cost per session, and its `--breakdown` flag splits a total by model. The band's cost dropdown follows the same idea: one total, then one line per model. No code is reused.
- The previous version of this panel (`docs/research/2026-12-06-csa-panel/README.md`) and George Liu's desktop-statusline band, which it vendors, supply the band items and the cache figures. The cache hit rate (`cacheHit`) and idle versus `cache_ttl` are still computed by the vendored code; only the layout changed.

## What changed

Band, one line on a wide window:

- Context meter with percent, plus tokens when wide.
- Cache: last turn's hit rate, last turn's duration, and time idle. Past the cache TTL it turns into a warning, `cold, idle 1h 1m`.
- This app's 5-hour meter with percent left, its reset when wide, and the weekly figure in short form.
- `N subagents running` (native agents plus this session's csa jobs; a viewer relay and its job count once). It opens Agents.
- A labelled `Usage` button.
- On the right: session age, prompt count and the session cost. The cost is a button that opens a card with one line per model, covering this chat, native subagents and this session's csa jobs. Each line says whether its figure is billed, an API-price estimate or missing.

As the band narrows, tokens go first, then the reset, then the weekly figure, then turn duration and prompt count. Usage keeps all of them.

Usage pane:

- A headline with the window that has least left, and over-cap spend in red under it.
- Accounts grouped by provider (Claude, Codex, Antigravity), one compact row per account with the 5-hour and weekly windows side by side: bar, percent left, reset. Antigravity accounts get one row per model group.
- Colour by what is left: calm above 25%, amber at 25% or less, red at 10% or less.
- A passed reset shows `refreshing`. `plan unknown` is hidden. Accounts that only have a key (api-key, DeepSeek) have no quota row; their spend sits under Keys & spend, with `all time` for the 100-year window.
- `updated Xm ago` comes from the feed's `generated_at`. The pane opens on `csa usage --json --cached` at once. A full `csa usage --json` runs in the background when the snapshot is older than 5 minutes, and every 5 minutes while the session is open. The Refresh button reads `Updating…` while one runs; nothing else in the pane changes.
- A This session block: git branch, worktree, ahead/behind and changed files, context tokens, the last turn's duration on its model with its cache hit, server tools, compactions and workflow runs.

Agents pane:

- `This session` by default, `All` as the second choice of a clear two-button toggle.
- Running first: clean title, model with effort, runtime and account when not the primary one, age or `needs an answer`, and a readable heartbeat (`Codex: running a PowerShell command` instead of the raw PowerShell path).
- Finished below, three at a time with `Show all N`: outcome (done, failed, cancelled, hit a usage limit) and duration, no heartbeat.
- A press on a native agent or a viewer relay opens its transcript in the main view with `$.ui.view({ agentId })`, called from the press itself. If the app refuses, the pane shows `Couldn't show that agent: <reason>`.
- A csa job and its viewer relay are one row: the job's real model, title and heartbeat, and a press opens the relay's transcript. The relay is matched by the `view=<job>` prompt the mod sees at spawn time; a relay spawned before the mod loaded is matched by runtime and the closest start time within 10 minutes.
- A csa job without a viewer opens its details (peek), with Refresh and a way back.

## Upstream items and where they went

The owner's rule: keep every useful upstream desktop-statusline item except the folder.

| Upstream item | Now |
|---|---|
| Folder | Dropped |
| Git branch and state | Usage, This session (branch, worktree, ahead/behind, changed files). Read only while Usage is shown, every 30 s. |
| Session age | Band, right |
| Prompt count | Band, right (dropped below 640 px) |
| Cost | Band, right, with the per-model dropdown |
| Context meter | Band (tokens from 1250 px); Usage, This session |
| 5-hour meter and reset | Band (reset from 1100 px); Usage, This app row |
| Weekly meter and reset | Band, short `week N%` (from 900 px); Usage, This app row |
| Last-turn model | Usage, This session |
| Last-turn duration | Band (from 640 px); Usage, This session |
| Cache hit rate | Band; Usage, This session |
| Idle vs cache TTL | Band, warm or cold |
| Compactions | Usage, This session |
| Server-side tool use | Usage, This session |
| Subagents | Band count; Agents pane |
| Workflow runs | Band count; Agents pane; Usage line |
| 80% and 95% limit notifications | Unchanged |

## Before and after

Before (the owner's own screen, not committed because it shows real task titles):

- Usage: one block per `runtime / account` with every window on its own line, `plan unknown` in amber on most accounts, `No quota figures` on four accounts, `reset passed · stale`, spend caps as `api-key · 36500d · $spent / $cap`, and DeepSeek's over-cap week in the same grey as the others.
- Agents: every job of every session, newest first, titles starting with `[depth 1 of 2: …`, three lines of raw PowerShell paths as heartbeats on finished jobs, and a viewer relay listed next to its own job with the relay's Haiku model.

After, rendered from fixture data (dark theme approximation of the desktop renderer):

| Page | Screenshot |
|---|---|
| Band at 1400, 1000, 760 and 460 px | band.png ([redacted](../REDACTIONS.md)) |
| Band with the cost card open | band-cost.png ([redacted](../REDACTIONS.md)) |
| Usage at 480 px | usage.png ([redacted](../REDACTIONS.md)) |
| Agents, this session | agents.png ([redacted](../REDACTIONS.md)) |
| Agents, finished expanded | agents-finished.png ([redacted](../REDACTIONS.md)) |
| Agents, all sessions | agents-all.png ([redacted](../REDACTIONS.md)) |
| A csa job's details | [detail.png](screenshots/detail.png) |

The pages come from the mod's own hooks: `preview/render.mjs` runs `register()` against a stand-in engine with the fixtures in `preview/fixtures.mjs` and draws Box, Text, Button and Svg as HTML. Spacing steps and widths approximate the desktop renderer; they are not the app's exact metrics.

## Checks

2026-12-06, Windows build 26300, Claude Code 2.1.332, Node 24.19.0, TypeScript 5.9.3, playwright-cli 0.1.22. Base commit `0014d12` (main, 0.2.62).

| Command | Result |
|---|---|
| `claude plugin test .` on main | 26 tests across 2 files (not rerun here; count from the files) |
| `claude plugin test .` | `31 pass, 0 fail`, 31 tests across 2 files |
| `claude plugin validate .` | `Validation passed` |
| `tsc -p work/csa-panel/tsconfig.json --noEmit` (set up as in the 2026-12-06 note) | No diagnostics, exit 0 |

Claude commands ran with `CLAUDE_CONFIG_DIR` set to an empty scratch folder. The tests use fixture JSON and a mocked `process.run`; they start no jobs and read no account data. No Python changed, so no Python tests ran.

Preview, from the repository root (Git Bash):

```sh
node <typescript>/bin/tsc -p docs/research/2026-12-07-panel-v2/preview/tsconfig.json
node docs/research/2026-12-07-panel-v2/preview/render.mjs        # writes work/preview/html/*.html
(cd work/preview && python -m http.server 8765 --bind 127.0.0.1) &
playwright-cli resize 560 1250
playwright-cli goto http://127.0.0.1:8765/html/usage.html
playwright-cli screenshot --filename=work/preview/shots/usage.png
```

Band pages were shot at 1460×760, panes at 560 px wide.

SHA-256 of the inputs: `preview/fixtures.mjs` `16435702d2711c0b9b62dff13b741b1bb2199c03fb03e94b0ad7449374ab5597`, `preview/render.mjs` `9a6af95dfd167be347466771b0cc8625266352afaa21e80fb55147d7609ded5b`, `preview/shim.mjs` `bce6e01c75ff8d058a105f653187ddb3a93eae0d8863b5a0d3fb28d8e1adbda4`, `tests/csa-panel-fixtures.ts` `0c107d2222b1bd7cd38a418b75e3260b493bfaf93d01237508fe63ba349e392b`, copied `claude-code/index.d.ts` `ad883724884eacc0dd4466404f567f1a1216f757de9c50cca87276e7607bc1f2`.

## Prices

The mod shows the `cost.usd` and `cost.kind` that `csa jobs --json` reports and adds the session's own `$.session.usage()` cost. It holds no price table. Per-model prices and their sources belong to the `panel-data` branch, which computes `api_estimate` figures.

## Only a live check can confirm

- The desktop renderer's real spacing, the percent column widths and the hover on rows.
- `$.ui.view({ agentId })` opening a native agent's and a relay's transcript, and the wording of its `deny` reasons.
- That `$.session.id()` equals the `CLAUDE_CODE_SESSION_ID` csa records, so `csa jobs --session` finds this session's jobs.
- `csa usage --json --cached` and `csa jobs --json --session` once `panel-data` lands. Before that, the mod falls back to the plain jobs feed filtered by session and folder, and the Usage pane waits for the full read.
- Relay matching for relays spawned before the mod loaded (runtime plus start time).
