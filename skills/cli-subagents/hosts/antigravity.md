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

If the user named an account for the workers, `csa pin` holds it for `invoke_subagent` too, once its hook is installed. See [Account pins](../../../docs/account-pins.md).

## Watching a job

`csa setup --host antigravity` installs the main MCP/skill plugin and a
companion `cli-subagents-relays` plugin in `~/.gemini/config/plugins/` that
carries this skill (start a new session afterwards). Earlier versions also put
four viewer agents in it; `csa setup` and `csa update` now remove them.
`subagent_peek` shows what a job is doing. Don't start agents to show a job.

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
