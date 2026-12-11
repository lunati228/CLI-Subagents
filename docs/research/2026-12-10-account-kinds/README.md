# Accounts described by config, not by name (2026-12-10)

Before this change, csa treated four account names specially: two were skipped when matching the caller's own login, three were never asked for `/usage`, two decided job cost kinds and OpenRouter prices, and the status pane filed one account's spend under its own heading and appended "· Luna" to another's name. Accounts now carry optional `kind`, `label` and `section` settings (see [configuration](../../configuration.md#account-kind-label-and-pane-section)). `kind` falls back to the account's own `settings.json`.

## Tests

Red first: `tests/test_account_kinds.py` (8 tests) could not import on the old code (`account_kind` didn't exist), and the three new or changed pane tests failed on the old `hooks/csa-status/data.ts` (`73 pass / 3 fail`). With the change: `test_account_kinds` 8/8, `claude plugin test .` 76/76. Tests that pinned the old names (`test_json_feeds`, `test_same_account`, `test_opencode_reviewer`, `test_agy_gate`, `test_reviewer_effort`) now configure `kind`, `section` or a `[review]` chain instead.

`test_agy_gate.GateJobTests.test_edit_job_cannot_modify_active_host_gate_package` fails on this machine with and without the change (checked against the code at `ad8aadd`); it isn't related.

## Same behaviour on an existing setup

Measured on the test PC (Windows 11, Python 3.12.10) on 2026-12-10 against a real config with 10 accounts: the primary and one extra Claude subscription, one API-key account, two OpenRouter accounts, a second Codex account, two Antigravity accounts and OpenCode. The config gained `kind`, `label` and `section` lines for those accounts; no other setting changed.

| Check | Old code (`ad8aadd`) | New code |
|---|---|---|
| `usage_view.snapshot(refresh=False)`: account rows | 10 | 10, same labels and states except the second Codex account |
| Second Codex account's label | `codex-2` (the pane appended `· Luna`) | `codex-2 · Luna` from config (the pane shows it as is) |
| Spend rows | 6 | 6, identical labels; the two OpenRouter-key rows of one account carry `section = "DeepSeek (OpenRouter)"`, the heading the pane used before |
| Detected kinds | (by name) | primary and extra seat `subscription`, API-key account `api`, both OpenRouter accounts `openrouter` |
| `jobs --json --all`: cost `kind` and `usd` per job | 42 jobs | 42 jobs, 0 differences (36 `none`, 6 `api_estimate`) |

Command, run once with `PYTHONPATH` at the old tree and once at `src`:

```
python -c "from cli_subagents import usage_view; from cli_subagents.config import load_config; usage_view.snapshot(load_config(), refresh=False)"
python -m cli_subagents jobs --json --all
```

The raw outputs hold the account's spend figures and job titles, so they stay on that machine and are not committed. Only labels, states, kinds and cost kinds were compared; nothing was spent.
