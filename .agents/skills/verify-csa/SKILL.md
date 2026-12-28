---
name: verify-csa
description: Drive the CLI Subagents command and MCP tools with disposable profiles and fake providers before accepting a change.
---

# Verify CLI Subagents

Use Python 3.11+ at the repo root. Set PYTHONPATH to src and tests separated by the OS path separator. Use disposable HOME, USERPROFILE, CLI_SUBAGENTS_HOME, CLAUDE_CONFIG_DIR and CODEX_HOME. Never run setup, login, live doctor or a real worker against an installed profile.

Check `python -m cli_subagents --version` against pyproject.toml and `python -m cli_subagents --help` for the expected commands. Run `python -m unittest` with the modules below. TempHome owns the profiles and fake CLIs. Keep stdout, stderr, exit status, revision and any failing seed outside those profiles.

| What to drive | Modules | Required observation |
| --- | --- | --- |
| Start, watch, message and resume through CLI and MCP | test_core test_continue_access test_always_resume test_messages | Correct owner, session and effective access. No duplicate runner. |
| Pick a pool, pin a model and enforce limits | test_pick test_strict_pins test_account_aliases test_override test_soft_spend_caps | A rename preserves usage. A blocked pin cannot silently switch. Missing evidence stays unverified. |
| Load instructions in each host | test_worker_context test_shared_context test_codex_context test_agy_skill_home | Fresh required text after resume or a supported compact. No implicit private context. |
| Approve and collect Cloud work | test_local_execution test_cloud_backend test_cloud_patch_proof | No native redispatch. Reject wrong base, patch or effort. Replay in a disposable index. |
| Contain commands and preserve changes | test_sandbox test_agy_gate test_scratch test_nested_worktrees | Refused operations leave unrelated data and links intact. |

Run `python -m unittest discover -s tests -t tests -v` and, from adapters/antigravity without the core PYTHONPATH, `python -m unittest discover -s tests -v`. Build with `python -m build --wheel`. Install that wheel in an empty virtual environment. From outside the checkout with PYTHONPATH unset run `csa --version`, `csa jobs --json` and `csa mcp` with a tools/list request. Check for an empty job list and the delegation tools. Remove only your disposable environment after recording the results.

Fake CLIs cannot establish provider login, live quota, hook trust or hosted execution. Record those limits explicitly.
