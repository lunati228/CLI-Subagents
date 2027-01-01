# CLI Subagents

Give your coding agent subagents that run in your other agent CLIs and on your other accounts, all with the same tools.

CLI Subagents manages the subscriptions and integrations you already pay for, so any of your agents can start any other: Claude Code can hand work to Codex, Gemini or a model through OpenCode, Codex can start Claude, and so on. You stay in the agent you work in. It is an alternative to multi-agent apps such as T3 Code, with more control: for every job you choose the CLI, account, model, effort and access, and you set the limits, spend caps and review rules each account runs under in one config file. Nothing in it assumes a particular set of accounts; you describe yours in that file.

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Status: early development](https://img.shields.io/badge/status-early%20development-orange.svg)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

Your main session, in Claude Code, Codex or Antigravity, can start subagents in Claude Code, Codex, Antigravity or OpenCode. Workers use your existing MCP servers and instructions. Accounts in the same CLI share its skills, plugins and settings too. Eligible jobs can move to another account on a usage limit. Use [strict pins](docs/configuration.md#strict-pins) to keep a named account, model or effort. OpenCode uses one profile; its free-model IP limit does not trigger account rotation.

It installs as a plugin in Claude Code, Codex and Antigravity, and works as a plain MCP server in any other MCP client.

```mermaid
flowchart LR
    host["Your main session<br/>Claude Code · Codex · Antigravity"]
    core["CLI Subagents<br/>jobs · accounts · messages"]
    shared[("Your setup<br/>MCP servers · skills<br/>plugins · instructions")]
    w1["Claude Code<br/>account 2"]
    w2["Claude Code<br/>account 3"]
    w3["Codex<br/>account 1"]
    w4["Antigravity<br/>Gemini"]
    w5["OpenCode v2<br/>your model or free DeepSeek"]

    host -- "start · wait · message" --> core
    core --> w1 & w2 & w3 & w4 & w5
    shared -. "one shared pool" .-> w1 & w2 & w3
```

## What you get

- Subagents that feel built in. Start one, keep working, and get the result back when it's done. In Claude Code one background command per job does it: `csa run --watch` starts the job and waits without model calls, then exits with a short summary when the job finishes or asks you something. `csa peek` shows what a job is doing without disturbing it, and `csa message` talks to it directly. In the Claude desktop app, the Agents pane shows each job, and opening one shows its live feed: the worker's thinking, steps and messages as they happen, for every CLI and model that streams them. See [Claude Code](docs/claude-code.md#running-jobs-one-background-command-per-job). Claude Code's hooks also wake an idle session when an MCP-started subagent finishes or asks a question, and list any uncollected results after you resume.
- Two-way messages. A subagent can send progress notes or ask a question and wait for the answer; you can send it follow-ups while it works, and each message is delivered once.
- Jobs you can always continue. A job that stopped (usage limit, cancel, timeout, or the PC switched off) keeps its worker conversation and continues where it stopped, with its overrides, waiting for a free slot when a cap is full. `csa message JOB --watch "<follow-up>"` continues it; `csa peek JOB` first shows whether it, or the newest job of its chain, still runs, and csa refuses to resume a job that does. `csa jobs --resumable` lists those jobs. `csa jobs` lists only the calling session's jobs and their helpers (in the desktop app, across restarts and rewinds); `--all-sessions` shows everyone's. The machine-readable feed works differently. `csa jobs --json` includes active jobs across sessions. Add `--session ID` to restrict the feed. `csa message JOB --access edit --cwd <worktree> "<next phase>"` switches a job's access (up or down), folder or extra folders as it continues; a running job is paused first and keeps its conversation. `csa pause JOB` pauses a running job on its own (it counts against no limit while paused), `csa resume JOB` continues it, and `csa cancel JOB` cancels a paused job for good.
- One setup for every account. Your MCP servers, skills, plugins, agents, `CLAUDE.md`, project memory and settings are shared from your normal config folder through links and launch flags, not copied. Only the login differs per account.
- Automatic account switching. Claude Code and Codex report each account's 5-hour and weekly usage, and new work normally goes to the account with the most room. For Claude, you can [use earlier weekly resets first](docs/configuration.md#claude-weekly-resets) and save your active Desktop subscription for later. If a Claude, Codex or Gemini account hits its limit mid-task, the job continues on the next account (a Claude conversation moves with its transcript). Failover is on by default and can be turned off per CLI.
- Limits handled for you. Plan presets and extra caps are opt-in. By default, `max_jobs_per_account = 1` runs one worker per account and queues extra jobs. `usage_ceiling = 0.95` blocks new starts on accounts with known usage at or above 95%. Set a plan or extra caps to refuse starts that would go over them, with one line that says what to do instead.
- Only the user can lift a limit for one start, with their own words: `--override "<their words>"` for more parallel jobs or a start past the usage ceiling, `--override-spend` for a soft spend cap, `--override-model` for a model and effort their [model rules](docs/configuration.md#model-rules) refuse (`override`, `override_spend` and `override_model` in the MCP tools). None lifts another's limit. Never set one on your own judgment; use it only when the user asked for it in this conversation, or confirmed after you warned them and told them how much of the 5-hour window is left. Real usage-limit cooldowns, hard spend caps, the models and efforts an account offers, login, depth and access always apply. See [configuration](docs/configuration.md#user-authorized-overrides).
- Your Claude Code context in sessions you open yourself. `csa setup` adds a short block to Codex's `AGENTS.md` and Antigravity's `GEMINI.md` that points at your `CLAUDE.md` files, rules, skills and project notes, so a Codex or Antigravity session started by hand begins with the same context. Antigravity also reads your Claude skills folder directly. Nothing is copied, and your own text in those files stays as it is. See [Hosts](docs/hosts.md#your-claude-code-context-in-codex-and-antigravity).
- Optional delegation rules. Preview a template with model tiers with `csa rules`, then choose whether to install it. See [Delegation rules](docs/delegation.md).
- Mixing CLIs. A Claude Code session can hand a task to Codex, Gemini (through Antigravity) or OpenCode. Which instruction files and MCP servers reach the worker depends on the [runtime and access level](docs/hosts.md#what-reaches-a-worker). OpenCode v2 needs no csa setup: it becomes available when `opencode` is on PATH, unless `[opencode] enabled = false` turns it off. It keeps your OpenCode default model, or uses `opencode/deepseek-v4.1-flash-free` when none is set. Free models are for personal projects only; see [OpenCode](docs/opencode.md).
- Safety checks. `read` jobs get read-only tools. Claude and Codex `edit` jobs use their own review modes. Gemini workers run behind csa's fixed rules plus a chain of separate reviewer models (Claude Haiku at medium effort, then GPT-6 Luna at medium effort on the primary Codex account by default), with Antigravity's sandbox for `edit` jobs. On supported Windows, OpenCode `edit` workers' shell commands run in csa's [MXC sandbox](#sandbox); the review gate applies fixed rules, then the reviewer chain. Ordinary builds and tests inside the sandbox can pass the fixed rules; other commands need review. Skipping permissions is an explicit choice per job.
- Credentials stay with the vendor CLI. Model calls use your own login or provider configuration, including OpenCode's anonymous free models. csa does not copy credentials between runtimes.
- Nothing to install besides Python 3.11. Pure standard library, with its own small MCP server.

## Install

1. Install the `csa` command:

   ```bash
   pipx install git+https://github.com/lunati228/CLI-Subagents
   ```

2. Add the plugin to the CLI you work in:

   | Host | Command |
   |---|---|
   | Claude Code | `/plugin install cli-subagents --marketplace lunati228/CLI-Subagents` in a session, or `claude plugin install cli-subagents --marketplace lunati228/CLI-Subagents` in a terminal |
   | Codex | `csa setup --host codex` installs the plugin |
   | Antigravity | `csa setup --host antigravity` installs the plugin and registers the MCP server for the app and CLI |
   | Any MCP client | Server command `csa` with argument `mcp` |

3. Optional: add your other accounts, each with the CLI's own login.

   ```bash
   csa accounts add max-2
   csa accounts add plus-2 --runtime codex
   csa doctor --runtime claude
   csa doctor --runtime codex
   ```

`csa setup` can do step 2 for every installed CLI and register account folders that are already logged in; see [For AI agents](#for-ai-agents).

That's it. Ask your main session to use a subagent, or use `/cli-subagents:delegate <task>` in Claude Code. Details per host are in [docs/hosts.md](docs/hosts.md).

### Claude Desktop status band

The Claude Code plugin includes **csa status** for the Desktop app's Code tab. The band shows context, Claude's plan limits, prompt-cache idle time and the active subagent count. Click the count to see native agents and csa jobs, including their latest heartbeats. Click a csa job to see its recent tool calls and output, then click **Refresh** to read the latest snapshot. **Show all jobs** adds jobs from other sessions and recent finished jobs. Jobs with no session ID are matched by working directory.

Click **Usage** for account limits, reset countdowns, spend caps and session details. **Claude · this app** shows the app's own limits. The other accounts come from csa, and their figures are marked stale after 30 minutes. The Desktop Code engine needs `csa` on its PATH with `jobs --json`, `usage --json` and `peek <job> --json`. The app's own account limits remain visible if csa is unavailable.

If you already use `desktop-statusline`, disable it in **Installed** under `/plugin`. With both enabled, the bands can duplicate, and `desktop-statusline` 0.2.0 can hide the csa controls depending on hook order. To switch back, turn off **csa status band** in the CLI Subagents plugin's configuration and re-enable `desktop-statusline`. Reload plugins or reopen the Desktop Code session after changing the setup.

### Codex and remote workers

Click **CLI Subagents** in the Codex sidebar or open it as a tab in a thread. Both shortcuts open the [read-only panel](docs/codex-panel.md) without a prompt. If your client lacks MCP Apps support, `csa panel` opens the same view in a browser.

**Agents** shows this session’s jobs. Choose **All** to see jobs across sessions or when the host supplies no session ID. **Usage** shows cached account limits and **Spend** shows available cost estimates.

Both panels label local jobs and [remote jobs](docs/remote-status.md). Remote details are read-only. Check the original launcher if a job stops reporting. The account count includes occupied slots, even when the worker runs elsewhere.

## For AI agents

To have your agent (Claude Code, Codex, Antigravity or another) install this for you, paste a prompt like this:

```text
Install CLI Subagents from https://github.com/lunati228/CLI-Subagents. Follow the
"For AI agents" section of its README: install the csa command, run csa setup,
and register my other account folders: <name>=<folder>, <name>=<folder>.
Then tell me exactly what I still have to do myself.
```

Follow the [installation checklist](llms-install.md) for account setup, permissions, optional rules, verification and updates. The [host guide](docs/hosts.md) covers manual installation and MCP-only clients. For repository work, read [AGENTS.md](AGENTS.md).

## Status

| Subagent CLI | State | Guide |
|---|---|---|
| Claude Code (`claude -p`) | Works | [Claude Code](docs/claude-code.md) |
| Codex (`codex exec`) | Works | [Codex](docs/codex.md) |
| Codex over SSH (`csa remote`) | Opt-in Linux host or personal GitHub Codespace. Returns reports and reviewable Git patches. | [Remote workers](docs/remote-workers.md) |
| Codex Cloud (`csa cloud`) | Opt-in on Windows x64. Requires desktop collection and local review. | [Cloud batches](docs/codex-cloud.md) |
| Antigravity (`agy`, Gemini) | Works; extra accounts at your own risk | [Gemini](docs/gemini.md) |
| OpenCode v2 (`opencode run`) | First version; fake-CLI tests, live verification pending | [OpenCode](docs/opencode.md) |
| Cursor, Gemini CLI, Copilot, others | Researched | [CLI comparison](docs/research/cli-permissions-and-headless.md) |

Tested live on Windows with Claude Code 2.1.299, Codex 0.162.1 and Antigravity 1.4.0; the test suite also runs on macOS and Linux in CI.

## How the shared setup works

Your normal config folder (`~/.claude`, `~/.codex`) is the one pool. Each extra account gets its own folder that holds only its login, state and session history. Before every run CLI Subagents points that folder at the pool:

- folders such as `agents/` and `commands/` become one link to yours, and each skill is linked by name;
- `CLAUDE.md` and `AGENTS.md` are hard links to your files, so it's the same file on disk;
- project memory is linked to your main project memory;
- your settings, MCP servers and plugins are passed to the worker as launch flags (`--settings`, `--mcp-config`, `--plugin-dir`), minus anything that would pick a different login;
- for Codex, your `config.toml` is written into the account folder, which keeps its own trust and notice tables.

OpenCode workers keep your existing OpenCode profile and XDG directories. csa supplies instruction files and access rules through generated config. The review gate limits `read` and `edit` jobs to the `csa-parent` channel. Only `full` jobs can inherit other parent MCP servers. OpenCode plugins remain OpenCode's own; csa does not translate plugins between CLIs.

Nothing in your own folders is moved or rewritten. One limit: tools built into the Claude desktop app itself (its browser or terminal panes, for example) belong to the app, not to your config, so CLI workers can't have them. See [what reaches a worker](docs/hosts.md#what-reaches-a-worker) for profile, permission and context limits. `csa doctor --live` starts a tiny job on each account and compares exactly what each one loaded.

## Sandbox

On supported Windows, each OpenCode shell command runs in a fresh [MXC](https://github.com/microsoft/mxc) process container. Commands can write only to the workspaces and container temp, with git and agent settings protected. Fixed-rule builds and tests get no internet egress (host loopback is allowed); reviewer-approved commands get egress. OpenCode, its file tools, the gate and reviewers stay on the host with normal state and logins. File tools rely on the gate, and read jobs run no commands.

- `csa setup` installs it: a one-time download of about 540 MB, checked against the pinned release's size, SHA-256 and Microsoft signatures, of which about 37 MB stays installed. `csa update` keeps it current, `csa doctor` checks it, and `--no-sandbox` skips it.
- It's on by default on Windows 11 24H2 (26100.9278), 25H2 (26200.9278) and later. A job that should run in it fails with a clear message instead of running without it.
- To run without it, set `enabled = false` under `[sandbox]` in `~/.cli-subagents/config.toml`.
- Codex and Antigravity use their own sandboxes. Claude Code workers and macOS and Linux aren't covered yet.

What it allows and its known limits (Git Bash can't start inside, `.git` is read-only) are in [Sandbox](docs/sandbox.md).

## Using your accounts

All of this runs through each vendor's official CLI with your own login or OpenCode's anonymous free models: the same thing you'd get by opening a terminal and typing the task yourself. Anthropic documents running several accounts side by side with separate config folders, and OpenAI ships its own plugin that runs Codex from Claude Code. Google's Antigravity FAQ rules out wrapping `agy` on consumer plans and automating account rotation, so the Antigravity runtime uses your one signed-in account unless you add more yourself. Extra accounts are marked use at your own risk; once added, they're used the same way as for Claude and Codex, and `failover = "off"` turns switching off. The details and quotes are in [provider terms](docs/research/provider-terms.md); each vendor's terms apply to your accounts. OpenCode's free-model limits and unpaid-content terms are covered in [OpenCode](docs/opencode.md#free-model-limits-and-data-terms).

## Repository layout

```text
src/cli_subagents/      Core: jobs, account pool, shared setup, messages, MCP server, csa CLI
  runtimes/             Claude Code, Codex, Antigravity and OpenCode adapters
  agy_review/           The review gate reused by Antigravity and OpenCode workers
  sandbox/              The MXC sandbox for workers on Windows: install, policy, launcher
.claude-plugin/         Claude Code and Codex plugin manifest and marketplace
plugin.json, mcp_config.json   Antigravity plugin
skills/cli-subagents/   The skill that teaches the host agent how to use subagents
commands/               /cli-subagents:delegate
tests/                  Unit and end-to-end tests with fake CLIs
adapters/antigravity/   The original standalone AGY server (superseded)
docs/                   Guides, design and research
```

## Documentation

| Document | Contents |
|---|---|
| [Hosts](docs/hosts.md) | Install and use from Claude Code, Codex, Antigravity and other MCP clients |
| [Claude Code](docs/claude-code.md) | Accounts, what is shared, switching, troubleshooting |
| [Codex](docs/codex.md), [Gemini](docs/gemini.md) and [OpenCode](docs/opencode.md) | The other subagent CLIs |
| [Configuration](docs/configuration.md) | `config.toml`, files, environment |
| [Sandbox](docs/sandbox.md) | The Windows sandbox for workers: what it allows, setup, limits |
| [Picking a pool](docs/pick.md) | `csa pick`: your order of models and accounts per tier and kind of work, with room and start lines |
| [Throwaway copies](docs/scratch.md) | `csa scratch`: a copy of your checkout for an agent, with uncommitted files; compare, land or remove it |
| [Account pins](docs/account-pins.md) | `csa pin`: keep one session's workers and helpers on the account you named |
| [Delegation rules](docs/delegation.md) | Optional model tiers, work folders and helper limits |
| [Design](docs/design.md) | Architecture, decisions and what was verified |
| [Research](docs/research/) | CLI comparison, prior art, multi-account tools, provider terms |

## Contributing

Issues and pull requests are welcome. Run the tests before sending a change:

```bash
python -m unittest discover -s tests -t tests
```

Set `PYTHONPATH` to `src:tests` on POSIX or `src;tests` on Windows first. See the [verification skill](.agents/skills/verify-csa/SKILL.md) for isolated CLI and MCP checks. New runtime adapters should keep the vendor's binary unmodified, leave authentication to it, and default to its safer permission mode.

## License and credit

Created by [lunati](https://github.com/lunati228). Licensed under [Apache-2.0](LICENSE). If you redistribute it or build on it, keep the [NOTICE](NOTICE) file. To cite the project, use [CITATION.cff](CITATION.cff).

The csa status band is adapted from George Liu's MIT-licensed [desktop-statusline 0.2.1](https://github.com/centminmod/claude-plugins/tree/f7ae347f190d4064a92321f98d96ac01583ab9af/plugins/desktop-statusline). Its [license and copyright notice](hooks/csa-status/LICENSE) are included.
