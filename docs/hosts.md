# Using CLI Subagents from each host

The host is the CLI your main session runs in. CLI Subagents is one MCP server, packaged as a plugin for Claude Code, Codex and Antigravity. Every host gets the same tools and the same skill. What differs is how you install it and how long a single tool call may wait.

First install the `csa` command once (Python 3.11+, no dependencies):

```bash
pipx install git+https://github.com/lunati228/CLI-Subagents
```

Then `csa setup` installs the plugin into Claude Code, Codex and Antigravity where installed, using each host's own terminal commands, so an agent can run it for you. It skips what's already there, `--dry-run` shows the plan, and `--host` limits it to one host. It also registers account folders that are already logged in (`--account max-2=~/.claude-2`) and ends with what you still have to do, such as logins and restarts. The sections below give the commands it runs.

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

When a Claude Code folder exists (`CLAUDE_CONFIG_DIR` or `~/.claude`), `csa setup` adds a short block between `<!-- cli-subagents:context:start -->` and `<!-- cli-subagents:context:end -->` to:

- `AGENTS.md` in `CODEX_HOME` (default `~/.codex`), which the Codex CLI and app read for every project;
- `~/.gemini/GEMINI.md`, which the Antigravity app and CLI read for every project.

The block tells the agent where to find your global and project instructions, skills and notes. It asks the agent to read missing context at startup and after every compaction or summary, including the memory indexes of parent folders. It also maps Claude Code tool names to the app's own tools.

**Codex:** setup adds a [SessionStart hook](codex.md#claude-code-context-in-your-own-sessions) to `CODEX_HOME/hooks.json` and links Claude skills into `CODEX_HOME/skills`. Review the hook with `/hooks` in Codex. Once trusted, it sends instruction files and the first 200 lines of each relevant `MEMORY.md` to the model on startup, resume and compaction. Until then, the block tells the agent to read the files in small batches.

**Antigravity:** setup adds one entry for your Claude skills folder to `~/.gemini/config/skills.json`. It excludes names that Antigravity's own skill folders already have. Antigravity relies on the block for instructions and notes.

For skills marked `disable-model-invocation: true` in the top level of `SKILL.md` frontmatter, csa skips the Codex link and adds the name to Antigravity's exclusions. The shared block and cross-host notes tell agents to use these skills only when you or a plan you approved explicitly name them. You can still ask the agent to read the original `SKILL.md`.

Text outside the markers stays in place. The first change to an existing file keeps a copy beside it (`*.csa-context-backup`). Job starts from the same installation and `csa update` refresh existing installations, including adding the Codex hook and links to older block-only setups. They never add a block you removed.

```bash
csa context              # print the block
csa context --status     # where it is installed and whether it is current
csa context --install    # add or rewrite it (--target codex|antigravity, --dry-run)
csa context --remove     # remove csa's block, hook, skill links and manifest entry
```

`csa setup --no-context` skips these changes. MCP servers are not part of the block: each app keeps its own server list.

### What reaches a worker

A cross-CLI job receives a note pointing to relevant parent instructions, project skills and memory on each launch and continuation. Managed Antigravity homes also get a filtered skills manifest. Paths resolve against the source home. Existing native names win. Custom manifests with unsupported selectors stay local. Keep a single copy of each skill, including any reference files it uses.

To send the contents of Claude instructions and up to 200 lines from each relevant memory index to workers, first review what those files contain. Enable `worker_context = true` under the existing `[codex]` or `[antigravity]` section of your CSA config only for providers you trust with this data. It defaults to false. Both homes need the shared block. Codex receives the text on stdin. Antigravity receives a private per-attempt `GEMINI.md`. When the combined file would exceed 24,000 bytes, CSA warns and keeps the original pointers. An unmanaged Antigravity home has no private copy.

To require project documents for a particular job, add `--read-first plan.md --read-first research/notes.md` or pass `read_first` as a list to `subagent_start`. Use regular UTF-8 Markdown files under the job folder, up to 128 KiB combined. CSA checks them again on each launch and resume. Missing or oversized files stop the job. Antigravity requires a managed home with room in its 24,000-byte rule budget. Moving a continuation changes where those relative paths resolve.

Claude workers use a compact hook for required documents. Codex can reload them on compaction with a trusted SessionStart hook. For a secondary Codex home use `csa context --target codex --account NAME --install --dry-run`, inspect the result, then omit `--dry-run` and review `/hooks` in that account. Use `--remove` with the same target and account to undo it. This manages only the CSA handler. Login, trust and other hooks remain local. Antigravity has no equivalent compaction event in this integration.

Delivery cannot establish that the model followed a rule. Keep safety checks in the runtime and Git hooks. Native subagents use the host's own permissions and context rules.


## Rovo CLI

Use [Rovo CLI](https://community.atlassian.com/forums/discussion/3315222/introducing-rovo-cli-beta/p1)
as the host for workers you already have set up. Run `rovo mcp` to open
`~/.rovo/mcp.json` and merge this entry into your existing `mcpServers`:

```json
{
  "mcpServers": {
    "cli-subagents": {
      "command": "csa",
      "args": ["mcp", "--host", "rovo"],
      "transport": "stdio"
    }
  }
}
```

In Rovo, use `/mcp` to check that `cli-subagents` lists tools such as
`subagent_start`. Rovo is a host only. Choose an existing worker for the job.

`--host rovo` opts into [project instructions](https://support.atlassian.com/rovo/docs/use-memory-in-rovo-dev-cli/).
For new Claude Code, Codex and Antigravity sessions in a Git checkout, csa
points the worker to existing `AGENTS.md` files from the checkout root down
to the job folder. The worker can read those files. The note skips symlinks,
`AGENTS.local.md` and personal files in `~/.rovo`. For plain MCP without
Rovo project hints, use `"args": ["mcp"]`.

## Any other MCP client

Register a stdio server with command `csa` and argument `mcp`. For example, in Cursor's `~/.cursor/mcp.json`:

```json
{ "mcpServers": { "cli-subagents": { "command": "csa", "args": ["mcp"] } } }
```

Copy the whole `skills/cli-subagents/` folder into the client's skills if it supports them. This keeps `SKILL.md` and its linked `hosts/*.md` notes together. If the client accepts only rules text, inline `SKILL.md` and the relevant host note.

## Which subagent CLI runs the work

That's chosen per job with `runtime` (`claude`, `codex`, `antigravity` or `opencode`), independent of the host. A Codex session can start Claude Code subagents and the other way round. A subagent in a different CLI than its host gets a short note naming the host's instruction files (the job folder's and its parents'), skill folders and project notes, so it can follow the same conventions. With the [shared-context block](#your-claude-code-context-in-codex-and-antigravity) in place, the note names only what belongs to the job's folder.

OpenCode is a worker only in this version, so there is no `csa setup --host opencode`. csa discovers the `opencode` v2 binary automatically; an absent binary adds no setup requirement, and `[opencode] enabled = false` turns it off. Free models are for personal projects only. See [OpenCode](opencode.md) for model defaults, data terms and the sandbox (csa's own on Windows; on macOS and Linux, Fence if you install it).
