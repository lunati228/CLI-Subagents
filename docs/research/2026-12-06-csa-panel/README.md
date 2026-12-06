# csa status panel

## Prior art and feasibility

- George Liu's MIT-licensed desktop-statusline 0.2.1 already runs two local Git commands from the Claude Code engine and draws a desktop-only band. We vendor that band, including its `await next(e)` fix, from [upstream commit f7ae347](https://github.com/centminmod/claude-plugins/commit/f7ae347f190d4064a92321f98d96ac01583ab9af).
- Thomas Stagl's MIT-licensed cctop uses the host's timers and process API for its dashboard, drives agent actions from buttons, and keeps its polling out of the render hook. We used the API pattern with the existing csa JSON commands. No cctop code is included. [pane.tsx](https://github.com/tomstagl/cctop/blob/main/plugin/hooks/pane.tsx), [poller.ts](https://github.com/tomstagl/cctop/blob/main/plugin/hooks/poller.ts), [agents.tsx](https://github.com/tomstagl/cctop/blob/main/plugin/hooks/views/agents.tsx), [license](https://github.com/tomstagl/cctop/blob/main/LICENSE).
- The installed desktop mod declarations expose `EngineInterface.process.run(argv, ProcessRunInit)` returning `ProcessRunResult`. The call runs an executable without a shell. The declaration says CLI only, and the stock mod calls it from the Claude Code engine when the Desktop Code surface is attached. `FsReadCall` and `McpToolResult` cover file reads and connected MCP tools. Neither is needed for the two local commands. Native rows come from `AgentInfo` and the session from `EngineInterface.session.id()` and `.cwd()`. Buttons open `PaneOpenArgs` panes and `UiPane.isShown` controls fast polling. [Claude Code interface guide](https://code.claude.com/docs/en/plugins/mods/interface).

## Checks

2026-12-06, Windows build 26300, Claude Code 2.1.332, Node 24.19.0, Python 3.12.10. Vendor commit `60ff453`, pane implementation `babc2a2`. JSON fixture `tests/csa-panel-fixtures.ts` SHA-256 `200ac70d45a9c77247942e0d8bbd7d49f2bcbf23316d3ffbc64ef6a4292bce2f`.

| Command | Output excerpt |
|---|---|
| `claude.cmd plugin test <upstream-f7ae347-plugin-dir>` | `13 pass / 0 fail`, 13 tests across 1 file |
| `claude.cmd plugin test .` before implementing the panes | `13 pass / 3 fail`. The new tests expected the csa controls and a jobs read. |
| `claude.cmd plugin test .` | `21 pass / 0 fail`, 21 tests across 2 files |
| `claude.cmd plugin validate .` | `Validation passed`. The directory check still warns `ICON_MISSING`. |
| `tsc --project work/csa-panel/tsconfig.json --pretty false` (TypeScript 5.9.3) | No diagnostics, exit 0 |
| `$env:PYTHONPATH='src'; python -m unittest discover -s tests -t tests -p 'test_setup.py'` | `Ran 42 tests in 16.987s`, `OK` |

Claude commands ran with `CLAUDE_CONFIG_DIR` set to an empty scratch directory. The mod tests use fixture JSON and a mocked `process.run`, so they start no jobs and read no real account data. Type-check reproduction from the repository root in PowerShell:

```powershell
$source = "$env:USERPROFILE/.claude/local-plugins/desktop-statusline/.claude-plugin/types"
$scratch = 'work/csa-panel'
New-Item -ItemType Directory -Force "$scratch/api" | Out-Null
foreach ($package in 'claude-code','claude-code-tools','claude-code-mcp') {
    Copy-Item "$source/$package" "$scratch/api" -Recurse -Force
}
$config = Get-Content -Raw "$source/tsconfig.json" | ConvertFrom-Json
$config.compilerOptions.typeRoots = @('./api')
$config.include = @('../../hooks/**/*.ts','../../hooks/**/*.tsx','../../types/**/*.d.ts','../../tests/csa-*.ts')
$config | ConvertTo-Json -Depth 10 | Set-Content -Encoding utf8 "$scratch/tsconfig.json"
npm.cmd exec --cache "$scratch/npm-cache" --yes --package typescript@5.9.3 -- tsc --project "$scratch/tsconfig.json" --pretty false
```

The copied `claude-code/index.d.ts` SHA-256 was `ad883724884eacc0dd4466404f567f1a1216f757de9c50cca87276e7607bc1f2`.

## Before and after with fixture data

- The upstream band rendered three native rows and no csa data. With three native agents and one csa job, the band now counts four, shows three rows and opens the full list from the overflow button. A csa job within the first three rows shows its heartbeat in the band.
- The default pane shows the native list and the active job for this session. With the fixture's second active job and a recently finished job, switching to all jobs shows all three csa rows. Returning to the session scope hides the two extra rows.
- Upstream spawned zero csa processes. The combined mod starts one jobs read on desktop attach, makes zero extra csa reads across two turn completions, and refreshes the band-only view at 60 seconds. With the fixtures' pane shown, jobs refresh at 10 seconds and quota at 30 seconds. Hiding Quota stops its refreshes. The tests drive these checks with the mod runner's mock clock.
- The quota fixture shows 10% left, a 3d 11h reset countdown, and a $3.20 / $20.00 spend cap. The same fixture verifies a stale figure, a window with unknown figures and a reset that has passed.

## Desktop check

Load the updated plugin and CLI, disable the standalone statusline, and open the Desktop Code tab. Check that the engine finds `csa` on its own PATH, each band button opens its pane, and long pane lists scroll. Confirm session matching with a csa job launched in the tab and a second job from another session. The local tests cover rendering and timing through the mod engine, while those host behaviors require the app.

## Second round design and API check

The band is for changing information that helps decide what to do next. Context and account meters come first, with their existing theme colors and responsive sizing. One action row uses host buttons and dim cache metadata, with spacing from the existing band. Use the same native pane surfaces and reserve bold text for pane sections. Job names are the navigation targets in Agents, and the same pane carries a Back action, explicit loading and failure states, and a manual Refresh for the job detail.

The Desktop Tasks pane opens the built-in subagent side pane. The installed declaration for `EngineInterface.ui.view(view: SiteView): Promise<UiViewResult>` switches the **main transcript** and routes the next prompt to that agent. `PaneOpenArgs` has no agent ID or built-in pane target. cctop calls the transcript switch from a button. The mod API does not expose a Desktop subagent side-pane action. [Desktop background tasks](https://code.claude.com/docs/en/desktop#watch-background-tasks), [mod render sites](https://code.claude.com/docs/en/plugins/mods/reference#render-sites), [cctop pane implementation](https://github.com/tomstagl/cctop/blob/main/plugin/hooks/pane.tsx).

`SessionUsage.rateLimits` supplies app-side `SessionRateLimit` windows with percent used and ISO reset times. The companion `usage-feeds` branch supplies all configured seats and spend caps as JSON. `csa peek <job> --json` already exposes state, recent tool calls, activity, last note and last message through `peek.snapshot`.

### Band items before and after

| Before (`1ff6021`) | After (`9a5f822`) |
|---|---|
| Folder, Git branch, worktree and changes | Removed, along with two Git processes per native snapshot |
| Session age, prompt count and estimated cost | Session section in Usage |
| Last-turn model, duration, cache hit, server tools and compactions | Session section in Usage |
| Prompt-cache idle time mixed into turn details | Cache idle indicator alongside the controls, with a cold state at the configured TTL |
| Context and Claude plan meters | Top meter group. At narrow widths the plan meters stack and the secondary text moves to Usage when it would crowd the bars. |
| Agents button, up to three agent rows, overflow button and workflow rows | One active subagent button. The pane shows individual native agents, tracked workflow agents and csa jobs. |
| Quota button | Usage button. Its pane starts with **Claude · this app**, followed by configured csa accounts and spend caps. |

With four active agents, the band has two controls instead of six. The 26-column fixture keeps all three meters and the cold-cache state. The mock clock records one jobs process at attach, zero extra processes during two turn completions, and no peek until a job is clicked. Each open or manual refresh issues one peek for the selected job. The account fixture shows six seat rows, including the app, and two spend caps.

### Second round verification

2026-12-06, same API snapshot and tools as above. Fixture SHA-256 `0c107d2222b1bd7cd38a418b75e3260b493bfaf93d01237508fe63ba349e392b`. Reviewed the diff for preserved native alerts, pane state transitions, argv construction, stale readings and hot reloading.

| Command | Output excerpt |
|---|---|
| `claude.cmd plugin test .` before / after | `21 pass / 0 fail` → `26 pass / 0 fail`, 2 files |
| `claude.cmd plugin validate .` | `Validation passed`, catalog warning `ICON_MISSING` |
| `tsc --project work/csa-panel/tsconfig.json --pretty false` | `tsc --noEmit: exit 0`, no diagnostics |
| `$env:PYTHONPATH='src'; python -m unittest discover -s tests -t tests -p 'test_setup.py'` | `Ran 42 tests in 16.066s`, `OK` |
| `test_watch_peek.py` via unittest discovery with the fixture temp directory shortened | `Ran 22 tests in 22.779s`, `OK` |

The initial peek suite had three failures from `FileNotFoundError` on an overlong Windows fake transcript path under the sandbox temp directory. The rerun kept `PYTHONPATH=src` and set `tempfile.tempdir` to the absolute path of `work/csa-panel/py` before calling unittest discovery. No Python source or fixture setup changed.

### Decisions to confirm

- The count covers running, pending or waiting work in the current session, including tracked workflow agents. Idle and completed native agents remain in the pane. **Show all jobs** broadens the pane.
- Job detail reads on open and on **Refresh**. `peek` scans a job's event log, so the detail view avoids automatic rereads.
- Native rows have no open action in the mod pane. The Desktop Tasks pane remains the route to the built-in subagent side pane.

The live check still needs the real Desktop renderer at wide and narrow widths, pane scrolling and keyboard focus, a DeepSeek job with live peek output, and a comparison of the app row and csa seat rows to their real account readings.
