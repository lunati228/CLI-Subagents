# Picking a pool

`csa pick` answers one question for an agent that wants to hand off work: which model and account should take it, and how is it started? You write the order once, in `~/.cli-subagents/pick.toml`. csa adds what it knows locally: which pools have room, which account the session is on, and the start line for the app that asks.

It starts nothing, calls no model and refreshes no usage figures, so it answers in about half a second. Use the exact pool, model or account the user named. If it has no room, refuses a start or reaches a limit, ask before switching. Without a named choice, take the next option.

```text
$ csa pick --tier high --kind review
csa pick: high, review, personal (Claude Code). Advice only: a model or account your user named comes first.
1. GPT, high, primary [62% of the week left] - commit every step (2026-10-31)
   csa run --watch --runtime codex --account primary --model gpt-6.3-astra --effort high --access '<read|edit>' --prompt-file TASK_FILE
2. Opus, high, this session's account (primary) [40% of the 5h left]
   Agent tool: subagent_type=general-purpose, model=opus (it runs at this session's effort)
No room: Opus, high, max-2: week limit used up, free 2026-11-03 14:00 (in 1 d 3 h)
Next: If the user named a pool, model or account, use that exact choice and ask before switching. Otherwise start 1 with --access read (only reading) or edit (changes files). If refused or limited, take the next option.
```

## Options

| Option | Meaning |
|---|---|
| `--tier NAME` | How hard the work is. Required; without it csa lists your tiers |
| `--kind NAME` | One kind of work. Repeating the option is an error. An unknown kind gives the plain order and says so |
| `--pool NAME` | Only show that exact pool from the applicable order. If unavailable, show no alternatives |
| `--access NAME` | `read`, `edit` or `full` for the start lines. It goes before the kind's `access` |
| `--group NAME` | The project group, when the folder isn't listed |
| `--cwd FOLDER` | The project folder (default: the current one). It also goes into the start lines |
| `--app NAME` | `claude`, `codex` or `antigravity`, when csa can't tell which app asks |
| `--subagent` | The caller is the app's own subagent, not the main session ([who gets what](#who-asks)). Jobs csa started are recognized without it |
| `--all` | Start lines for every pool, not only the first three |
| `--json` | The whole answer as JSON: `status`, `caller`, `notes`, `access`, `access_open`, `options`, `no_room`, `next` |
| `--config FILE` | Another file instead of `pick.toml` |

The exit code is 0 with an answer, even when nothing has room. Invalid arguments, an unknown pool or a missing or invalid file, group or tier give 2.

For example, `csa pick --tier high --kind review --pool gpt` limits the advice to `[pools.gpt]`. The pool must still fit the group, tier, kind and caller. A pool can include several accounts. If the user specified one, use only that account. The filter applies to this answer alone. It doesn't change job settings or pin a later start.

## pick.toml

A made-up example:

```toml
fallback = "Do the work yourself, or ask the user"   # the next step when nothing has room

[groups]                         # your names, and the folders that belong to them
work = ["~/work"]
personal = ["~/code"]

[tiers.low]
effort = "low"
agent = "helper"                 # Claude Code agent type for native starts (default: general-purpose)

[tiers.high]
effort = "high"

[tiers.max]
effort = "max"
native = false                   # never a native agent
note = "Only when the user asked for it."

[pools.opus]
label = "Opus"
runtime = "claude"
accounts = ["primary", "max-2"]  # one entry per account, by name or alias; leave it out to let csa choose
account_order = "first_reset"    # the account whose week resets first, unless it's nearly used up; default "listed"
model = "claude-opus-5-6"

[pools.gpt]
label = "GPT"
runtime = "codex"
model = "gpt-6.3-astra"
keep_below = 15                  # at 15% left or less, only the kinds in keep_for get it
keep_for = ["review"]
notes = [{ date = 2026-10-31, text = "commit every step" }]

[pools.gemini]
label = "Gemini"
runtime = "antigravity"
model = "gemini-4-hydrogen-{effort}"   # Antigravity model IDs carry the effort

[pools.manager]
label = "Opus as a manager"
runtime = "claude"
model = "claude-opus-5-6"
reserved_for = "main"            # kept for the main session, see "Who asks"

[pools.build-server]             # a pool outside csa: a fixed start line, {effort} and {model} filled in
label = "Build server"
start = "ssh build ./run-agent --effort {effort}"
reserved_for = "app"             # the main session and its native subagents, not jobs csa started
notes = ["no browser there"]

[models."gemini-4-hydrogen-{effort}"]  # notes for every pool that runs this model
notes = ["short jobs only"]

[order.work]
low = ["opus"]
high = ["build-server", "opus"]
max = ["opus"]

[order.personal]
low = ["gemini", "gpt"]
high = ["opus", "gpt"]

[[kinds.review]]                 # the first rule that fits the group and tier applies
groups = ["personal"]
tiers = ["high"]
first = ["gpt"]                  # moved, or added, to the front

[[kinds.ui]]
without = ["gemini", "build-server"]

[[kinds.research]]
order = ["gpt"]                  # replaces the row
access = "read"                  # without it the start lines leave the choice open
fallback = "Search the web yourself"

[[kinds.orchestrate]]
order = ["manager"]
```

When neither `--access` nor the kind's rule says which access the work needs, csa doesn't guess: the start lines carry `--access '<read|edit>'`, which csa refuses until you put in one of the two, and the JSON has `"access": null` and `"access_open": true`. A rule can name `tiers`, so a kind can be `read` in one tier and open in another.

A rule can also carry a `note`. Unknown keys and names that don't exist are errors, so a typo shows up on the first call. csa never writes this file.

A linked git worktree belongs to the group of its repository's main checkout, wherever the worktree lies.

## Which account is the session's own

A pool on the account the session is signed in to is offered as the app's native agent: the Agent tool in Claude Code, `spawn_agent` in Codex, `invoke_subagent` in Antigravity. It keeps its place in your order. This also holds for `explicit_only` accounts. Every other account gets a `csa run` line for a main session in Claude Code and `subagent_start` arguments for every other caller.

Some Claude Code agents accept only one model family. When a kind adds a different family to a tier that has a Claude agent and a regular Claude pool, csa checks which agent normally runs the added pool in that group. It uses that agent only if the matching native tiers agree on one agent at the requested effort and the pool inherits its effort. The requested tier, effort and pool order stay the same.

For Claude Code, csa compares the account and the organization (`CLAUDE_CODE_ACCOUNT_UUID` and `CLAUDE_CODE_ORGANIZATION_UUID`, which the desktop app sets), and without them the login in the Claude folder. The email isn't enough: one login can hold a team seat and a personal plan, each with its own quota. In a switch checked on 2026-12-24 (desktop app, Claude Code 2.1.354, Windows) the app restarted the session's process, and new commands got the new IDs. A process that started before a switch keeps the old ones, and csa can't notice that. The answer names the account it took for the session's own, so a wrong one is visible.

## Who asks

`reserved_for` keeps a pool for the main session (`"main"`), or for the main session and its native subagents (`"app"`). Without it every caller gets the pool.

| Caller | Pool without `reserved_for` | `"app"` | `"main"` | Other starts as |
|---|---|---|---|---|
| Main session | yes | yes | yes | `csa run --watch` in Claude Code, else `subagent_start` |
| Native subagent of the app (`--subagent`) | yes | yes | only the session's own account, as the app's native agent | `subagent_start` |
| Job csa started | yes, never as a native agent | no | no | `subagent_start` |

csa recognizes the jobs it started. A native subagent looks like the main session, so it has to pass `--subagent`. Put that into the instructions your subagents read.

## Room

For Claude, set `account_order = "first_reset"` in both [the runtime](configuration.md#claude-weekly-resets) and the pool to rank subscriptions together. Include all competing accounts in that pool. Separate pools follow the order you gave them, regardless of reset time.

The Claude Desktop status band marks its regular session poll. When Claude supplies both the account and organization, CSA matches that pair against the subscription profiles. It stores a local fingerprint and a timestamp for three minutes. A missing, ambiguous or expired match gives no account a Desktop penalty. This hint only changes ranking. It never authorizes a job or changes the current login.

The figures are the ones csa already has: usage readings, cooldowns, running jobs, spend caps. Pools at a limit, cooling down, turned off or with all slots taken are listed at the end with the reason and, when known, the reset time. Unknown figures and readings older than 30 minutes count as "may have room". A reading that said "used up" counts until its window resets, however old it is. A spend cap counts as reached exactly when a start would be refused for it. csa's own caps don't apply to native agents.

A pool whose model and effort your [model rules](configuration.md#model-rules) refuse stays in the answer, with the rule's text as a note. Its start line has no `override_model`; that takes the user's own words.

If `csa run` or `subagent_start` refuses a choice the user named, ask before switching. Otherwise take the next pool.

## Log

Each answer adds a line to `~/.cli-subagents/state/pick-log.jsonl`: time, group, tier, kind, app, who asked, and what came first. No folder, prompt or file content. At 1 MB the file is moved to `pick-log.old.jsonl`, replacing the previous one.

Why it is built this way: [research note](research/2026-12-24-pick.md).
