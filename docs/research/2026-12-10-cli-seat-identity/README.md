# CLI seat identity and the usage check (2026-12-10)

Machine: a Windows 11 PC. Claude Code 2.1.332 (npm global, installed 2026-11-26). csa 0.2.74 before, 0.2.75 after.

## Same-account check

- Before: `accounts.caller_accounts` took the caller's account from `~/.claude.json`, the CLI seat's own login file. In a desktop-app session that compared the CLI seat with itself, so it always matched; sessions then used `--allow-same-account` and ran jobs that were really on the app's account.
- Observed 2026-12-10: the CLI seat (`~/.claude`) was signed in to the app's own account; a session ran Opus xhigh jobs there with `--allow-same-account` while csa's stale usage record showed the seat as almost unused.
- After: the caller's seat comes from `CLAUDE_CODE_ACCOUNT_UUID` + `CLAUDE_CODE_ORGANIZATION_UUID` when set; a seat is account + organization; an exact match is refused with no override. Tests: `tests/test_same_account.py` (16 OK).

## Usage check

Command (from `~/.cli-subagents/state`): `claude -p /usage --output-format json --no-session-persistence --strict-mcp-config --tools "" --setting-sources ""`

| Run (2026-12-10, local time) | Flags | num_turns | cost | model |
|---|---|---|---|---|
| 17:29, right after a new `claude auth login` | as above (0.2.74) | 1 | 0.0823 USD list price | claude-fable-5-2 |
| 17:40, CLI seat | + `--model claude-haiku-5-5 --effort low` | 0 | 0 | none (local) |
| 17:40, Pro seat | + `--model claude-haiku-5-5 --effort low` | 0 | 0 | none (local) |

The 0.2.74 reader treated a model reply as a failed check and retried after 60 s, so while Claude Code sent `/usage` to the model, every refresh spent a request on the default model. 0.2.75 pins Haiku 5.5 low and backs off 30 minutes after a model reply. Tests: `tests/test_claude_usage.py` (model-turn back-off, Haiku pin), `test_usage_render`, `test_json_feeds` OK.
