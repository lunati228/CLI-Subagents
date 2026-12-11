# Desktop status band: type tiers and column grid

> Redacted on 2026-12-10: screenshots that showed the maintainer's own spend or account names were removed, so some file names below no longer have a file. See [REDACTIONS.md](../REDACTIONS.md).

Measured on 2026-12-08 on the test PC, Windows build 26300. Base `68bf5b0` (0.2.66), code change `8455825` on `band-v5`. Claude Code 2.1.332, Node 24.19.0, TypeScript 5.9.3, playwright-cli 0.1.22.

The owner liked the band's content in 0.2.66 but found it "a bit chaotic". This pass changes only how it looks: sizes, weights, text colours, spacing, alignment and track sizes. The three rows, every item, their order and their data stay as they were. Only `hooks/csa-status/views.tsx` changed.

## Before and after at the live width

The live shot is `screenshots/live-0.2.66.png` (975 × 195 device px, 125% scale). The preview reproduces it from fixture data with the shot's own values.

| Live 0.2.66 | Preview of 0.2.66 | After |
|---|---|---|
| Live band in 0.2.66 (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Preview of the 0.2.66 band (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Band after this change (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) |

Loading at the same width: [before](screenshots/before-live-loading.png), [after](screenshots/after-live-loading.png).

## What changed, and the UI engineering rule behind each

| Change | Values | Rule (ui-engineering, Part 2) |
|---|---|---|
| Three type tiers held mostly by weight and colour | value: `heading` (18 px), semibold, primary, tabular · label: `body` (14 px), regular, dimmed · meta: `footnote` (12 px), regular, dimmed | "Weight and color do more hierarchy work than size"; "Flat hierarchy" under Avoid. The percentages drop from `title` (22 px) to `heading`: the band is a status strip under the prompt, so the figures lead without shouting. |
| Labels demoted | "Context", "5h", "Week", "Cache" go from medium to regular weight | Labels are the secondary tier; values lead. |
| Percent and "used" read as one unit | `8% used`: "used" sits in the meta tier on the value's baseline, inside a fixed value column | Type scale and tiers; tabular numbers for dynamic figures. |
| One column grid for every meter row | label column 7 cells, track, value column 10 cells ("100% used"), meta column | "Inconsistent spacing" and "Monotone layout" under Avoid; Proportions speak. Token count and both reset texts start on the same x (341 px at the live width, 347 at 1000, 548 at 1400). |
| "Week" starts on a column shared with the row above | with resets shown: the 50% line, where the session figures in row 1 also start (493 px live, 500 at 1000, 700 at 1400) · between the compact and resets widths: the meta column under the token count (327 px at 700) | Shared grid; nothing starts at an arbitrary x. |
| Cache figures start where the tracks start | "100% hit" at x = 99 live, the tracks' left edge | Shared grid. "100% hit" moves up from footnote to body semibold so it reads as this row's value. |
| Equal, thicker tracks | 10 CSS px (was 8), all three the same width from one budget | Proportions; bars equal width. |
| One spacing unit | `xs` (8 px) between every item inside a meter, `sm` between rows, a 16 px gutter budgeted before the second half | "Spacing. Pick a base unit (4 or 8px), use multiples only." |
| Symmetric vertical padding | band padding moved to the top (`sm`, 8 px) | "Padding. Symmetrical". The host card sits more space under the band than above it (live: buttons 20 px from the top edge, 30 px from the bottom). With the padding on top the preview measures 22 px above and 24 px below. |
| Right edge | cost button and Usage end on the same x (963 px live, 990 at 1000) at a 35 px height | Right column alignment, consistent control heights. |
| Colour only for meaning | the amber subagent count, the warning and danger tones on tracks and percentages, and a cache hit under 50% stay; nothing else is coloured | "Gradients and color for decoration" and "Multiple accent colors" under Avoid. |

Not changed: the panes, `data.ts`, `register.tsx`, Python, the presses and the loading logic.

## Widths and states

| Outer width | Loaded | Loading | Track width (device px) |
|---|---|---|---:|
| 700 px | Loaded at 700 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Loading at 700 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | 128 |
| 1000 px | Loaded at 1000 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Loading at 1000 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | 148 |
| 1400 px | Loaded at 1400 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | Loading at 1400 px (screenshot removed on 2026-12-10: it showed the maintainer's own spend or account names) | 349 |

The same widths before this change: `screenshots/before-*.png`. All three meters at 100%: [after](screenshots/after-full-meters.png), [before](screenshots/before-full-meters.png).

The Playwright capture (`preview/capture.js`) checks every page at 320, 400, 700, 1000 and 1400 px: three rows, three tracks, no clipped label, no overflow, the highlighted subagent count, identical row, track and button rectangles between loaded and loading, the same rows on the first render, and tab order Spend, Agents, Usage. Both variants passed. The geometry is in [layout-before.json](layout-before.json) and [layout-after.json](layout-after.json); the column positions quoted above came from the rendered spans of the same pages.

Squint test, after: the four values are the brightest, heaviest marks; labels and meta recede to the same dimmed grey; the only colour is the amber count and the bar fills. Nothing is larger than 18 px.

## Preview calibration

This folder's harness reuses the band-polish calibration (1.25 scale, 7.5 px cells, the mod API's spacing steps and type sizes) with one correction: the card's padding above and below the band. Measured on `live-0.2.66.png`, the buttons sit 20 device px below the card's top edge and 30 px above its bottom; the band-polish card gave 11 and 16. With `PAD_TOP = 9` and `PAD_BOTTOM = 19` CSS px the 0.2.66 preview measures 19 and 29.

## Checks

- `claude plugin test .`: **39 pass, 0 fail, 39 tests across 2 files**. No test needed changing.
- `claude plugin validate .`: passed, with the existing `ICON_MISSING` catalog warning.
- TypeScript 5.9.3 (`tsc --noEmit` over `hooks`, `types` and `tests/csa-*.ts` with the Desktop types): zero diagnostics.

[Recorded output](checks.txt). Both plugin commands ran with `CLAUDE_CONFIG_DIR` set to an empty scratch folder.

## Commands

From the repo root in PowerShell:

```powershell
# Screenshots and layout checks, before (merge base with main) and after
powershell -NoProfile -ExecutionPolicy Bypass -File docs/research/2026-12-08-band-final/preview/run.ps1

# Tests and type check
$scratch = 'work/band-final'
$source = "$env:USERPROFILE/.claude/local-plugins/desktop-statusline/.claude-plugin/types"
$env:CLAUDE_CONFIG_DIR = '<empty scratch folder>'
claude.cmd plugin test .
claude.cmd plugin validate .
New-Item -ItemType Directory -Force "$scratch/api" | Out-Null
foreach ($package in 'claude-code','claude-code-tools','claude-code-mcp') { Copy-Item "$source/$package" "$scratch/api" -Recurse -Force }
$config = Get-Content -Raw "$source/tsconfig.json" | ConvertFrom-Json
$config.compilerOptions.typeRoots = @('./api')
$config.include = @('../../hooks/**/*.ts','../../hooks/**/*.tsx','../../types/**/*.d.ts','../../tests/csa-*.ts')
$config | ConvertTo-Json -Depth 10 | Set-Content -Encoding utf8 "$scratch/tsconfig.json"
npm.cmd exec --cache "$scratch/npm-cache" --yes --package typescript@5.9.3 -- tsc --project "$scratch/tsconfig.json" --noEmit --pretty false
```

`run.ps1` builds `hooks/csa-status` with Node's type stripper (`preview/build.mjs`), renders fixture pages (`preview/render.mjs`), serves them on 127.0.0.1:18766 because playwright-cli blocks `file:` URLs, and runs `preview/capture.js`. It downloads nothing.

| Input | SHA-256 |
|---|---|
| `screenshots/live-0.2.66.png` | `e96a0d8969ee8dcdd42c4ade011d4b66144735862cc5f9ccb70cdd667892cad2` |
| `preview/build.mjs` | `410c03e495cf92b16ac62901561eaa37af4ebc4da06f56f1232c3b2df2a09806` |
| `preview/render.mjs` | `dc4b101965b7c3e3491698b2fbd2f2f46565dda29ba77200973bd3fbeab5e633` |
| `preview/capture.js` | `e08c84fb7729038e22efd4dd8341cc6b1019e841dc08b28a0086a609d561fcc2` |
| `preview/run.ps1` | `ead5b2f241fa21a7259cb7a3e4acaf9f98ee2c54ee75d9d0a1da06074a600a06` |
| `claude-code/index.d.ts` (Desktop types) | `ad883724884eacc0dd4466404f567f1a1216f757de9c50cca87276e7607bc1f2` |

## Live check

The preview approximates the host. Only the app can confirm: the real `heading` and `footnote` sizes and the dimmed colour at 125%, whether the 7.5 px cell estimate holds (it sets the label and value columns, so a different cell width shifts the meta column), the card's own padding with the band's padding moved to the top, and the 10 px track rendering. Check the 700 px case (between the compact and resets widths) beside a docked pane, and a loading state on reopen.
