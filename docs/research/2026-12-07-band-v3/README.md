# Desktop status band and Spend

> Redacted on 2026-12-10: screenshots that showed the maintainer's own spend or account names were removed, so some file names below no longer have a file. See [REDACTIONS.md](../REDACTIONS.md).

Measured on 2026-12-07 (local time) on the test PC, Windows build 26300. Base `83eca38` (0.2.63). Band and Spend `84c12fd` and `af520f0`, Agents `f7d084d`, on `band-v3`. Claude Code 2.1.332, Node 24.19.0, TypeScript 5.9.3, Python 3.12.10 and playwright-cli 0.1.22.

## What carried over

The installed desktop-statusline 0.2.0 put session facts at the right edge of a full-width row. It drew context on a row of its own, fitted the plan meters side by side when possible, and put activity and agents below. Its meter fitter used `bodyColumns × 12.5 × 0.95`, 15 px per Box cell, 13 px per estimated detail character, and 60–180 px SVGs. The 0.2.63 csa band wrapped one nested group into four lines at the left of the live capture. The revised band uses three rows: context and session, 5-hour and weekly, then cache and actions. The context and 5-hour tracks start at the same left position. The three rows stay in place as the band narrows.

| Original desktop-statusline item | In csa status |
|---|---|
| Folder name and icon | Removed at the owner's request. |
| Branch, worktree marker, ahead/behind, changed count | Usage → This session. The branch and worktree state remain available without a folder path in the band. |
| Session age, prompts and cost | Top right, alongside context. All three fit at 691 px. |
| Context bar, percent and used/window tokens | One equal-width track alongside the plan meters. The token figures travel with it and still use the auto-compaction window when configured. |
| 5-hour and weekly bars and reset times | Both app-seat windows use increasing fill and percent used. They share the second row, with the same track width as context. Resets appear from 58 cells and throughout Usage. At narrower widths the band drops resets, prompts and cache timing before shortening the bars. |
| Meter palette and accessible labels | The upstream 80% amber and 95% red thresholds apply to fills and values, with the csa blue and neutral track for other values. SVG descriptions give the window or context name and percent used. The original source has SVG descriptions and reset text, with no custom tooltip for these meters. |
| Last turn, model, cache hit, idle and cache TTL | Cache groups the hit rate, elapsed time and idle duration in the band. The last turn's model is in Usage → This session. A hit below 50% or a cold cache still gets a warning. Idle time is hidden during a running turn. The existing five-minute or one-hour TTL applies. |
| Compactions and server tools | Usage → This session shows the compaction count and last token change, plus last-turn server tool counts. |
| Up to three active agent lines, plus an overflow count | A count button opens Agents, where running and finished rows have human-readable status. The native agent or matched viewer opens its transcript. A csa job without a viewer opens its detail pane. A viewer and its job count once. |
| Workflow ID, active count and done/failed counts | Agents keeps the active count, agent descriptions and done/failed counts. The raw run ID stays out of the visible heading. Usage shows the workflow summary. |
| Quota notifications at 80% and 95%, with reset times | The existing notification and toast fallback remain in place. |

When both mods produce a Desktop row, csa removes the standalone desktop-statusline row from the AbovePrompt list. It keeps other plugin rows and yields to surveys. That keeps the original installation usable on its own and leaves one set of gauges when both are installed.

### Panes

- **Spend** opens from the rightmost amount through the same pane API as Agents and Usage. It shows the combined chat total, then one row per model. Mixed costs read inline, for example “$0.43 API estimate + $0.41 billed.” Missing costs name the source and count. They appear alongside the model if it has no amount, or as an indented note under its amount. The app's session figure already includes its native agents. Spend adds completed csa jobs and transitive helpers, with a note about subscription estimates.
- **Usage** reads the cached account snapshot on open, refreshes in the background on the existing five-minute schedule and keeps the manual Refresh button. Its rows and closest-to-limit summary now use percent used, matching Claude's Plan usage limits and the band. Expired windows show the muted `refreshing` state. When only the app's own limits are available, the pane can show them immediately. A failed csa read still has an unavailable message. Spend caps and the session facts remain below the quota table.
- **Agents and job detail** retain This session and All, running and finished order, relay matching and peek/refresh. In 0.2.63 the title was plain text. The press belonged to a trailing button, which sat beyond the long title in the cropped live row. The title now has the press handler and a two-line wrap limit. Heartbeats have the same line limit. The direct title press opens a viewer transcript when one exists or the current job's details when it does not. The workflow heading omits its raw ID.
- A continuation uses the follow-up as its worker prompt and inherits its original task title. For legacy records, the jobs feed walks the recorded continuation links back to the original task while the records exist. For new jobs it stores the title separately. The title picker prefers an explicit Markdown “Task” heading and removes routing depth lines and heading markers. The feed turns csa tool calls into actions such as “messaging the manager,” “waiting for a helper” and “starting a helper.”

At the base commit `csa jobs --json --session ID` returns active jobs, and adding `--all` returns at most 20. The mod now asks for `--all --session ID`, which returns the complete scoped history by default. An explicit `--limit` still applies and unscoped `--all` keeps the 20-row default.

## Calibration and screenshots

The supplied live crop is **691 × 293 device pixels**. Its two SVG tracks span 80 and 60 pixels across the center scanlines (original SVG widths 64 and 48). Their ends and the rounded edges give an effective **1.25 device pixels per CSS pixel**. The baseline screenshot has a 4 px left gutter, 197 × 35 px for “No subagents running,” and 73 × 35 px for “Usage.” The fixture comparison reproduces those three measurements with 3.2 CSS px gutters, 14 px Segoe UI body text and 28 CSS px button height. It samples the live background and button fills at RGB (37, 37, 37) and (69, 69, 69).

The crop does not expose the engine's exact `bodyColumns`. The harness uses the original fitter's 12.5 device px per column, equivalent to 10 CSS px at this scale. It rounds down after subtracting the gutters. The shipped code works in reported cells and the preview applies the same cell cutoffs. The known SVG dimensions and button sizes establish visual scale independently of the column estimate.

### Original desktop-statusline and revised csa band

The harness compiles the installed original hook and passes the same session, limits, last turn and native agents to both implementations. At 700 px the original uses a separate row for each plan window. At medium and wide widths it puts the windows side by side. csa keeps them on its second row at all three widths and adds jobs to the app's cost and agent counts.

| Outer width | Original desktop-statusline | Revised csa band |
|---|---|---|
| 700 px | Original at 700 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | csa at 700 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) |
| 1000 px | Original at 1000 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | csa at 1000 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) |
| 1400 px | Original at 1400 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | csa at 1400 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) |

The revised band measures **three 120 px tracks** at 691, 700, 1000 and 1400 device px. Each track is 96 CSS px, exactly twice the 5-hour track in the supplied live crop. The capture also checks 400, 435, 465, 483 and 2000 px. The row count stays at three, and tracks shorten below 38 reported cells after optional details have dropped out. The Playwright check found no clipped text or horizontal overflow in these csa fixtures and checked keyboard focus for Spend, Agents and Usage at 700 px.

- Live csa 0.2.63 and revised fixture at 691 px ([redacted](../REDACTIONS.md)). The after render uses the supplied percentages, cache hit, turn duration, age, prompt count and cost. It supplies 284k / 400k as the fixture token figures for 71%.
- Spend at 480 px ([redacted](../REDACTIONS.md)). Haiku has two labeled amounts on one row. Missing costs appear next to their model or beneath its priced amount.
- [Continued job](screenshots/agents-continued.png) and [details from clicking its title](screenshots/agents-detail.png). The 582 × 271 px live crop set the preview width. Playwright rounded the saved image to 583 px. The fixture job has a long title, no viewer and a manager-message heartbeat. The title fits in two lines and its actual mod handler opens the fixture detail view.

Original live band crop ([redacted](../REDACTIONS.md)) · [Measured browser geometry](layout.json)

## Checks

| Command | Observed result |
|---|---|
| `claude.cmd plugin test .` at base | `31 pass`, `0 fail`, 31 tests across 2 files |
| `claude.cmd plugin test .` | `35 pass`, `0 fail`, 35 tests across 2 files |
| `claude.cmd plugin validate .` | `Validation passed`, existing `ICON_MISSING` catalog warning |
| `tsc --project work/band-v3/tsconfig.json --noEmit --pretty false` | Exit 0, no diagnostics |
| `PYTHONPATH=src python -m unittest discover -s tests -t tests -p test_json_feeds.py` | 14 tests, `OK` |
| `PYTHONPATH=src python -m unittest discover -s tests -t tests -p test_watch_peek.py` | 22 tests, `OK` with `TMP` and `TEMP` set to the shorter `work/t` path. Three fake CLI cases failed with the default Windows temp path before the rerun. |
| playwright-cli fixture capture | Three 120 px tracks at each requested width and in the matching live comparison. No clipped text or horizontal overflow in the measured csa rows. |

[Recorded test and validation output](checks.txt)

From the repo root in PowerShell, use an empty config directory and the Desktop types from the installed upstream plugin. The commands below start no jobs.

```powershell
$scratch = 'work/band-v3'
$upstream = "$env:USERPROFILE/.claude/local-plugins/desktop-statusline"
$source = "$upstream/.claude-plugin/types"
$proof = 'docs/research/2026-12-07-band-v3'
New-Item -ItemType Directory -Force "$scratch/claude", "$scratch/api", "$scratch/shots", "$scratch/upstream", 'work/t' | Out-Null
$env:CLAUDE_CONFIG_DIR = (Resolve-Path "$scratch/claude").Path
claude.cmd plugin test .
claude.cmd plugin validate .
foreach ($package in 'claude-code','claude-code-tools','claude-code-mcp') {
    Copy-Item "$source/$package" "$scratch/api" -Recurse -Force
}
$config = Get-Content -Raw "$source/tsconfig.json" | ConvertFrom-Json
$config.compilerOptions.typeRoots = @('./api')
$config.include = @('../../hooks/**/*.ts','../../hooks/**/*.tsx','../../types/**/*.d.ts','../../tests/csa-*.ts')
$config | ConvertTo-Json -Depth 10 | Set-Content -Encoding utf8 "$scratch/tsconfig.json"
npm.cmd exec --cache "$scratch/npm-cache" --yes --package typescript@5.9.3 -- tsc --project "$scratch/tsconfig.json" --noEmit --pretty false
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -t tests -p test_json_feeds.py
$env:TMP = (Resolve-Path 'work/t').Path
$env:TEMP = $env:TMP
python -m unittest discover -s tests -t tests -p test_watch_peek.py
Copy-Item "$upstream/hooks/register.tsx" "$scratch/upstream/register.tsx"
npm.cmd exec --cache "$scratch/npm-cache" --yes --package typescript@5.9.3 -- tsc --project "$proof/preview/tsconfig.json"
npm.cmd exec --cache "$scratch/npm-cache" --yes --package typescript@5.9.3 -- tsc --project "$proof/preview/tsconfig.upstream.json"
node "$proof/preview/render.mjs"
$preview = (Resolve-Path "$proof/preview").Path
Push-Location $scratch
$server = Start-Process python.exe -ArgumentList '-m','http.server','18765','--bind','127.0.0.1','--directory','html' -WindowStyle Hidden -PassThru
try {
    Invoke-WebRequest -UseBasicParsing http://127.0.0.1:18765/band-700.html | Out-Null
    playwright-cli.cmd -s=csa-band-v3 open http://127.0.0.1:18765/band-700.html --config="$preview/playwright.json"
    playwright-cli.cmd -s=csa-band-v3 --raw run-code --filename="$preview/capture.js"
} finally {
    playwright-cli.cmd -s=csa-band-v3 close
    Stop-Process -Id $server.Id
    Pop-Location
}
```

### Input hashes (SHA-256)

| Input | SHA-256 |
|---|---|
| `screenshots/before-live.png` | `a496994405dfae25bf312466043aa80a5590c2a567b30e204d69a1df0a9cb826` |
| v2 `preview/fixtures.mjs` | `16435702d2711c0b9b62dff13b741b1bb2199c03fb03e94b0ad7449374ab5597` |
| v2 `preview/shim.mjs` | `bce6e01c75ff8d058a105f653187ddb3a93eae0d8863b5a0d3fb28d8e1adbda4` |
| v3 `preview/render.mjs` | `35fff7587c19dbf7b07b4109d417740104d69e761d28bc515140da4cf6db3c6e` |
| v3 `preview/capture.js` | `86ab24a77aefa398025fc690119f235a02f89e9c6c90f42ce31aa5b456e3a317` |
| Live Agents crop `5.png` | `d9186bfcfcf7aac4f9b37662ea6e30b70a95527b8dad5fe386b3b7f00d9284da` |
| Upstream `claude-code/index.d.ts` | `ad883724884eacc0dd4466404f567f1a1216f757de9c50cca87276e7607bc1f2` |
| Upstream `hooks/register.tsx` | `81dcad03a195ffc5a73a03c78c5c99c9b01b1dc4b06cb4388da982d9a6f49490` |

## Decisions to confirm in the app

- The Usage pane uses percent used for every account. This keeps the app seat's number consistent across surfaces.
- Confirm the real Desktop host's cell count and three-row layout with a pane docked and with both plugins enabled. Check the native title button's two-line wrapping and click a long continued job title to open its details. Click a viewer-backed title to verify transcript navigation. The app also determines pane placement, focus, closing and the current chat's match to the csa session ID.
- Use the csa CLI from the same commit for the live check. The 0.2.63 binary caps scoped history at 20, uses continuation prompts as titles and emits raw csa tool names in the heartbeat.
- Claude's Mod API gives a single dollar total for the main conversation plus cost for native agents. It has no historical dollar split for the main conversation across model switches. After the mod observes a switch, Spend keeps that amount under “Main conversation” and still itemizes native agents and csa jobs. Figures from before the mod attached depend on the host's session ledger.
