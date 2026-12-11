# Usage feeds

## Prior art

- GitHub CLI's MIT-licensed run list fetches and filters one collection, then sends it through the JSON exporter or renders a table. CSA already exposes plain text and JSON directly through argparse, so the feed reuses its local job records and progress formatter. [Implementation](https://github.com/cli/cli/blob/trunk/pkg/cmd/run/list/list.go) · [License](https://github.com/cli/cli/blob/trunk/LICENSE)
- CodexBar's MIT-licensed Antigravity probe reads the quota summary from a local language server, with other status endpoints as fallbacks. CSA can use the installed CLI's usage subcommand through its existing per-account environments, so it needs neither a local endpoint probe nor copied code. [Implementation](https://github.com/steipete/CodexBar/blob/main/Sources/CodexBarCore/Providers/Antigravity/AntigravityStatusProbe.swift) · [License](https://github.com/steipete/CodexBar/blob/main/LICENSE)
- Claude Code gives Bash, PowerShell and stdio MCP subprocesses `CLAUDE_CODE_SESSION_ID`. MCP retains the ID it started with and can differ from Bash after a session change or implicit resume. [Environment variable reference](https://code.claude.com/docs/en/env-vars)

## Windows check, 2026-12-06

Tested `26fb5f7` and `17b876e` against baseline `bdb8028` on this Windows PC (build 26300, Python 3.12.10, agy 1.5.25).

Ran `agy usage --json` with `AntigravityRuntime.account_env` for each of the two configured accounts. Outside the sandbox both exited 0 with `command.name = "usage"` and `num_turns = 0`. Inside the sandbox the primary returned a sign-in error because the OS keyring was inaccessible. The secondary account's sanitized response is [agy-usage.json](../../../tests/fixtures/agy-usage.json). The array is at `command.data.groups[].buckets[]`, with `window`, `remaining_fraction` (0–1) and ISO UTC `reset_time`. A reset of `1970-01-01T00:00:00Z` is reported as null. The fixture's Git blob is 84c2ec649c169a8eb3dbe0117c7120d8ab7c0784.

With `PYTHONPATH=src`, timed independent `python -m cli_subagents` invocations from process start through exit, captured stdout and parsed it as JSON. Usage ran with `--home <temp>` and the existing configuration copied into the temporary directory to measure a cold cache. Jobs read the existing local records. The baseline rejected both JSON command lines, so it has no successful feed timings.

| Command | Run 1 | Run 2 | Run 3 | Rows |
|---|---:|---:|---:|---|
| `usage --json` | 2.836 s | 0.223 s | 0.221 s | 8 accounts, 3 spend entries |
| `jobs --json` | 0.360 s | 0.354 s | 0.360 s | 3 active jobs |
| `jobs --json --all` | 0.363 s | 0.360 s | 0.354 s | 20 jobs |

The feed uses the event log modification time for `heartbeat_at`. An event after the latest tool step can advance that time.
OpenRouter usage comes from this UTC week's cached readings. A cap with no reading has `used_usd: null`.

With an isolated test ledger held for one second by another thread, `spend.snapshot` took 1.016 seconds with its normal wait. The usage feed's setting took 0.001 seconds and returned the last saved ledger.

## Ranking and cooldown

Ran these tests with `PYTHONPATH=src;tests`:

```powershell
python -m unittest -v test_antigravity_usage test_json_feeds test_limits.UsageViewTests test_quota_pools.QuotaTests.test_antigravity_observed_weekly_reset_disables_early_probe test_quota_pools.QuotaTests.test_pool_cooldown_falls_back_to_runtime_setting
```

```text
Ran 15 tests in 6.120s
OK
Before observations: Neon ['a', 'b'], Opus ['a', 'b']
With observations: Neon ['b', 'a'], Opus ['a', 'b']
Cooldown seconds: 86400; still cooling after 3610 seconds: True
```

The ranking assertions also ran before the implementation, when both groups ranked `a, b` after seeding the quota records. Running the new cooldown test against the baseline `runner.py` loaded from `git show bdb8028:src/cli_subagents/runner.py` produced `Cooldown seconds: 3600; still cooling after 3610 seconds: False` and failed the reset assertion.

## Targeted regression tests

Ran the fake-CLI tests with Windows junction support and `PYTHONPATH=src;tests`:

```powershell
python -m unittest test_json_feeds test_antigravity_usage test_quota_pools test_ceiling_windows test_limits test_codex_usage test_fallback_accounts test_openrouter_cap test_spend test_spend_hardening test_override test_watch_peek test_core test_antigravity test_antigravity_transfer test_agy_helpers
# Ran 305 tests in 207.892s
# OK
python -m unittest test_json_feeds test_spend test_spend_hardening test_openrouter_cap
# Ran 76 tests in 20.525s
# OK
```

The second command includes the ledger-lock fallback test. The usage feed tests passed again after restricting cached OpenRouter readings to the current UTC week.
