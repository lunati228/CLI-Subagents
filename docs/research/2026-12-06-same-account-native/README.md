# Same-account native delegation

## Prior art

Searched GitHub and language package registries for agent host detection, account-aware routing, and native subagent dispatch. Existing tools isolate logins or identify the calling harness. csa already has a host detector and a ranked account pool, so it can exclude the caller without adding a dependency.

- clauth (MIT) reads `oauthAccount.accountUuid` from the default or per-profile `.claude.json` in `oauth_account_uuid_in`. The value is cached identity. csa can reuse its own Claude plan metadata reader and compare the UUID in memory. [clauth source](https://github.com/uwuclxdy/clauth/blob/master/src/claude_json.rs) · [License metadata](https://github.com/uwuclxdy/clauth/blob/master/Cargo.toml)
- is-ai-agent (MIT OR Apache-2.0) matches host-specific environment markers. Its Rust detector corroborates the existing Claude and Codex markers. agent-detector (MIT) checks `ANTIGRAVITY_AGENT` and `ANTIGRAVITY_CLI_ALIAS`. Ralphex independently documents `ANTIGRAVITY_AGENT` in Antigravity's child environment. csa keeps its existing MCP host and client-name precedence. [is-ai-agent source and license](https://github.com/sdairs/is-ai-agent) · [agent-detector source and license](https://github.com/dtcxzyw/agent-detector) · [Ralphex environment notes](https://github.com/umputun/ralphex/blob/master/docs/custom-providers.md)

## Host evidence

| Host | Caller signal and identity | Native tool |
|---|---|---|
| Claude Code | MCP host or client name, or the shell's `CLAUDE_CODE_SESSION_ID` and older host markers. `CLAUDE_CONFIG_DIR` selects its own `.claude.json`. The default puts it next to `~/.claude`. Desktop switches can leave stale cached metadata. [Environment reference](https://code.claude.com/docs/en/env-vars) · [Desktop issue](https://github.com/anthropics/claude-code/issues/85294) | [Agent](https://code.claude.com/docs/en/sub-agents) |
| Codex | MCP host or client name, or the shell's `CODEX_THREAD_ID`. Codex canonicalizes `CODEX_HOME` and defaults to `~/.codex`. csa plan detection only reads Claude metadata, so Codex comparison uses the home path. [Subprocess contract](https://github.com/openai/codex/blob/main/codex-rs/exec-server/README.md) · [Home lookup source](https://github.com/openai/codex/blob/main/codex-rs/utils/home-dir/src/lib.rs) | [Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents) via [`spawn_agent`](https://github.com/openai/plugins/blob/main/plugins/superpowers/skills/using-superpowers/references/codex-tools.md) |
| Antigravity | MCP host or client name, or the observed `ANTIGRAVITY_AGENT` shell marker. The primary uses the OS keyring and the default `~/.gemini/antigravity-cli` home. csa's extra file-login profiles redirect the OS home and have their own `.gemini/antigravity-cli`. [Authentication](https://antigravity.google/docs/install/?tab=cli) · [Profile selection issue](https://github.com/google-antigravity/antigravity-cli/issues/381) · [csa's earlier verification](../antigravity-multi-account.md) | [`invoke_subagent` in the app and CLI](https://antigravity.google/docs/subagents/) |

Separate Codex or Antigravity homes signed into the same vendor account cannot be matched with these signals alone. The tests use fake homes.

## Before and after

Measured on Windows with Python 3.12.10 on 2026-12-06. Baseline `3a4d8dc`, implementation `9ae6475`. The inputs are the fake-home fixtures in `tests/test_same_account.py` in the implementation commit. The admission fixture records whether the background runner would spawn. The failover fixture runs the real account selector and substitutes fake worker outcomes.

```powershell
$env:PYTHONPATH='src'
python -m unittest discover -s tests -t tests -p test_same_account.py -v
```

Baseline excerpt with the first 9 tests applied to the original code:

```text
AssertionError: 'cli-seat' != 'other'
AssertionError: 'primary' != 'other'
AssertionError: ValueError not raised
AssertionError: Lists differ: ['other', 'cli-seat'] != ['other']
Ran 9 tests in 7.381s
FAILED (failures=12)
```

| Start | Baseline | With the guard |
|---|---|---|
| Automatic, with alternate | 3 of 3 hosts assigned their own account | 3 of 3 hosts assigned the alternate |
| Explicit own account | 3 of 3 reached the runner spawn | 3 of 3 refused before spawn |
| Automatic, with only the caller's account | 3 of 3 started under a queue policy | 3 of 3 refused before spawn |
| Claude alternate hits a usage limit | Attempted alternate, then caller | Attempted alternate only |

```text
..............
Ran 14 tests in 1.338s
OK
```

The additional cases cover home switching and redirected homes, OpenCode, and the escape hatch's interaction with cooldowns. Existing conversations use the existing continuation path. Only fresh starts are subject to the native delegation guard.

The targeted regression run used the same `PYTHONPATH=src` and set `PYTHONUTF8=1`. Run from the repository root with Windows junction support for the temporary fixtures:

```powershell
$env:PYTHONPATH='src'
$env:PYTHONUTF8='1'
@'
import sys
import unittest

sys.path.insert(0, "tests")
modules = (
    "test_same_account", "test_hosts", "test_limits", "test_quota_pools",
    "test_fallback_accounts", "test_override", "test_core",
    "test_always_resume", "test_neutral_server", "test_mcp_translate",
    "test_shared_context", "test_antigravity_transfer", "test_batch_arguments",
)
suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
result = unittest.TextTestRunner().run(suite)
sys.exit(not result.wasSuccessful())
'@ | python -
```

```text
Ran 224 tests in 124.512s
OK
```

The live apps and their sign-in state were outside this test run.
