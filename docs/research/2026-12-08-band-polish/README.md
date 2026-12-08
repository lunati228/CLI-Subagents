# Desktop status band polish

> Redacted on 2026-12-10: screenshots that showed the maintainer's own spend or account names were removed, so some file names below no longer have a file. See [REDACTIONS.md](../REDACTIONS.md).

Measured on 2026-12-08 on the test PC, Windows build 26300. Base `ab4d1c0` (0.2.65), implementation `4f93d23` on `band-v4`. Claude Code 2.1.332, Node 24.19.0, TypeScript 5.9.3 and playwright-cli 0.1.22.

## What changed and which UI engineering rules drove it

The band serves someone checking context, usage and active subagents while composing the next prompt. Context and quota percentages lead with larger type. The active count gets the amber accent inside the existing Agents button. The host supplies the neutral card, native buttons, typography and theme.

| UI engineering rule | Applied to the band |
|---|---|
| Design from references and check responsive widths | Measured the live label slot, tracks and controls at 125%. Labels keep their full words at every tested width. On tight widths the track budget shrinks first and secondary details step down. |
| Use the system scale for density and spatial rhythm | Kept the three existing row groups. `xs` keeps a meter, its label and its value together. `sm` separates rows, with equal `xs` vertical padding above and below. Quota meters each get half the band. |
| Establish hierarchy through size, weight and color | Labels use medium body text where it fits. The primary percentages use the mod API's largest text token, `title`, at the requested widths. At narrow widths they step down to heading or body. Resets, token counts and the “used” unit are secondary. |
| Reserve the loaded layout and give empty states a clear meaning | The first render shows all three rows and empty tracks. Missing rate limits show muted ellipses while awaiting a report. A missing individual limit after the other arrives shows a dash. The cache always has a place and reads “Cache —” when there is no turn data to show. |
| Reuse accessible controls and keep color from carrying meaning alone | The existing Agents button uses a separate bold, tabular number in the host's semantic `warning` color. Its full text names the count and its action. The zero state is muted. The controls retain their keyboard order and focus behavior. |
| Check contrast and the rendered states | The preview amber `#eca82e` measures 7.45:1 against the sampled card and 4.66:1 against the resting button. The native theme resolves the semantic color in the app. The capture checks aligned rows, full labels, loaded and loading states, and a fixture with all three meters at 100%. |

## Calibration and comparison

Both live cards are **960 device px** wide and have **940 px** of content between the 10 px side insets. The loaded live image is 1007 × 180 px with the card starting at (30, 24). The loading image is 990 × 137 px with the card starting at (13, 19). The old 96 CSS px tracks span 120 device px, which gives the preview's 1.25 scale. In both shots, 57 device px separate the label's starting position from the track. Subtracting the measured ~10 px horizontal gap leaves about 47 px for the old five-cell label slot, an estimated 7.5 CSS px per cell. The matched fixtures use that estimate for Box cells and `bodyColumns`. They reproduce the resting native button sizes of 197 × 35 px for “No subagents running,” 73 × 35 px for “Usage,” and 85 × 35 px for the displayed costs.

| State | Live 0.2.65 | Matched preview |
|---|---|---|
| Limits loaded, no cache data | Live band with clipped Context and missing cache (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Polished loaded band with larger percentages and Cache dash (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) |
| Limits loading | Live band with the quota row absent (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Polished loading band with three rows and placeholder tracks (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) |

The previous track at this width measured 120 × 8 device px. The matched preview measures **155 × 10 px**. In the live shots the Usage button moves 35 px between loading and loaded, measured relative to each card's top edge. In the matched previews its relative y-coordinate is 107 px in both states. The mock fixture exercises the registered hooks. It uses the two shots' own visible values when matching them. The examples below use a separate fixture with the described third shot's cache hit and turn duration, plus three running subagents to show the highlight.

| Outer width | Loaded | Loading | Track width |
|---|---|---|---:|
| 700 px | Loaded at 700 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Loading at 700 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | 129 px |
| 1000 px | Loaded at 1000 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Loading at 1000 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | 174 px |
| 1400 px | Loaded at 1400 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Loading at 1400 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | 375 px |

The Playwright check measured identical row, track and control rectangles between the two states at each width, including 320 and 400 px. It also checked the first render before any session snapshot, and tab order through Spend, Agents and Usage. [Recorded geometry](layout.json)

## Checks and commands

- `claude.cmd plugin test .` passed **39 tests across 2 files**, 0 failures.
- `claude.cmd plugin validate .` passed with the existing `ICON_MISSING` catalog warning.
- TypeScript 5.9.3 reported zero diagnostics. The patch changes TypeScript, tests and proof files.

[Recorded test and validation output](checks.txt)

Run from the repo root in PowerShell. Use an empty scratch Claude config and the Desktop types from the installed original statusline. The renderer uses fixture data.

```powershell
$scratch = 'work/band-polish'
$proof = 'docs/research/2026-12-08-band-polish'
$source = "$env:USERPROFILE/.claude/local-plugins/desktop-statusline/.claude-plugin/types"
New-Item -ItemType Directory -Force "$scratch/claude", "$scratch/api", "$scratch/shots" | Out-Null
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
npm.cmd exec --cache "$scratch/npm-cache" --yes --package typescript@5.9.3 -- tsc --project "$proof/preview/tsconfig.json"
node "$proof/preview/render.mjs"
$preview = (Resolve-Path "$proof/preview").Path
$browser = (Resolve-Path 'docs/research/2026-12-07-band-v3/preview/playwright.json').Path
Push-Location $scratch
$server = Start-Process python.exe -ArgumentList '-m','http.server','18765','--bind','127.0.0.1','--directory','html' -WindowStyle Hidden -PassThru
try {
    Invoke-WebRequest -UseBasicParsing http://127.0.0.1:18765/loaded-700.html | Out-Null
    playwright-cli.cmd -s=csa-band-polish open http://127.0.0.1:18765/loaded-700.html --config="$browser"
    playwright-cli.cmd -s=csa-band-polish --raw run-code --filename="$preview/capture.js"
} finally {
    playwright-cli.cmd -s=csa-band-polish close
    Stop-Process -Id $server.Id
    Pop-Location
}
```

| Input | SHA-256 |
|---|---|
| Live loaded screenshot `6.png` | `1a58de226666cb5ef1ad3b0f6f8b19556900398ac290c3464b297eeb5b39b267` |
| Live loading screenshot `7.png` | `2500073f74fe75127e79a63de06de003410d3e4d105a1316d7c224f06637e62c` |
| `preview/render.mjs` | `2962289b3546601700aa58d26773b2c0ac7769f648e8ea9018700f308b91564d` |
| `preview/capture.js` | `520e526d1f17fc5fa454af092506697494b0fde8d50bceb8bb0a34981ef52ceb` |
| `claude-code/index.d.ts` | `ad883724884eacc0dd4466404f567f1a1216f757de9c50cca87276e7607bc1f2` |

## Live check

Confirm the app's reported cell count and its actual text and theme rendering at 125%, including the highlighted count on hover and focus. Reopen or attach to a chat while limits are still loading and check the row height beside a docked pane. The app supplies those native metrics, and the fixture can measure only its calibrated approximation.
