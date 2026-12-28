# CLI Subagents in Claude Code

## Tools

The plugin is installed from a terminal with `csa setup`, or with `claude plugin marketplace add lunati228/CLI-Subagents` and `claude plugin install cli-subagents@cli-subagents`; no slash command is needed. It loads after a restart or `/reload-plugins`.

Run jobs with `csa` in the Bash tool: `csa run --watch ... --prompt-file <file>` with `run_in_background: true` starts a job and its heartbeat, `csa peek <JOB>` looks at it, `csa message <JOB> --watch` talks to it (see the main skill). They need `csa` on PATH. In auto mode, Claude Code's safety check decides on each `csa` call; in other modes the user approves `csa` Bash calls (an allow rule such as `Bash(csa:*)` saves the prompts).

The plugin's Agents pane in the Claude desktop app shows every job of this session, and a job's live feed (thinking, steps, messages) when the user opens it. It needs nothing from you.

The plugin's MCP tools appear as `mcp__plugin_cli-subagents_cli-subagents__subagent_start` and so on (or `mcp__cli-subagents__...` if the server was added by hand). `/cli-subagents:delegate <task>` runs the whole loop.

## Waiting

Don't poll. A background `csa run --watch` or `csa message --watch` exits when the job finishes, fails, is cancelled or asks you something, and Claude Code tells you then. It also exits, once, when another model runs than you asked for (`WRONG MODEL`); the job runs on until you cancel it. Background commands have no time limit in an interactive session; in a `-p` run they stop after 30 minutes, so add `--max-wait 1700` there and watch again after STILL RUNNING. Claude Code stops background commands when it exits; the jobs keep running, so after a restart run `csa watch <JOB>` again (`csa jobs` lists them).

For jobs started with `subagent_start`, a plugin hook wakes an idle session when the job finishes or asks a question, and `subagent_wait` may run up to an hour in the background. After a resume or compact, a hook lists finished jobs whose result nobody collected; read one with `csa result <JOB>` or `subagent_result`. Each result is delivered once.

## Stopping a job

csa starts the worker detached, so it survives a restart of Claude Code. Stopping the background watch doesn't stop the job: run `csa cancel <JOB>`. If you lost the job id, run `csa jobs`: it lists only the jobs this session started and their helpers, newest first, so any job it shows is yours. In the desktop app the session keeps its jobs across app restarts and rewinds. Never act on another session's jobs; `csa jobs --all-sessions` shows them only when the user asks about them. In auto mode, Claude Code's safety check may refuse a cancel the user didn't clearly ask for, for example when they asked you to redo the work another way. Don't look for another route around the refusal: give the user the job ID and `csa cancel <ID>`, or ask them to confirm the cancel.

## Continuing a job after a restart

A worker runs detached, so it keeps running when Claude Code restarts; when the PC is switched off, it stops and `csa jobs` shows the job as `lost`. Either way the job keeps its conversation. Find it with `csa jobs --resumable`, then `csa peek <JOB>`: if it, or the newest job of its chain, still runs, run `csa watch <JOB>` in the background; if it stopped and local rules allow continuing, use `csa message <JOB> --watch "<follow-up>"`. Follow local handoff rules if a fresh worker is required.

## Where the shared setup lives

Subagents on the user's other Claude accounts get everything from the main config folder (`~/.claude`, or `CLAUDE_CONFIG_DIR`). When you or the user add something new, put it there and every account has it on the next run:

| To add | Put it in |
|---|---|
| A skill | `~/.claude/skills/<name>/SKILL.md` (all projects) or `<project>/.claude/skills/<name>/SKILL.md` |
| A subagent definition | `~/.claude/agents/<name>.md` or `<project>/.claude/agents/` |
| A slash command | `~/.claude/commands/<name>.md` or `<project>/.claude/commands/` |
| A workflow | `~/.claude/workflows/` or `<project>/.claude/workflows/` |
| Rules | `~/.claude/rules/` or `<project>/.claude/rules/` |
| Instructions | `~/.claude/CLAUDE.md` (all projects) or `<project>/CLAUDE.md` |
| An MCP server | `claude mcp add --scope user ...` (all projects) or `<project>/.mcp.json` |
| A plugin | `claude plugin install <plugin>@<marketplace>` from a terminal (after `claude plugin marketplace add <owner/repo>`), or `/plugin install ...` in the main session |
| Settings, hooks, env, permissions | `~/.claude/settings.json` |

Never edit files inside `~/.cli-subagents/homes/`; those account folders are links to the setup above and are rebuilt before each run. Things that stay per account: the claude.ai login, claude.ai connectors, and browser logins for remote MCP servers (`/mcp` once per account). Tools built into the Claude desktop app itself (browser or terminal panes) belong to the app and aren't available to workers.

## Mixing CLIs

A Codex, Antigravity or OpenCode subagent started from here gets a note listing `~/.claude/CLAUDE.md`, the project's `CLAUDE.md` and `.claude/rules`, and your skill folders, and reads them first. Mention anything else it needs in the task.

OpenCode uses the user's OpenCode profile and is available when csa finds the v2 binary. Omit `model` to keep its configured default. Free models are for personal projects only. On supported Windows, OpenCode `edit` workers' shell commands run in csa's MXC sandbox; the review gate applies fixed rules, then the reviewer chain. See [OpenCode](../../../docs/opencode.md) for access levels and data terms.
