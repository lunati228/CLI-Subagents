# Account pins: where a start can be stopped

Decision: one small file per session, checked in `create_job`, in the Cloud and remote dispatch, and by a `PreToolUse` hook for each app's own subagent tool. Read on 2027-01-01. Written from scratch. The building blocks (hooks, session ids, job chains) already exist in the hosts and in csa, and a dependency would only wrap them.

## Hosts

| Question | Claude Code 2.1.354 | Codex 0.177.3 | Antigravity CLI 1.6.7 |
|---|---|---|---|
| Hook before a native spawn | `PreToolUse` on `Agent` and `Workflow`, also inside subagents ([docs](https://code.claude.com/docs/en/hooks)) | `PreToolUse` on `spawn_agent`, alias `Agent` ([docs](https://learn.chatgpt.com/docs/hooks), [source](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/core/src/tools/hook_names.rs)). Multi-agent V2 and V3 prefix their namespace, by default `collaborationspawn_agent`, without the alias ([name](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/core/src/tools/registry.rs#L1343-L1363), [default](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/core/src/config/mod.rs#L290)) | `PreToolUse` on `invoke_subagent` ([docs](https://antigravity.google/docs/hooks/)) |
| Denial | `permissionDecision: "deny"` | the same | `{"decision": "deny"}` with exit code 0 |
| Hook fails | call proceeds unless `onFailure: "block"` | call proceeds | call proceeds |
| Session in the hook of a subagent | `session_id` of the session | `session_id` of the root session | `rootConversationId` |
| Session in a shell | `CLAUDE_CODE_SESSION_ID`, updated on `/clear` ([docs](https://code.claude.com/docs/en/env-vars)) | `CODEX_SESSION_ID` is the root, `CODEX_THREAD_ID` the calling thread ([source](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/core/src/exec_env.rs)) | `ANTIGRAVITY_CONVERSATION_ID`, the calling conversation's own id (text in the installed binary) |
| Subagent told apart in its shell | no, only in the hook input: `agent_id` is set in a subagent | the two ids differ. In a main thread they are equal ([source](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/core/src/session/session.rs#L1100-L1112)) | no, only in the hook: `conversationId` differs from `rootConversationId` |
| Session in an MCP server | the id it was started with, stale after `/clear` | `_meta.sessionId` on each call ([source](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/core/src/mcp_tool_call.rs)) | none found |

All rows are from documentation, source or the installed binary. None was tried in a live app: the tests feed the documented JSON to the real hook process.

What follows from it:

- Antigravity subagents know only their own conversation in a shell. The hook also runs before `run_command` and notes that conversation's root under `pins/roots`, only when a pin applies to it. The note names the root, never the pin, so it can't go stale when the pin changes, and it marks the conversation as a subagent. While no pin is set anywhere the hook exits before importing csa.
- The Claude hook for `csa pin set` in a subagent uses `if: "Bash(csa *)"`. A longer pattern such as `csa pin *` would also run on every command with `$VAR` or `$()` ([table](https://code.claude.com/docs/en/hooks#how-if-patterns-match-bash-commands)).
- One Codex or Antigravity process serves many chats, so its hook ignores a session id of the same app in the environment. That id belongs to the chat the app was launched from.
- The Claude hook sets `onFailure: "continue"`. Blocking there would stop every native subagent of people without a pin whenever `csa` is missing for a moment, for example during an update.

## Rejected

- Reading the transcript for the account the user named: wording varies and a quote would count as an order.
- Blocking native subagents whenever several accounts exist: it breaks unpinned sessions.
- One pin for the whole PC or a project: two managers work in the same project at the same time.
- Copying the pin into each job: clearing it would not reach the helpers of running workers.
- `updatedInput` to add the account in the hook: Codex accepts it only with an `allow` decision, which would also skip the user's approval, and Claude Code's auto mode can deny the changed call.

## Checks

`tests/test_pins.py` checks each refusal together with its effect (no job folder, no runner, no provider call) and has an allowed case beside it. It covers the CLI, the MCP server, helpers, continuations, a limit during a real runner process with the fake CLI, Cloud, remote, `csa pick`, the three hooks as processes, both logins of Claude Code, and random set and clear sequences in three sessions against a model.

Open, and only a live session can settle it: whether Codex lists the hook for trust as expected, and whether the Antigravity app runs user hooks for `invoke_subagent` in every mode.
