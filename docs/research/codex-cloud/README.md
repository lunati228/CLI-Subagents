# Codex Cloud worker probe, 2026-12-27

Keep workers local. The CLI can submit hosted turns. A standalone CSA runner cannot independently recover the turn or verify the settings and actions it ran with.

## Setup

Windows x64, CSA base `e07e87c`. Ran the signed OpenAI binary from [@openai/codex 0.180.0-win32-x64](https://registry.npmjs.org/@openai%2fcodex/0.180.0-win32-x64) side by side. Verified package integrity and Authenticode. Executable SHA-256 `1ced3037c27ab68bd7e53e7ef5801293fea743ec7474b6318d2788c8d0bbf9a2`.

One approved ChatGPT subscription thread in an empty saved environment. No GitHub connection required. The client ran in an empty directory outside Git with API key variables removed. The following commands show the two invocation shapes. Each continuation submits another turn.

```text
codex exec --cloud --ignore-user-config --skip-git-repo-check --json --effort high -o ANSWER --env ENV_ID -m gpt-6.3-astra -
codex exec --cloud --ignore-user-config --skip-git-repo-check --json --effort high -o NEW_ANSWER resume THREAD_UUID -
```

## Observations

| Probe | CLI | Independent desktop thread read |
| --- | --- | --- |
| OS, processor count and 17 × 23 | Exit 0. Linux, 5, 391 | Completed, command exit 0 |
| Synthetic Git repository created in the VM | Exit 0. [Final text](fixture.txt) matched the command output byte for byte after trimming | Completed, command exit 0 |
| Close just the client after `turn.started` | Exit 1. Empty answer file | Still active, then completed with the same patch digest |
| Ctrl+C in a console isolated to the test | Exit 1. Empty answer file | Interrupted, thread idle |

Desktop metadata showed `gpt-6.3-astra` and `high`. The two successful JSONL streams had a thread ID, turn start, commentary, final answer and turn completion. Both reported zero token counts and omitted command results, model, effort and turn ID. Keep usage unknown. The local 0.180.0 app-server returned `-32600 thread not loaded` for `thread/read` with and without turns and for `thread/turns/list` on that UUID.

With an empty unauthenticated home, Cloud rejected each of `--sandbox read-only`, `--approve-for-me`, an MCP server override, `features.multi_agent=false` and `--output-schema` before launch. See [Cloud flag validation](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/utils/cli/src/cloud_options.rs), [exec transport](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/remote.rs) and [event types](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/exec/src/exec_events.rs).

## Replay offline

Run `python -m unittest test_local_execution test_cloud_patch_proof` with the repository's test PYTHONPATH. The fixture contains two `git write-tree` results, SHA-256 and a base64-encoded `git diff --cached --binary --full-index` against the first tree. The test checks a separately pinned digest before importing into a disposable repository. It verifies all three paths and rejects replay. No production importer uses model-generated text.

## What would unblock execution

Require explicit approval bound to the task, environment, repository and revision. Verify access controls, model and effort independently. Prove a supported standalone client can read a disconnected turn without submitting again, confirm interruption and retrieve complete artifacts, including untracked files and any commits. Retain the account slot while remote state is unknown. A local timeout, a partial answer or a missing patch cannot authorize a retry or a successful result.
