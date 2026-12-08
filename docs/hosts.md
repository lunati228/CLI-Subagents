# Using CLI Subagents from each host

The host is the CLI your main session runs in. CLI Subagents is one MCP server, packaged as a plugin for Claude Code, Codex and Antigravity. Every host gets the same tools and the same skill. What differs is how you install it and how long a single tool call may wait.

First install the `csa` command once (Python 3.11+, no dependencies):

```bash
pipx install git+https://github.com/lunati228/CLI-Subagents
```

Then `csa setup` installs the plugin into every host below that is installed, using each host's own terminal commands, so an agent can run it for you. It skips what's already there, `--dry-run` shows the plan, and `--host` limits it to one host. It also registers account folders that are already logged in (`--account max-2=~/.claude-2`) and ends with what you still have to do, such as logins and restarts. The sections below give the commands it runs.

## Claude Code

From a terminal (this is what `csa setup` runs; checked with Claude Code 2.1.295):

```bash
claude plugin marketplace add lunati228/CLI-Subagents
claude plugin install cli-subagents@cli-subagents
claude plugin list
```

Claude Code 2.1.292 and later also take one command: `claude plugin install cli-subagents --marketplace lunati228/CLI-Subagents`. Inside a session the same thing is `/plugin install cli-subagents --marketplace lunati228/CLI-Subagents`, or `/plugin marketplace add lunati228/CLI-Subagents` then `/plugin install cli-subagents@cli-subagents` on older versions. A plugin installed from a terminal loads when Claude Code restarts, or after `/reload-plugins` in an open session.

If there is no `claude` command (the Claude desktop app often doesn't put one on PATH), `csa setup` looks for the copy bundled with the app. When it finds none, it adds the marketplace and enables the plugin in `settings.json` instead, keeping every other key and saving a backup:

```json
{
  "extraKnownMarketplaces": {
    "cli-subagents": { "source": { "source": "github", "repo": "lunati228/CLI-Subagents" } }
  },
  "enabledPlugins": { "cli-subagents@cli-subagents": true }
}
```

Claude Code installs the plugin from there on its next start. `csa setup --claude-route settings` takes this route on purpose.

You get the MCP server, the `cli-subagents` skill, `/cli-subagents:delegate`, the Agents pane in the desktop app (each job's state, heartbeat and live feed) and hooks that call `csa` (so `csa` must be on PATH). The main session runs jobs itself with `csa run --watch` in the background, `csa peek` and `csa message`; see [Claude Code](claude-code.md#running-jobs-one-background-command-per-job). The hooks wake an idle session when an MCP-started subagent finishes or asks a question and list uncollected results after a resume or compact. See [Claude Code](claude-code.md#messages-and-wake-ups). A `subagent_wait` call that runs longer than about two minutes moves to the background on its own (Claude Code 2.1.212+), and Claude gets a notification when it returns, so waiting doesn't block the session.

## Codex

Run `csa setup --host codex` to install the plugin.
The plugin commands it runs are:

```bash
codex plugin marketplace add lunati228/CLI-Subagents
codex plugin add cli-subagents@cli-subagents
codex plugin list
```

Codex reads the same plugin manifest as Claude Code (checked with Codex 0.162.1: `codex mcp list` then shows the `cli-subagents` server). In Codex the main session runs jobs with the MCP tools: `subagent_start`, `subagent_wait`, `subagent_peek`, `subagent_message`. See the [Codex host instructions](../skills/cli-subagents/hosts/codex.md).

Earlier versions installed four viewer agents (`cli-subagents-*.toml`) in `~/.codex/agents/` (or `CODEX_HOME/agents/`). Setup and `csa update` now remove them: csa's own copies are deleted, a changed file is backed up first (`<name>.csa-backup-<time>`, outside Codex's discovery), and `--dry-run` only lists them. Start a new Codex session afterwards.

Without the plugin, add the server yourself:

```toml
# ~/.codex/config.toml
[mcp_servers.cli-subagents]
command = "csa"
args = ["mcp"]
tool_timeout_sec = 300
```

Codex ends a single MCP call after a few minutes (300 seconds in the 0.162.1 source; older docs say 60), so CLI Subagents caps waits from Codex at 240 seconds. Call `subagent_wait` again until the jobs finish. `wait_seconds` on `subagent_start` and `subagent_status` is capped the same way.

## Antigravity

```bash
csa setup --host antigravity
agy plugin list
agy mcp list
```

Setup and `csa update` copy the shared skill into the
`cli-subagents-relays` plugin in `~/.gemini/config/plugins/`. They also register
the MCP server in `~/.gemini/config/mcp_config.json` with the full path to
`csa` and the arguments `mcp --host antigravity --neutral`. Repeat setup leaves
matching files untouched, backs up edited files, and preserves other MCP
servers. Desktop-only users can check both in Customizations. Start a new
session after setup.

In Antigravity the main session runs jobs with the `subagent_*` MCP tools
(start, short waits, peek, message), as with Codex. See the
[Antigravity host instructions](../skills/cli-subagents/hosts/antigravity.md).
Earlier versions put four viewer agents in the companion plugin's `agents/`
folder; setup and `csa update` remove them the same way as for Codex.
The wake-up hooks are Claude Code only.

## Your Claude Code context in Codex and Antigravity

A session you open yourself in the Codex app or CLI, or in the Antigravity app or `agy`, reads its own global instruction file and nothing from Claude Code. `csa setup` closes that gap without copying anything. When a Claude Code folder exists (`CLAUDE_CONFIG_DIR` or `~/.claude`), it adds a short block between `<!-- cli-subagents:context:start -->` and `<!-- cli-subagents:context:end -->` to:

- `AGENTS.md` in `CODEX_HOME` (default `~/.codex`), which the Codex CLI and app read for every project;
- `~/.gemini/GEMINI.md`, which the Antigravity app and CLI read for every project.

The block tells the agent to read your global `CLAUDE.md` and `rules/`, the `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md` and `.claude/rules/` files of the working folder and its parents, to use the skills in your Claude `skills/` folder, and where your project notes are (`projects/<slug>/memory/`, with the rule Claude Code uses for `<slug>`). It also maps the Claude Code tool names those files use to the app's own tools. The block holds paths and instructions only, no file contents.

Antigravity can read another skills folder through a discovery manifest, so setup also adds one entry for your Claude skills folder to `~/.gemini/config/skills.json`. The entry leaves out names that Antigravity's own skill folders already have, so your skills there keep winning. Codex has no setting for an extra skills folder; the block's pointer covers it there.

Text outside the markers is never changed, and the first change to an existing file keeps a copy beside it (`*.csa-context-backup`). Each job start rewrites a block whose version is older than csa's and refreshes the skills entry; it never adds a block you removed. `csa update` does the same.

```bash
csa context              # print the block
csa context --status     # where it is installed and whether it is current
csa context --install    # add or rewrite it (--target codex|antigravity, --dry-run)
csa context --remove     # take out only the block and csa's skills entry
```

`csa setup --no-context` leaves both files alone. MCP servers are not part of the block: each app keeps its own server list.

Jobs that csa starts in another CLI still get a short per-job note. When the worker's own global file already carries a current block, that note leaves out the global files and skill folders and keeps what belongs to the job's folder: the instruction files of the folder and its parents (up to your home folder inside it, else the drive root, for Claude Code; up to the git checkout root for Codex and Antigravity) and the folder's project notes.

## Any other MCP client

Register a stdio server with command `csa` and argument `mcp`. For example, in Cursor's `~/.cursor/mcp.json`:

```json
{ "mcpServers": { "cli-subagents": { "command": "csa", "args": ["mcp"] } } }
```

Copy the whole `skills/cli-subagents/` folder into the client's skills if it supports them. This keeps `SKILL.md` and its linked `hosts/*.md` notes together. If the client accepts only rules text, inline `SKILL.md` and the relevant host note.

## Which subagent CLI runs the work

That's chosen per job with `runtime` (`claude`, `codex`, `antigravity` or `opencode`), independent of the host. A Codex session can start Claude Code subagents and the other way round. A subagent in a different CLI than its host gets a short note naming the host's instruction files (the job folder's and its parents'), skill folders and project notes, so it can follow the same conventions without anything being copied. With the [shared-context block](#your-claude-code-context-in-codex-and-antigravity) in place, the note names only what belongs to the job's folder.

OpenCode is a worker only in this version, so there is no `csa setup --host opencode`. csa discovers the `opencode` v2 binary automatically; an absent binary adds no setup requirement, and `[opencode] enabled = false` turns it off. Its native relay files are installed alongside the other relays, but jobs need the binary. Free models are for personal projects only. See [OpenCode](opencode.md) for model defaults, data terms and the sandbox (csa's own on Windows; on macOS and Linux, Fence if you install it).
