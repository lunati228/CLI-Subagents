# Agents pane continuation data

Verified on 2026-12-08 on the test PC, Windows NT 10.0.26300, with Python 3.12.10 and Claude Code 2.1.332. Base commit `fae7a0b` (0.2.67), fix commit `ef765eb71cf8513ae7c512f20ea64a9d223c7070`.

## Root cause and sources

The plain job list uses the `continues` field that job creation writes to `status.json`. The JSON feed left out the field and scoped jobs by session and helper ancestry alone. The pane matched viewer relays to runs, so it had no way to tell that two runs belonged to the same conversation. The fix reuses that stored link and the existing viewer matching. See [job creation and plain listing](../../../src/cli_subagents/jobs.py), [the JSON feed](../../../src/cli_subagents/peek.py), and [pane row assembly](../../../hooks/csa-status/data.ts).

Antigravity encodes effort in the model ID. Jobs with `claude-opus-5-5-medium` had a null effort in the feed, and the pane shortened the ID to “Opus 5.5”. The feed now uses the adapter's existing effort-suffix regex and leaves the ID intact for other consumers. The card displays “Opus 5.5 medium” and “Gemini 4 Neon high”. See [the adapter's suffix regex](../../../src/cli_subagents/runtimes/antigravity.py#L86) and [the pane model label](../../../hooks/csa-status/data.ts).

## Before and after

The initial Python regressions on the old implementation found missing links in both directions across a session boundary and null effort for four suffixed models. The initial mod regressions found a missing note and a session scope that returned only the newest of three linked runs. The following are excerpts from those runs.

```text
AssertionError: Items in the second set but not the first:
'continues'
'continued_by'

Ran 17 tests in 28.235s
FAILED (failures=4)
```

```text
Expected: ["middle", "origin", "latest"]
Received: ["latest"]

 41 pass
 2 fail
Ran 43 tests across 2 files. [11.15s]
```

The final fixtures cover an active three-run chain, a completed chain, and a continuation started from another session. The three-run fixture renders one card with the newest run's one-minute age and heartbeat, plus `continued ×2 · 8m · $1.50`. The mod test presses the muted note and checks that `csa peek` receives the newest run's ID. The feed tests cover Opus medium, high and xhigh, Neon high, and an unsuffixed Opus ID. A separate fixture puts the initial run outside the recent history window and verifies that the default All feed includes it.

## Decisions to confirm

- All starts with the 20 newest runs and adds any retained predecessors needed to total their chains. An explicit `--limit` caps the number of rows returned.
- Either session can see the chain after a cross-session resume. The card includes known duration and cost across the runs. The Spend pane and band total count only this session's runs and helpers. An estimated amount in the chain labels its cost with `est.`

## Verification

Run from the repository root in PowerShell. Use a fresh scratch config for each plugin command.

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -t tests -p test_json_feeds.py
python -m unittest discover -s tests -t tests -p test_job_visibility.py
$env:CLAUDE_CONFIG_DIR = (New-Item -ItemType Directory -Path (Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid()))).FullName
claude.cmd plugin test .
$env:CLAUDE_CONFIG_DIR = (New-Item -ItemType Directory -Path (Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid()))).FullName
claude.cmd plugin validate .
git diff --check
```

Final counts and validation output excerpts follow. The full CI suite is deferred to the manager. The fixtures used temporary job state and the mod test harness.

```text
..................
----------------------------------------------------------------------
Ran 18 tests in 29.465s

OK
......
----------------------------------------------------------------------
Ran 6 tests in 1.003s

OK
```

```text
 43 pass
 0 fail
Ran 43 tests across 2 files. [4.62s]

‼ Found 1 plugin directory warning:

  > .claude-plugin/plugin.json icon: No icon (ICON_MISSING).

√ Validation passed
```

Final fixture SHA-256 values

| Input | SHA-256 |
|---|---|
| [test_json_feeds.py](../../../tests/test_json_feeds.py) | `26b77846558f7434050ff5707bdd3a3f7a6e9c465dbe61c3c856c75ed5fba7e9` |
| [csa-panel-data.test.ts](../../../tests/csa-panel-data.test.ts) | `c1d3e3a60a7e64c7714a6010fe7d1c18a0fa09c1488e193b178c487a9fe8d6bd` |
| [csa-band.test.ts](../../../tests/csa-band.test.ts) | `0853fab8cca411a1390120be2366b1a09f99eb131d1e57f6b6ece6061f8b256e` |
