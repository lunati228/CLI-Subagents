# Usage pane refresh and account order

> Redacted on 2026-12-10: screenshots that showed the maintainer's own spend or account names were removed, so some file names below no longer have a file. See [REDACTIONS.md](../REDACTIONS.md).

Measured on 2026-12-07 on the test PC, Windows 11 build 26300. Base `07aaf2b` (0.2.64). CLI `22d8a2e` and Desktop mod `71d4843`, both on `usage-order`. Claude Code 2.1.332, Python 3.12.10, Node 24.19.0, TypeScript 5.9.3 and Playwright CLI 0.1.22.

## CLI seat

The old feed built the seat's row from `claude-usage.json`, where the runner saves rate-limit events received during jobs. The refresh scanned Codex rollouts and called Antigravity's usage command. Claude stayed at the last job's reading until another event arrived or the window passed its reset. Refreshing the shared snapshot could therefore give an old Claude percentage a new page timestamp.

Before, from the installed `csa usage --json --cached`, with the row reduced to its usage fields. The projection shows the missing `checked_at` as `null`.

```json
{
  "source": "claude rate-limit event",
  "updated_at": 1796508644,
  "checked_at": null,
  "windows": [
    {"name": "5h", "group": null, "left_percent": null, "resets_at": 1796512800, "reset_passed": true},
    {"name": "week", "group": null, "left_percent": 10.0, "resets_at": 1796907600}
  ]
}
```

After, from this branch's `csa usage --json`, with the real account config and the csa state directory redirected to scratch. A subsequent `--cached` returned the same fields.

```json
{
  "source": "claude /usage",
  "updated_at": 1796616193,
  "checked_at": 1796616193,
  "check_failed": false,
  "windows": [
    {"name": "5h", "group": null, "left_percent": 100, "resets_at": null},
    {"name": "week", "group": null, "left_percent": 0, "resets_at": 1796907540},
    {"name": "week", "group": "Fable", "left_percent": 66.0, "resets_at": 1796907540}
  ]
}
```

The probe uses the configured primary seat's `CLAUDE_CONFIG_DIR` and passes `/usage` as a literal argument. It sets `MSYS_NO_PATHCONV=1` for Git for Windows and disables session persistence, tools, MCP and settings sources. Releases older than 2.1.178 are skipped because they can send the slash command to the model. The JSON result has to report zero turns and zero cost before csa accepts it. [UsageDeck's version guard and subprocess implementation](https://github.com/CallMeLewis/UsageDeck/blob/main/src/UsageDeck.Infrastructure/Providers/Claude/ClaudeUsageProvider.cs), [Claude CLI probe in issue #220](https://github.com/melodic-software/claude-code-account-rotation/issues/220)

```text
claude.cmd -p /usage --output-format json --no-session-persistence --strict-mcp-config --tools "" --setting-sources ""
exit: 0
subtype: success
is_error: false
num_turns: 0
total_cost_usd: 0
Current session: 0% used
Current week (all models): 100% used · resets Dec 10, 1:59pm (<time zone>)
Current week (Fable): 34% used · resets Dec 10, 1:59pm (<time zone>)
```

The probe allows two seconds for the version check and seven for usage. The plan cache lives apart from the runner's quota events. Successful readings are reused for three minutes, failures retry after one minute, and the last successful timestamp survives failure. On a cold `--cached` read, the pane can show locally saved data and request the provider figures in the background. Old snapshots omit the seat figures until the probe has a timestamped result.

## Monthly DeepSeek spend

The existing read-only key request now keeps `usage_monthly` and `usage_weekly` from the same response. It uses `limit` for the monthly denominator when `limit_reset` is `monthly`. The live request returned both totals and the key's monthly limit. The weekly line still uses the configured soft cap. The example amounts in the preview are fixtures. [OpenRouter get current API key](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-api-key)

## Account order

Claude comes first, with This app above the CLI seat and its Fable line. Codex Main shows its Pro plan and eight-job capacity. The two Gemini groups sit together under Antigravity · Neon, followed by DeepSeek's month and week. The two Antigravity Claude & GPT groups, Free Luna, and the two api-key windows are muted below. That order follows the pools the owner uses for routed work. Closest to limit uses the app, CLI, Codex Main and Gemini quota windows. Spend keeps its own over-cap indicator on the affected line.

## Refresh

The old press handler started the same CLI command as the background timer. It could return early while a read was in flight, and an unsuccessful process or malformed result silently restored the button with the old timestamp. Provider caches could also return the same reading on a quick repeat. The new press passes `--refresh`, which bypasses those caches. The pane shows **Refreshing…** in place of the action, keeps the displayed figures during the read and shows an error on command failure. The mod test holds the mocked command open, verifies the in-flight state, resolves new data and then injects a failure.

## Preview and checks

- [Usage at 480 device pixels](screenshots/usage-480.png)
- [Refresh in progress at 480 device pixels](screenshots/usage-refreshing-480.png)
- [Test and layout output](checks.txt)

The fixture uses the band-v3 preview's Desktop sizing and palette. Playwright checks the section order, lack of horizontal overflow, the full CLI week and Fable figure, the monthly line and weekly overage, and the available or busy Refresh action. It renders the shipped view functions.

| Fixture input | SHA-256 |
|---|---|
| Claude text fixture | `4d0f053bad5ffcab2b07ce9232e953ce8a1af58ba3312035f8dc9f295a0eed00` |
| Panel v2 fixture data reused by the preview | `16435702d2711c0b9b62dff13b741b1bb2199c03fb03e94b0ad7449374ab5597` |
| Usage preview renderer as committed (LF) | `e4e8fea573450de8cde87be99c14df17a384a23ca9aa0d1212ec366d62c19c38` |
| Usage preview renderer as captured (CRLF) | `998cb59033ef85505c41d7596e9777316a9bce62385c5525e3dcf2749f0819fb` |
| Usage capture checks | `c5e51c4ddee6be6153621c5834fa0cde99f7a3ce569824c4198e952b7845848c` |

The six targeted Python modules passed 65 tests. The Desktop mod passed 37 tests, the TypeScript check exited 0, and plugin validation passed with the existing icon warning. The Windows runner tests used a short temporary directory because the sandbox's default temp path caused two fake CLI launches to fail.

Run from the root in PowerShell with an empty Claude configuration directory. Set up the type check in `work/usage-order` using [the band-v3 commands](../2026-12-07-band-v3/README.md#checks).

```powershell
claude.cmd plugin test .
claude.cmd plugin validate .
npm.cmd exec --cache work/usage-order/npm-cache --yes --package typescript@5.9.3 -- tsc --project work/usage-order/tsconfig.json --noEmit --pretty false
$env:PYTHONPATH = 'src'
New-Item -ItemType Directory -Force work/t | Out-Null
$env:TMP = (Resolve-Path 'work/t').Path
$env:TEMP = $env:TMP
foreach ($test in 'test_claude_usage.py','test_openrouter_cap.py','test_json_feeds.py','test_antigravity_usage.py','test_codex_usage.py','test_limits.py') {
    python -m unittest discover -s tests -t tests -p $test
}
$proof = 'docs/research/2026-12-07-usage-order'
$preview = (Resolve-Path "$proof/preview").Path
$browserConfig = (Resolve-Path 'docs/research/2026-12-07-band-v3/preview/playwright.json').Path
New-Item -ItemType Directory -Force work/usage-order/html, work/usage-order/shots | Out-Null
npm.cmd exec --cache work/usage-order/npm-cache --yes --package typescript@5.9.3 -- tsc --project "$proof/preview/tsconfig.json"
node "$proof/preview/render.mjs"
Push-Location work/usage-order
$server = Start-Process python.exe -ArgumentList '-m','http.server','18766','--bind','127.0.0.1','--directory','html' -WindowStyle Hidden -PassThru
try {
    playwright-cli.cmd -s=csa-usage-order open http://127.0.0.1:18766/usage-480.html --config="$browserConfig"
    playwright-cli.cmd -s=csa-usage-order --raw run-code --filename="$preview/capture.js"
} finally {
    playwright-cli.cmd -s=csa-usage-order close
    Stop-Process -Id $server.Id
    Pop-Location
}
```

## Decisions to confirm in the app

- The host must load the mod and run the CLI from this branch together. Check the real docked pane's pointer and keyboard press, its in-flight label and its redraw without a chat turn. The mod test and preview cover those states in the test host and the browser fixture.
- The Fable line stays below the CLI seat's main weekly figure and outside the closest-limit summary. The heading labels the Gemini pools by their routed model, Neon.
