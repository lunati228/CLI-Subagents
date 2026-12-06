# CLI Subagents in Antigravity

## Running jobs

Use Antigravity's native `invoke_subagent` for work on the account your session already uses.

Run jobs with the MCP tools: `subagent_start` (complete task, absolute `cwd`,
`access`, and `runtime`, `model`, `effort` as needed), then short
`subagent_wait` calls; `subagent_peek` looks at a job without disturbing it,
`subagent_message` answers a question, sends a follow-up or continues a stopped
job, and `subagent_cancel` stops it. Peek before you continue a stopped job: a
job that still runs is waited on or messaged, never resumed. An Antigravity
worker can keep running after a restart of the PC or the app, and peek shows
it. For a stopped Antigravity worker, `subagent_message` keeps its model; ask
the user before changing models in the same conversation.

## Native viewer agents

`csa setup --host antigravity` installs the main MCP/skill plugin and a
companion `cli-subagents-relays` plugin in `~/.gemini/config/plugins/` (start a
new session afterwards). Its four native agents only show a running job in a
conversation the user can open (the app's subagent panel, or Enter on its row
in the CLI's `/agents` panel). They copy the worker's progress and never start,
message, answer or cancel a job. Use one only for jobs at reasoning effort high
or above, never for DeepSeek or medium and low jobs.

- `cli-subagents-claude`: Claude Code workers.
- `cli-subagents-codex`: OpenAI Codex workers.
- `cli-subagents-antigravity`: Antigravity/Gemini workers.
- `cli-subagents-opencode`: OpenCode v2 workers.

Start the job first, then use native `invoke_subagent` with the matching agent
and the prompt `view=<JOB>`, in the current workspace so it can find `csa`.
The viewer uses Antigravity's `flash` tier and only `run_command` and
`command_status`. It finishes with the authenticated status line only; the
result reaches you from `subagent_wait` or `subagent_result`. Never send it
follow-ups or answers: use `subagent_message`. If it fails or is stopped,
nothing is lost.

## MCP tools

After `csa setup` or `agy plugin install https://github.com/lunati228/CLI-Subagents` from a terminal (or a `cli-subagents` entry in `~/.gemini/config/mcp_config.json` with command `csa` and argument `mcp`), the `subagent_*` tools are available from the `cli-subagents` server, and `/delegate` is available as a skill.

## Waiting

Keep each `subagent_wait` short (a few minutes) and call it again while jobs run. Messages and results are kept until you collect them.

## Antigravity workers that start helpers

With `max_depth = 2`, an Antigravity worker you start can start helpers too. It gets the job tools from its own `subagents` MCP server (no product name in its descriptions or answers), and the review gate lets its calls to that server through. Its helpers get at most its access and folders and can't start helpers of their own. Tell it in the task which models its helpers should use, or point it to your delegation rules: csa doesn't choose them. See [Gemini helpers](../../../docs/gemini.md#helpers-of-their-own).

## Where the shared setup lives

Antigravity workers run on the signed-in account. Extra Google accounts are at the user's own risk (Google's terms rule out automated account rotation on consumer plans); once added, jobs switch between them automatically unless the user set `failover = "off"`. Each extra account gets the setup below through links, and `account` pins a job to one. Your Antigravity setup lives in:

| What | Where |
|---|---|
| Instructions | `~/.gemini/GEMINI.md`, `<project>/GEMINI.md`, `<project>/AGENTS.md` |
| Rules, workflows, skills | `<project>/.agents/rules/`, `.agents/workflows/`, `.agents/skills/` |
| MCP servers | `~/.gemini/config/mcp_config.json`, `<project>/.agents/mcp_config.json` |
| Plugins | `agy plugin install <folder, URL or plugin@marketplace>` from a terminal, stored under `~/.gemini/antigravity-cli/plugins/` |

## Mixing CLIs

From Antigravity you can still start Claude Code, Codex and OpenCode subagents (`runtime: "claude"`, `"codex"` or `"opencode"`). They get a note listing your GEMINI.md, AGENTS.md, rules and skill folders and read them first.

OpenCode becomes available when its v2 binary is on PATH, unless `[opencode] enabled = false` disables it. Omit `model` to keep the user's OpenCode default. Free models are for personal projects only. On supported Windows, OpenCode `edit` workers' shell commands run in csa's MXC sandbox; the review gate applies fixed rules, then the reviewer chain. See [OpenCode](../../../docs/opencode.md).
