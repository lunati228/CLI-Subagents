# Account pins

`csa pin` keeps a session's new workers on the account you named. Until you lift it, CLI Subagents refuses every other account for that session and its helpers, and never moves the work when the account is full.

Say it in chat, for example "put the workers on my work account". Your agent then runs:

```bash
csa pin set claude:work --words "put the workers on my work account"
csa pin show
csa pin clear --words "any account is fine again"
```

`--words` holds what you said. Without a pin nothing changes.

| Command | Effect |
|---|---|
| `csa pin set claude:work codex:second` | One account per runtime. Aliases work. Runtimes you don't name stay open. |
| `csa pin set claude:work --only` | Workers of every runtime without a pin are refused too. |
| `csa pin clear codex` | Lifts one runtime. Without a name it lifts the whole pin. |
| `csa pin check claude:work` | For your own launch scripts: exit code 0 if the account may be used, 2 if not. |
| `csa pin hooks --install` | Guards the native subagent tools of Codex and Antigravity (see below). |

## What a pin covers

- It belongs to one session. Other sessions, projects and accounts don't see it. In the Claude desktop app it lasts as long as the chat. In the Claude Code CLI a `/clear` starts a new session without it, but an MCP server that was already open keeps the old session until it restarts. A session or app opened from another session's shell inherits that one's ids and counts as part of it.
- It covers new jobs, continuations, Cloud and remote dispatch, and helpers at any depth. A helper finds the pin through the job that started it, so setting or clearing it also counts for the next helper of a worker that already runs.
- Running jobs keep going where they are. A plain message to one still arrives.
- A start without an account takes the pinned one. A full or cooling account waits or is refused, as its limits say. A pinned job doesn't fail over.
- A conversation held by another account continues only if you name the pinned account and the runtime can move it (Claude Code, Antigravity).
- Limits, model rules, efforts and approvals stay as they are. Use [strict pins](configuration.md#strict-pins) to fix a model or effort.
- Only the main session sets or clears it. csa refuses its own workers, Codex subagents (their thread id differs from the session id) and Antigravity subagents the hook has seen. Claude Code's subagents share the session's ids, so there the plugin's hook refuses `csa pin set` and `clear` in a subagent's Bash or PowerShell call.

If the pin can't be read, the account is gone, its folder changed, or its Claude login is no longer the one you pinned, the start is refused. Ask for the pin again after signing in to another account.

## Native subagents

The apps start their own subagents on the account they are signed in to, without CLI Subagents. A `PreToolUse` hook checks the pin first. It denies the call unless it can confirm that the session is on the pinned account, and names the command that starts the same task there.

| App | Guarded tool | Setup | How the account is confirmed |
|---|---|---|---|
| Claude Code, CLI and desktop | `Agent`, `Task`, `Workflow` | Comes with the plugin. Open sessions need `/reload-plugins` or a restart. | Login and organization. In the desktop app only the login the app reports counts, not the one cached in `~/.claude`. |
| Codex, CLI and app | `spawn_agent`, with or without a namespace | `csa pin hooks --install --target codex`, then trust it in `/hooks`. | The Codex home of the session |
| Antigravity CLI and app | `invoke_subagent` | `csa pin hooks --install --target antigravity`, then a new session. | The data folder of the conversation. The app and the IDE sign in separately from the CLI, so they never count as the CLI's account. |

In Claude Code and Antigravity an MCP start has to repeat the pin's id, because their servers can't tell which session is calling. The refusal names it, and `csa pin show` prints it. The id only fills that gap: it can't replace the pin of a session the server knows. Codex sends the session with each call.

## What it can't stop

- All three apps run the tool when a hook can't start or times out. Codex skips a hook you haven't trusted. Jobs started through CLI Subagents are checked again by `csa` itself.
- Agents started without these tools: `claude -p`, `codex exec` or `agy` in a shell, a Claude skill that forks into its own subagent, a new chat or child session, and hosted tasks outside `csa cloud` and `csa remote`. Scripts can call `csa pin check`.
- A native subagent that already runs and only gets another message.
- A Claude Code subagent that changes the pin from inside a script. The hook only reads the command line.
- An Antigravity subagent before its hook has run once while a pin exists. Until then csa takes it for a session of its own: jobs it starts don't follow the main conversation's pin.
- A native subagent tool in a session opened by hand with another Codex or Antigravity home. The hook goes into the primary one.
- Two Codex homes signed in to the same ChatGPT account look like two accounts, and a Codex or Antigravity login replaced inside the same folder isn't noticed.
- An MCP server that was already open during an update keeps the old code until its app restarts. `csa run` uses the new code at once.
- Codex versions that don't send `sessionId` with MCP calls. 0.177.3 does.

The hook contracts and the checks behind this page are in the [research note](research/2027-01-01-account-pins.md).
