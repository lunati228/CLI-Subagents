# Codex: setup and use

CLI Subagents can run `codex exec` workers the same way it runs `claude -p` workers: in the background, on one of your accounts, with one shared setup. The host can be Claude Code (through the plugin) or any MCP host, Codex included.

Every worker is the official `codex` CLI with your own ChatGPT login. See [provider terms](research/provider-terms.md) for what OpenAI publishes about this kind of use.

If Codex exits with `Selected model is at capacity`, csa retries on the same account after 30, 60 and 120 seconds, resuming its thread when available; [configure capacity retries](configuration.md#model-capacity-retries) per runtime.

## Requirements

- Codex CLI installed and signed in (`codex login status`)
- The `csa` package installed (see the [Claude Code guide](claude-code.md#1-install))

With no extra Codex accounts configured, workers run on your normal Codex login (`~/.codex`, or `CODEX_HOME`).

When Codex is the host, it runs jobs with the MCP tools (`subagent_start`, `subagent_wait`, `subagent_peek`, `subagent_message`). Earlier versions installed four viewer agents in `CODEX_HOME/agents`; `csa setup --host codex` and `csa update` remove them. See [host setup](hosts.md#codex).

## Claude Code context in your own sessions

Run `csa context --install --target codex` (or `csa setup --host codex`), then open `/hooks` in Codex to review and trust the CLI Subagents SessionStart command. Review it again if the command changes. `csa context --status --target codex` checks the files and counts links; it doesn't grant or check trust.

The command runs `csa context hook` through the installed Python interpreter and hook shim. On startup, resume and after compaction it reads the session folder from stdin and sends the following to the model:

1. Your Claude folder's `CLAUDE.md` and `rules/*.md`.
2. `CLAUDE.md`, `.claude/CLAUDE.md`, `CLAUDE.local.md` and `.claude/rules/*.md`, from the outermost folder down to the working folder. The search stops at your home folder if you're inside it, otherwise at the drive root, up to 64 levels. A standalone `@path` line can import one level of Markdown or plain text (`.md`, `.txt`) relative to the importing file or via `~/`. The hook skips `AGENTS.md` files Codex already loads, but includes an imported workspace `AGENTS.md` above a child repository's root.
3. Up to 200 lines from each `projects/<slug>/memory/MEMORY.md`, with its path. This includes the repository's main checkout for linked worktrees and the working folder and its parents, nearest first, without repeats. Each non-alphanumeric character in the absolute path becomes a hyphen. Open individual notes only when needed.

Review these files and their imports before trusting the hook: they become model input even in projects where you haven't configured project hooks. The [four local samples](evidence/codex-context-hook.md) added roughly 5,300 to 10,600 tokens each. Codex measures [`additionalContextLimit`](https://learn.chatgpt.com/docs/hooks#large-hook-output) in approximate tokens. Above csa's limit of 120,000, Codex saves the full text in its temporary `hook_outputs` folder and sends the model the beginning, end and file path. If saving fails, the model gets only the preview. If the hook fails, the session continues and the [shared block](hosts.md#your-claude-code-context-in-codex-and-antigravity) tells the agent what to read.

csa links eligible, automatically discoverable Claude skills into `CODEX_HOME/skills` (Windows junctions, symlinks elsewhere). Existing names win. A top-level `disable-model-invocation: true` in the frontmatter keeps a skill out of automatic discovery. A refresh removes any link csa still owns for that skill. Extra accounts pick up the change at their next sync. If a link is present but Codex doesn't list the skill, check the file's YAML frontmatter and save it as UTF-8 without a byte order mark.

`csa context --remove --target codex` removes the block, the handler marked by its CLI Subagents status message in `hooks.json`, and only links that still point to the targets recorded in `CODEX_HOME/.csa-context-skills.json`. Add `--dry-run` to preview either installation or removal.

Extra account homes keep their own `hooks.json`. See [worker context](hosts.md#what-reaches-a-worker) for opt-in instruction delivery, compaction and secondary hook setup. The hook skips worker startup and resume to avoid sending the same context twice.

## Extra accounts

```bash
csa accounts add plus-2 --runtime codex
```

This creates `~/.cli-subagents/homes/codex/plus-2`, links in your shared setup, and opens `codex login` for that folder. Every command CLI Subagents runs for an extra account passes `cli_auth_credentials_store=file`, so each login lives in that account's own `auth.json` and never in a shared keyring entry. The tool never reads it.

Check everything with:

```bash
csa accounts --runtime codex
csa doctor --runtime codex
```

## What every account shares

| From the primary `CODEX_HOME` | How it reaches each account |
|---|---|
| `config.toml` (MCP servers, model defaults, features, profiles) | Written into the account folder before every run, table by table |
| `skills/`, `plugins/` entries | Linked one by one (junctions on Windows) |
| `AGENTS.md` | A hard link to your file |

The account's own `config.toml` keeps three kinds of tables that Codex writes per home: `[projects.*]` (folder trust), `[hooks.state.*]` and `[notice.*]`. Everything else comes from your primary file. Logins, sessions, history and the state databases stay per account. If an account folder already had its own `config.toml` the first time, it is kept as `config.toml.before-cli-subagents`.

This tool's own MCP server stays in the copied config, but every Codex worker, on the primary account too, is started with `-c mcp_servers.<name>.enabled=false` for it, so workers can't start subagents of their own. Instead each worker gets the `csa-parent` tools (`message_parent`, `ask_parent`, `check_parent_messages`) through `-c` overrides.

Workers start without `OPENAI_API_KEY`, `CODEX_API_KEY` or the host's `CODEX_HOME`, so they always use the account's own ChatGPT login.

## What a worker gets from a Claude Code session

When the job comes from Claude Code, a Codex worker receives:

- a short note in its prompt naming your Claude instruction files (`CLAUDE.md`) and skill folders, since Codex doesn't read them itself;
- the MCP servers the Claude session uses for that folder: user and local servers from `~/.claude.json`, approved servers from the project's `.mcp.json`, and servers of enabled plugins (named `<plugin>_<server>`). They are passed as `-c mcp_servers.<name>...` overrides for that job only; nothing is written to your Codex config. A server with the same name in your Codex config wins. `${VAR}` references are expanded the way Claude Code does it.

Values never go on the command line. A stdio server's `env` values are put into the Codex process environment and forwarded with `env_vars`; HTTP headers go through `env_http_headers`, and `Authorization: Bearer ...` through `bearer_token_env_var`. For example, a stdio server `fs` with `env = {API_KEY = ...}` and an HTTP server `web` with a bearer token become:

```
-c mcp_servers.fs.command="npx" -c mcp_servers.fs.args=["-y", "pkg"] -c mcp_servers.fs.env_vars=["API_KEY"]
-c mcp_servers.web.url="https://example.com/mcp" -c mcp_servers.web.bearer_token_env_var="CSA_MCP_1_WEB_TOKEN"
```

with `API_KEY=***` and `CSA_MCP_1_WEB_TOKEN=***` set in the worker's environment.

Turn it off with `share_parent_mcp = false` under `[codex]`. Jobs started from Codex itself never get this; they use your Codex config.

Servers that can't be expressed are skipped, and the job's warnings say why:

- claude.ai connectors (account-bound) are never shared, and neither is this tool's own server;
- SSE and WebSocket servers (Codex supports stdio and streamable HTTP only) and `headersHelper`;
- URLs with a password or query string, and arguments that look like they carry a credential (they would show in the process list);
- an `env` variable that clashes with a different value already in the worker's environment (or starts with `CODEX_`, `OPENAI_`, `CLI_SUBAGENTS_`);
- servers whose `${VAR}` isn't set, and project `.mcp.json` servers you haven't approved in Claude Code.

Servers that sign in through a browser (OAuth) have no token to pass on; log each Codex account in with `codex mcp login <name>`. The shared variables are also visible to commands the worker runs, subject to Codex's own `shell_environment_policy`. Research and sources: the top of `src/cli_subagents/mcp_translate.py`.

## Quota

After each attempt, CLI Subagents reads the last `rate_limits` snapshot from the thread's rollout file (`sessions/YYYY/MM/DD/rollout-*-<thread>.jsonl` in the account's folder) and nothing else from it. The 5-hour and weekly percentages show in `csa accounts --runtime codex` and rank accounts like Claude ones. When a job hits the limit, the snapshot's reset time sets the cooldown unless the error carries a Retry-After value.

Set optional `max_jobs_by_room` steps under `[codex]` to lower concurrency as the remaining 5-hour or weekly quota falls. Other caps still apply, and running jobs continue. See [Configuration](configuration.md#quota-scaled-caps).

## Web search

Codex workers use OpenAI's web search. Set its mode in CLI Subagents:

```toml
[codex]
web_search = "live"
```

Allowed values are `"disabled"`, `"cached"`, `"indexed"` and `"live"`. csa passes `-c web_search="<value>"` on both new runs and resumes. Leave the key unset to keep Codex's own default (`"cached"`).

## Reasoning summaries

New runs and resumes request `-c model_reasoning_summary="detailed"` by default. When Codex emits a completed reasoning summary, `csa follow` prints one `thinking:` line: its bold title and first sentence, or just the first sentence, capped at 200 characters. It does not print the full summary.

Your own `model_reasoning_summary` setting in the account's Codex `config.toml`, project config or active profile takes precedence. To change csa's fallback:

```toml
[codex]
reasoning_summary = "detailed"  # "concise", "auto", "none" or "off" also accepted
```

`"none"` requests no summaries; `"off"` adds no override and leaves Codex's defaults alone. These are the summary levels in the [official OpenAI configuration reference](https://developers.openai.com/codex/config-reference/), plus csa's `"off"` switch. Summaries depend on the model and account: on 2026-10-19, `gpt-6.1-sol` emitted one with `"detailed"` but none with its default or `"auto"`; `gpt-6-luna` on a free account emitted none even with `"detailed"`. A quiet reasoning stream does not mean the worker has stopped.

The live feed (`csa peek --json --since`, [live-feed.md](live-feed.md)) shows each reasoning summary in full as a `thinking` item. A terminal follow prints its title and first sentence.

## Using it

Pass `runtime: "codex"` to `subagent_start`, or `--runtime codex` to `csa run` and `csa start`.

| `access` | Codex flags |
|---|---|
| `read` | `-s read-only` (`sandbox_mode=read-only` when resuming) |
| `edit` | `--approve-for-me` (workspace-write sandbox, Codex's auto-review approves or denies escalations; the same settings as `-c` overrides when resuming) |
| `full` | `--dangerously-bypass-approvals-and-sandbox` |

`model` maps to `-m` and `effort` to `model_reasoning_effort` (see [Effort `max`](#effort-max)). `resume_job` continues a Codex thread with `codex exec resume` on the account that holds it. Codex cannot transfer a thread between account folders. With [strict pins](configuration.md#strict-pins), a conflicting transfer is refused. Otherwise a continuation that names another account (`csa message` / `csa resume --account`, or `account` on `subagent_message` / `subagent_resume`) stays on the owner account, and the continuation says so plainly.

### Effort `max`

Codex offers `max` for some models only. csa looks the model up in Codex's own list, `models_cache.json` in the account's folder (or the primary's, when the account has none for that model), and sends `max` when the model offers it. That needs Codex 0.138.0 or newer; older versions refuse a config with `max` in it.

If the requested effort is unavailable, a strict job refuses the downgrade. Otherwise the job starts at the highest level below `max` that the model offers, or at `xhigh` when csa can't read the list or doesn't know the model. It never does that silently: the first `[csa]` line and `csa peek` show the effort that runs, and they and the job's warnings give the reason, for example `effort lowered from max to xhigh (<model> offers low, medium, high, xhigh)`. A continuation asks for `max` again. Reviewers with `effort = "max"` follow the same rule.

## Limits

`codex exec --json` doesn't report remaining quota. CLI Subagents reads local rollout snapshots to rank accounts by usage and get reset times, as described in [Quota](#quota). It recognizes a usage-limit failure from the error message and cools that account down until the `Retry-After` value or reported reset time, or else for `cooldown_minutes` (default 60), never more than 7 days. The job then restarts on the next account with the partial output attached; a Codex thread isn't moved between accounts. Failover is on by default. `csa accounts reset <name> --runtime codex` clears a cooldown. Set `failover = "off"` under `[codex]` to stop at the limit instead.

## Notes

- Windows sandbox: without a `[windows] sandbox` setting in `~/.codex/config.toml`, Codex 0.162.1 has no sandbox backend (`codex doctor` says `sandbox backend: disabled`) and refuses every command in a sandboxed run, even reading a file. CLI Subagents fixes this for `read` and `edit` jobs by itself: when your Codex config sets no `[windows] sandbox`, it adds `-c windows.sandbox="unelevated"`. That needs no admin rights. Commands then run, writes inside the workspace work, and writes outside it (and outside Temp) are denied. `full` jobs bypass the sandbox and get nothing added. To change it, set `windows_sandbox` under `[codex]` in the CLI Subagents config: `"unelevated"` (default), `"elevated"` (needs admin rights once) or `"off"` (add nothing). A `[windows] sandbox` in your own Codex config always wins. `csa doctor --runtime codex` shows which one jobs will use. Details and sources: [the research note](research/codex-windows-sandbox.md).
- Network in the sandbox: Codex's `workspace-write` sandbox blocks network by default. With the `mxc` Windows sandbox that includes local sockets, so `dotnet test` hangs (VSTest's test host connects to its runner on 127.0.0.1 and gets `SocketException 10013`), and escalating the command didn't help in one case. CLI Subagents therefore gives `edit` jobs `-c sandbox_workspace_write.network_access=true`, on new runs and resumes; Claude Code edit jobs have network too. `read` jobs keep Codex's read-only sandbox, and `full` jobs have no sandbox. Set `network_access = false` under `[codex]` to keep Codex's default.
- On Windows the npm `codex` command is a `.cmd` shim. CLI Subagents runs its `codex.js` launcher with Node directly, which avoids `cmd.exe` quoting problems.
- Codex prints nothing to stdout except the JSON events, and the final answer is the last `agent_message`.
