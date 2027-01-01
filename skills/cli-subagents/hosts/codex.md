# CLI Subagents in Codex

## Running jobs

Use Codex's native `spawn_agent` for local work on the account your session already uses.
For explicitly approved hosted tasks on this same account, use the official `codex exec --cloud` directly.
Keep approval, quota, evidence and integration checks in place. See [Cloud batches](../../../docs/codex-cloud.md).

Run jobs with the MCP tools: `subagent_start` (complete task, absolute `cwd`,
`access`, and `runtime`, `model`, `effort` as needed), then `subagent_wait`;
`subagent_peek` looks at a job without disturbing it, `subagent_message`
answers a question, sends a follow-up or continues a stopped job, and
`subagent_cancel` stops it. Peek before you continue a stopped job: a job that
still runs is waited on or messaged, never resumed. If your shell can run a
command in the background and tell you when it exits, `csa run --watch`,
`csa peek` and `csa message --watch` work as in the main skill.

If the user named an account for the workers, `csa pin` holds it for `spawn_agent` too, once its hook is installed and trusted. See [Account pins](../../../docs/account-pins.md).

## Watching a job

`subagent_peek` shows what a job is doing. Earlier csa versions installed four
viewer agents (`cli-subagents-claude`, `-codex`, `-antigravity`, `-opencode`) in
the Codex home's `agents/` directory; `csa setup` and `csa update` now remove
them. Don't start agents to show a job.

## MCP tools

After `csa setup`, or `codex plugin marketplace add lunati228/CLI-Subagents` and `codex plugin add cli-subagents@cli-subagents` from a terminal (or a `[mcp_servers.cli-subagents]` entry with `command = "csa"`, `args = ["mcp"]`), the tools are `subagent_start`, `subagent_wait`, `subagent_message`, `subagent_status`, `subagent_peek`, `subagent_result`, `subagent_cancel`, `subagent_list` and `subagent_accounts` on the `cli-subagents` server.

## Waiting

Codex ends a single MCP call after a few minutes, so `subagent_wait` returns after at most 240 seconds, and `wait_seconds` on `subagent_start` and `subagent_status` is capped at the same value. If jobs are still running, do other work and call `subagent_wait` again. Nothing is lost between calls; messages and results wait for you.

## Where the shared setup lives

Subagents on the user's other ChatGPT accounts get the setup of the main Codex home (`~/.codex`, or `CODEX_HOME`). Add new things there:

| To add | Put it in |
|---|---|
| A skill | `~/.codex/skills/<name>/SKILL.md`, or `<project>/.agents/skills/` |
| Instructions | `~/.codex/AGENTS.md` (all projects) or `<project>/AGENTS.md` |
| An MCP server | `codex mcp add <name> -- <command>` or `[mcp_servers.<name>]` in `~/.codex/config.toml` |
| A plugin | `codex plugin add <plugin>@<marketplace>` |
| A custom agent | `~/.codex/agents/<name>.toml`, or `<project>/.codex/agents/` |
| Model defaults, features, profiles | `~/.codex/config.toml` |

Don't edit files inside `~/.cli-subagents/homes/codex/`; they're rebuilt from the main home before each run. Each account keeps its own login (`auth.json`), session history, and its own `[projects.*]`, `[hooks.state.*]` and `[notice.*]` tables in `config.toml`; the rest of that file comes from the main home.

## Mixing CLIs

Claude Code, Antigravity and OpenCode subagents started from here get a note listing `~/.codex/AGENTS.md`, the project's `AGENTS.md` and your skill folders. Claude Code also reads a project `AGENTS.md` by itself when the project has no `CLAUDE.md`.

OpenCode uses the user's own OpenCode profile. Omit `model` to keep its configured default; with none set, csa uses `opencode/deepseek-v4.1-flash-free`. An unavailable model fails the job instead of falling back. Free models are for personal projects only. On supported Windows, OpenCode `edit` workers' shell commands run in csa's MXC sandbox; the review gate applies fixed rules, then the reviewer chain. See [OpenCode](../../../docs/opencode.md) before choosing it for edits.
