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

## Requirements for unattended execution

Require explicit approval bound to the task, environment, repository and revision. Verify access controls, model and effort independently. Prove a supported standalone client can read a disconnected turn without submitting again, confirm interruption and retrieve complete artifacts, including untracked files and any commits. Retain the account slot while remote state is unknown. A local timeout, a partial answer or a missing patch cannot authorize a retry or a successful result.

## Limited backend follow-up

The [manager workflow](../../codex-cloud.md) now uses the desktop record for one hosted turn. The local runner alone still cannot finish the job.

A second empty-environment probe created synthetic files in Linux and returned two base64 chunks through separate command outputs. The final message contained no patch. The local verifier recovered 7,764 bytes, including a binary addition, a rename expressed as delete/add, and a text edit. The original and regenerated SHA-256 both matched `75eb9ec8e1b4039d46cce4b592a0997a8ff995d526e1a038775e98c3d37b140f`. The base tree was `f036e16984503b4b5341d52d0be84ecefbe1f2e5` and the result tree was `ab8f5129bdcafb1a4f868b20324e35b19ed4db7d`. That desktop record omitted effort, so the byte test alone could not qualify the job for acceptance. A separate report-only probe returned Astra High metadata. Replaying its actual CLI events and desktop receipt in an isolated ledger reached review.

Reproduce the binary input with Python `b"\0" + hashlib.shake_256(b"synthetic-781").digest(5400)` as `binary.dat`, change `label.txt` from `old` to `new`, and rename `remove.txt` containing `gone` to `renamed.txt` (each text value ends with a newline). Use the same binary diff options as above plus `--no-renames`. The offline backend suite covers the complete edit flow with a disposable repository and fake provider. An authenticated private checkout has not been tested.

## Parallel and large transfers, 2026-12-27

Windows x64, same pinned CLI and empty subscription environment. Each completed desktop record reported Astra High. The manager checked the command outputs independently of the final message.

| Probe | Raw bytes | Gzip bytes | Chunks | Verified SHA-256 of regenerated patch |
| --- | ---: | ---: | ---: | --- |
| b | 91,031 | 73,846 | 13 | `9b28c8fe206ed2f4f5fc55b3a2411e31fc65d8deb0e282b06402e51ba173e3a1` |
| c | 221,793 | 990 | 1 | `2209bbc82d82c416bb2a0e2eec1ba99d0d0b3e72c17772d7f650bffa43bbc461` |
| d | 1,690,794 | 4,547 | 1 | `0f62ce0538f8c69bcc605e30f30458e53c95f90bb1f49135d4eeb46ef1060f8f` |

Hosted start and completion times in Unix seconds were 1798339520 to 1798339579 for c and 1798339524 to 1798339591 for d, a 55 second overlap. A fourth submission timed out before turn start. Its thread was idle with zero turns, checked twice. No automatic retry.

Use the same two-file base tree as the first fixture. Write `worker b`, `worker c` or `worker d` plus LF to `label.txt` and rename `remove.txt` to `renamed.txt`. For b, add `payload.bin` with `b"\0" + hashlib.shake_256(b"batch-b").digest(70000)`. For c and d add `payload.txt` with `b"reproducible sample line\n"` repeated 8,500 or 65,000 times. Stage and generate the same full-index binary diff with renames disabled. Use `gzip -n -c` and 6,144-byte chunks. Desktop history was read in pages of four items. Decode, verify the Git tree, apply in a second disposable checkout and compare the file bytes. All three passed.

Reproduce scheduler and transfer checks with `python -m unittest test_cloud_backend` using the test PYTHONPATH. Eight simultaneous workers were tested with fake CLIs. Live probes tested the hosted transport separately. No private repository was connected.

## Same-account routing

On Windows with the pinned 0.180.0 CLI, `codex login status` identified the authentication method only. The public [account/read result](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/app-server-protocol/src/protocol/v2/account.rs#L670-L691) included distinct ChatGPT user IDs for two configured login homes. The probe requested no refresh and kept the identities in memory. Workspace IDs do not identify individual users.

The same-account start was refused with an empty ledger. A direct CLI invocation with the exact prepared task returned Linux from `uname -s`, exit 0. Desktop metadata confirmed Astra High. Collecting that receipt with `--native-thread` returned review with no further launch. Fake-client tests cover aliases, different homes sharing one login, missing ID evidence, a distinct eligible secondary account, a Claude manager and direct recovery.
