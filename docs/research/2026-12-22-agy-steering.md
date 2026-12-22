# Steering a running Antigravity worker

Question: how can a message reach an `agy -p` worker while its turn runs, without pausing the job?

| Way | What it does | Decision |
|---|---|---|
| `PreInvocation` hook with `injectSteps: [{"userMessage": ...}]` | adds a user message before the next model call; stays in the conversation | used: works with the `-p` runs csa already starts, and csa already writes that `hooks.json` |
| `agy acp`, a second `session/prompt` during a turn | steers the running turn | works too, but replaces the whole adapter (launch, events, permissions, resume) for the same effect |
| `--input-format stream-json` | one turn per line of stdin | not steering: a message waits for the turn to end, as csa's follow-up turn did |
| `queuedMessages: send-immediately` | steers in the terminal UI | only for interactive sessions |

Sources: [hooks](https://antigravity.google/docs/hooks.md), [ACP](https://antigravity.google/docs/cli/acp.md),
`agy --help` and `agy changelog` of 1.6.1, read 2026-12-22.

What the docs don't say, seen in live runs (agy 1.6.1, Hydrogen low, six files read one per step):

- Each injected user message appears in the `stream-json` output as its own `user_input` step. csa counts these as the receipt.
- The hook had the message 2.3 s after `csa message`, in both runs, between the second and third file; the worker followed it.
- Without the receipt, the runner repeated the message as a follow-up turn, and "I already applied that" replaced the real answer
  (31 s). With it, there is no extra turn and the answer stays (24 s).
- `rootConversationId` tells a subagent's model calls from the worker's own; the hook gives messages only to the worker.
