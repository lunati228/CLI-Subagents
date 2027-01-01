# Configuration

CLI Subagents keeps everything under `~/.cli-subagents/` (or `CLI_SUBAGENTS_HOME`). `csa accounts add` writes the config for you; edit it by hand for the other options. When csa saves the file (`csa accounts add`, `remove`, `enable` or `disable`, and `csa setup --account`), it writes it again from the settings it knows, so comments and keys it doesn't recognize are dropped. Before each save that changes the file, csa copies the old version to `config.toml.<YYYYMMDD-HHMMSS-microseconds>.bak` in the same folder and keeps the five newest of these backups, so you can copy comments or keys back from there.

## Model capacity retries

When a worker exits because the model is temporarily overloaded, csa retries on the same account. It resumes the conversation if the CLI supplied a session ID; otherwise it repeats the task. The default waits are 30, 60 and 120 seconds. The CLI's own retries finish before csa starts this schedule.

Set these keys under `[claude]`, `[codex]`, `[antigravity]` or `[opencode]`:

```toml
[codex]
capacity_retries = 3          # additional attempts; 0 disables capacity retries
capacity_retry_seconds = 30   # initial wait, doubled for each retry
```

`capacity_retries` must be a nonnegative integer; `capacity_retry_seconds` must be a positive integer. Both default to the values above for every runtime. During a wait, status shows the retry number and delay, and `csa follow` prints a `[csa] model at capacity, retrying in 30 s (1 of 3)` notice with its job ID and token. The account slot stays reserved, and cancellation and the task timeout still apply. Capacity retries and waits share the task's timeout budget. Exhausting the retries ends the job as `error` with `model at capacity after 3 retries`. Capacity failures do not set quota cooldowns or switch accounts.

See [the signal research](research/capacity-errors.md) for the overload messages each runtime recognizes.

OpenCode jobs use the same schedule when the connection to the provider drops, the provider times out or its server fails. The notices then say `connection lost`, `provider timed out` or `provider server error` instead of `model at capacity`, and each retry is listed in the job's warnings with the original error. If OpenCode hid the error behind an earlier cancelled question and csa can't tell what it was, the notice says `stopped by an error OpenCode did not report`. Other errors (a missing model, a failed login, a sandbox problem) still end the job at once.

## Proxy and usage-limit hooks

Two generic settings work under every runtime (`[claude]`, `[codex]`, `[antigravity]`, `[opencode]`), and an account entry may override either for its own jobs.

`proxy` points workers at an HTTP proxy:

```toml
[opencode]
proxy = "http://127.0.0.1:25345"   # example; unset or empty means no proxy env vars are added
```

Workers get `HTTP_PROXY`, `HTTPS_PROXY` and their lowercase forms set to that value, and `NO_PROXY`/`no_proxy` set to any existing `NO_PROXY`/`no_proxy` entries merged with `localhost`, `127.0.0.1` and `::1`. An account's `proxy` replaces the runtime's for that account's jobs.

`on_limit` names a command to run when an attempt ends at a usage limit, including a shared provider limit that no other account can solve. It runs without a shell. A small tokenizer splits the string on whitespace except inside `'...'` or `"..."` spans, and removes the quote characters, so `"C:\a b\tool.exe"` and `--msg="hello world"` each stay one word. Inside double quotes, `\"` is a literal quote and `\\` a literal backslash; every other backslash is literal, so Windows paths survive, and a single quote is literal inside double quotes and vice versa (a single quote starts a span only at a word's start or after `=`, so `don't` stays one word). An unterminated quote is reported as a failed hook (below), never a crash. There are no pipes, chaining, redirection or variable expansion; quote a path that contains spaces. The hook is synchronous and contained: csa waits for the hook process itself (its stdout and stderr go to files in the job folder, so a helper it spawns that inherits stdout cannot delay exit detection), and when the hook exits or times out csa ends its whole process tree, so background helpers the hook leaves running are ended as well, and are not a supported way to keep something running. The hook's combined stdout and stderr are capped (16 MiB, checked while it runs); exceeding the cap ends the hook as failed, and only the last output line, read from a bounded tail of the log files, is recorded. The command gets these environment variables: `CSA_LIMIT_RUNTIME`, `CSA_LIMIT_ACCOUNT`, `CSA_LIMIT_MODEL` (empty when the job named no model and the runtime has no default), `CSA_LIMIT_JOB`, `CSA_LIMIT_AT` (epoch seconds when the limited attempt started), `CSA_LIMIT_RESETS_AT` (epoch seconds, only when the limit reported a reset time), `CSA_LIMIT_MESSAGE` and `CSA_LIMIT_KIND` (`usage_limit`, or `error` when `on_limit_for_errors` started it). If a proxy is configured, the hook's `HTTP_PROXY`/`HTTPS_PROXY` carry it with any userinfo removed (`scheme://host:port` only): the hook's last output line is recorded in the job's warnings, so a hook that echoed its environment would otherwise persist proxy credentials there. Workers keep the configured proxy URL unchanged.

The exit code is the contract:

- Exit 0, within `on_limit_timeout` seconds: csa clears the account's cooldown (a pool cooldown included) and resumes the same job on the same account in the same conversation, up to `on_limit_retries` times per job. The status line reads `usage limit; on_limit succeeded, resuming`. The exit code and the command's last output line are recorded on the attempt and in the job's warnings.
- Anything else (nonzero exit, timeout, or the command cannot start): the job behaves exactly as it would without a hook: the cooldown is published and the job finishes at its usage limit or fails over, as configured.

```toml
[opencode]
on_limit = "C:/tools/switch-network-exit.cmd"  # example: a command that frees the limit, e.g. one that switches the network exit
on_limit_timeout = 120   # seconds; default 120
on_limit_retries = 3     # hook-driven resumes per job; default 3; 0 turns the hook off
on_limit_for_errors = false   # true: also run the hook after connection, server and capacity errors
```

With `on_limit_for_errors = true` (runtime section only), the hook also runs when a job stops at a capacity error or, for OpenCode, a connection or server error, so a job never switches its network exit mid-run but does when it is interrupted anyway. After exit 0 the job resumes at once. If the hook fails, the job falls back to the capacity retries above instead of ending. Both kinds of hook runs count toward `on_limit_retries`.

Jobs limited at the same time on the same account share one hook run: csa holds a per-(runtime, account) lock under `state/` while the command runs, and keeps the last successful run's time there. A job whose limited attempt started before that success resumes without running the command again, so a burst of limited jobs runs it once. Waiting for the lock is re-checked against that success stamp every few seconds, and is bounded by `on_limit_timeout` + 60 seconds + `on_limit_retries` × `on_limit_timeout`; if the bound expires first, the hook counts as failed and the job follows the usual usage-limit path.

An account entry can override any of the three keys (`on_limit`, `on_limit_timeout`, `on_limit_retries`) for its own jobs; unset account keys fall back to the runtime's.

## OpenCode discovery

OpenCode is available without account registration when csa finds `opencode` on PATH. If it is missing, csa leaves it out of the available runtimes and checks again on later starts. OpenCode v2 (`@opencode/cli`) is required; v1 gets a clear upgrade message. To disable discovery:

```toml
[opencode]
enabled = false
```

`enabled` defaults to `true`. Optional `binary` overrides detection, and `default_model` overrides your OpenCode model for csa jobs. An explicit job model has priority. Without either override, csa keeps the model in your OpenCode config; if none is set, it chooses `opencode/deepseek-v4.1-flash-free`. An unavailable model or effort variant fails the job; csa never lets OpenCode fall back to another model. See [OpenCode](opencode.md#choosing-a-model-and-starting-a-job).

This first version uses one primary OpenCode profile and your existing XDG directories. It does not accept extra OpenCode account tables. Free models are for personal projects only. Their per-IP daily allowance resets at UTC midnight, and a free-limit error stops without account rotation. Clear capacity errors use the retry settings above.

On supported Windows, OpenCode `edit` workers' shell commands run in csa's [MXC sandbox](#sandbox). The review gate applies fixed rules, then the [reviewer chain](#review-gate) for what they can't settle. Ordinary builds and tests inside the sandbox can pass without a reviewer; installs and commands that send data out need review. Without the sandbox, builds and tests need review too. Web access goes to the reviewer, and other MCP servers are denied. See [OpenCode](opencode.md#reviewer) for what the reviewer sees, access levels, generated MCP and instruction config, data terms and the Fence recommendation for macOS/Linux.

## Review gate

Antigravity and OpenCode `read` and `edit` jobs run behind csa's review gate. Fixed rules settle the clear cases. A chain of reviewers judges the rest: tool-less model calls that each answer with one JSON verdict (see [Safety](gemini.md#safety)).

The reviewers are tried in order. csa asks the next one only when the previous one gave no verdict: a usage limit, a missing login, binary or account, an error, a timeout, an answer that isn't the expected JSON, or two answers in a row that contradict themselves. A verdict ends the chain. A denial is final, and so is an approval rated high or critical risk, which counts as a denial. When no reviewer gives a verdict, the action is denied. Each reviewer gets an even share of the time left for that check: 80 seconds per check for Antigravity (agy gives its hook 90) and 240 seconds per tool call for OpenCode (its plugin waits 300). Each reviewer is also capped at its own `timeout`, 75 seconds by default. The job's `review.jsonl` records which reviewer decided and why the ones before it didn't. The per-job decision cache remembers which reviewer gave each answer.

The default chain is Claude Haiku at medium effort, then GPT-6 Luna at medium effort on the primary Codex account. If a default reviewer's CLI isn't installed or set up, csa leaves it out without a warning. To add a second Codex account (here one called `spare`) between them, write the chain out: `csa doctor --runtime antigravity` and `--runtime opencode` list each reviewer as ready or skipped, with the reason.

```toml
[[review.reviewers]]          # shared by the Antigravity and OpenCode gates
provider = "claude"           # "claude", "antigravity" or "codex"
model = "haiku"               # optional; non-Claude providers use their CLI model when omitted
# account = "max-2"           # optional: an account of that provider (default: the primary)
# timeout = 40                # optional: seconds for this reviewer (default 75, cut to its share of the time left)
effort = "medium"             # optional, claude and codex only: reasoning level (default: claude's CLI default, codex low).
#                             # Antigravity reviewers take the effort from the model ID

[[review.reviewers]]
provider = "codex"
model = "gpt-6-luna"
account = "spare"
effort = "medium"

[[review.reviewers]]
provider = "codex"
model = "gpt-6-luna"
account = "primary"
effort = "medium"
```

To give one gate its own chain, put the tables under that runtime instead, for example `[[opencode.reviewers]]`. Per-runtime tables replace the shared list for that gate. `reviewers = []` under `[review]` or a runtime turns the reviewers off. Only the fixed rules decide then, and everything they would hand to a reviewer is denied.

The older one-reviewer keys still work and mean a chain with one entry: `reviewer` (`"claude"`, `"agy"`, `"codex"` or `"off"`), `reviewer_model` and `reviewer_account` under `[antigravity]` or `[opencode]`. A section can't have both forms.

What each provider runs:

- `claude`: `claude -p` with no tools (`--tools ""`), no MCP servers (`--strict-mcp-config`), no slash commands and hooks off, on the named Claude account.
- `antigravity`: `agy --mode plan` from a bare reviewer folder whose gate hook denies the reviewer every tool. Without `account`, it runs on the Antigravity job's own account, or on your primary Antigravity account for OpenCode jobs. An account whose login is a token file in your home folder can't run from such a folder and is skipped.
- `codex`: `codex exec --json --ephemeral --ignore-user-config --ignore-rules -s read-only -c approval_policy="never"` with web search, MCP servers, the shell tool (`features.shell_tool` and `features.unified_exec`), subagents, apps, plugins, browser and computer use, image tools and hooks turned off. It runs in the job's empty reviewer folder. An entry without an explicit effort uses low. These flags were checked with `codex exec --help` and `codex features list` on codex-cli 0.162.1. Codex has no switch that removes every tool, so csa also discards any answer that comes with a tool event (command, file change, MCP or web search) and moves to the next reviewer. The read-only sandbox with approvals off is the backstop if a later Codex version renames a feature. Set `model`; otherwise Codex uses its own default model.

OpenCode can't be a reviewer: its free models' data terms allow use of the content, and an OpenCode worker would be judged by its own provider.

## config.toml

Folder settings expand `~` and environment variables. Write a literal `$` as `$$`, and on Windows a literal `%` as `%%`; `csa` does this itself when it saves the file.

```toml
job_retention_days = 7       # finished job records older than this are deleted
max_depth = 1                # 1 = workers can't start their own subagents; 2 = workers started from a session may, their helpers can't
# max_jobs = 8               # most subagents running at once on this machine, all runtimes (default: no cap)

[claude]
primary = "~/.claude"        # the shared setup (default: CLAUDE_CONFIG_DIR or ~/.claude)
include_primary = false      # also run workers on the primary account
# primary_name = "main-seat" # what the primary account is called (see "Renaming an account")
failover = "on-limit"        # continue on the next account at a usage limit; "off" to stop
max_jobs_per_account = 1     # parallel workers per account folder
connectors = "account"       # "account" keeps each account's claude.ai connectors; "off" hides them
edit_permission_mode = "auto"  # permission mode for access="edit"
cooldown_minutes = 60        # cooldown when the limit error has no Retry-After, "try again at" time or reset time (any cooldown
                             # is capped at 7 days); a longer cooldown lets a start try again after this many minutes,
                             # in case the vendor resets usage early
# queue_minutes = 15        # how long a new job waits for a free job slot before it ends as no_account
                             # (continuations wait at least 45 minutes)
# binary = "C:/path/to/claude.exe"   # only if auto-detection fails
# default_model = "sonnet"
# auto_continue_with_helpers = true  # resume the same job in place when its turn ends but helpers it started still run (default: true)
# auto_continue_max_turns = 20       # most automatic continues for one job; 0 turns the loop off (default: 20)

[[claude.accounts]]
name = "max-2"
home = "~/.cli-subagents/homes/claude/max-2"
enabled = true

[codex]
primary = "~/.codex"        # default: CODEX_HOME or ~/.codex
failover = "on-limit"
# windows_sandbox = "unelevated"   # on Windows: "unelevated", "elevated" or "off" (see docs/codex.md)
# network_access = true            # edit jobs get network inside the sandbox; false keeps Codex's default (off)
# reasoning_summary = "detailed"   # "concise", "auto", "none" or "off"; your Codex setting takes precedence

[[codex.accounts]]
name = "plus-2"
home = "~/.cli-subagents/homes/codex/plus-2"
```

The `[codex]` section takes the same keys as `[claude]`, but ignores `connectors` and `edit_permission_mode`. `connectors` only applies to Claude. Codex uses its own approval and sandbox flags for each `access` level; see [Codex](codex.md#using-it). `share_parent_mcp` (default `true`) shares the parent's MCP servers with [Codex](codex.md#what-a-worker-gets-from-a-claude-code-session), Antigravity and [OpenCode](opencode.md) workers. OpenCode only inherits them for `full` jobs. Antigravity prefers your Gemini server when names collide. `web_search` only applies to Codex: `"disabled"`, `"cached"`, `"indexed"` or `"live"`, passed as `-c web_search="<value>"` on new and resumed runs. Leaving it unset preserves Codex's own default (`"cached"`). `windows_sandbox` only applies to Codex: on Windows, read and edit jobs get `-c windows.sandbox="<value>"` unless your Codex `config.toml` already sets `[windows] sandbox`; `"off"` adds nothing. `network_access` only applies to Codex and defaults to `true`: `edit` jobs get `-c sandbox_workspace_write.network_access=true`, so commands in the sandbox can reach the network and open local sockets (test runners such as VSTest need them). Set it to `false` to keep Codex's own default, which blocks both; see [codex.md](codex.md#using-it). `[antigravity]` takes `binary`, `default_model`, `edit_permission_mode` (`accept-edits` by default, or `auto` where the account supports it) and `share_parent_mcp`, `sandbox` and the reviewer chain below, and the account keys further down.

```toml
[antigravity]
sandbox = true              # run edit jobs with agy --sandbox

[[antigravity.reviewers]]   # optional: this gate's own reviewer chain (see Review gate above)
provider = "claude"
model = "haiku"
```

See [Review gate](#review-gate) for the reviewer keys and [Safety](gemini.md#safety) for what the gate does. `sandbox` is Antigravity only.

Extra Antigravity accounts are at your own risk (Google's FAQ says consumer plans don't support automated account switching; see [Gemini](gemini.md#more-than-one-google-account)). As for the other runtimes, `failover` is `"on-limit"` by default: jobs rotate through the primary and the enabled extra accounts (`include_primary` is `true` by default here). Set `failover = "off"` under `[antigravity]` to keep jobs without `account` on the primary account; an extra account is then used only when a job pins it. An Antigravity account folder stands in for a home folder: it gets its own `.gemini`.

```toml
[antigravity]
failover = "off"            # "on-limit" rotates between the accounts (use at your own risk)

[[antigravity.accounts]]
name = "google-2"
home = "~/.cli-subagents/homes/antigravity/google-2"
```

When every extra account is disabled or explicit-only, workers without an `account` run on the primary account. That is still useful from another host (for example Codex delegating to Claude Code), and with `include_primary = true` the primary account joins the pool.

`max_jobs_per_account` defaults to 1 (see Limits for per-account caps) because several Claude Code processes writing the same state file at once have corrupted it in the past. Raise it if you know your version handles it.

`auto_continue_with_helpers` (default `true`, every runtime) and `auto_continue_max_turns` (default 20) control what happens when a worker ends a turn successfully while helper jobs it started are still running (queued, starting or running in their stored state). Instead of ending the job, the runner resumes the same job and conversation in place with a fixed message naming the still-running helpers and telling the worker to wait for them with `subagent_wait` and carry on until its task is done. It repeats while any helper is active, at most `auto_continue_max_turns` times for one job (the counter is kept in the job's status, so a runner restart keeps counting); each continue is recorded as a `csa.auto_continue` event and shown by `csa peek`. Automatic continues are separate from follow-up turns: the follow-up cap does not block them, and a worker with an open question to its parent is never auto-continued (the turn ends, and the answer continues it as usual). With no helper active the job ends exactly as before. A job that times out is never auto-continued past its timeout: its result instead carries a note naming the helpers still running, which keep running after the job ends. Set `auto_continue_with_helpers = false` (or `auto_continue_max_turns = 0`) to turn this off.

## Strict pins

These pins fix one job. To keep all new workers of a session on one account, use an [account pin](account-pins.md).

For a fixed choice, use `--strict-pins` on `csa run` or `csa start`, or `strict_pins: true` on `subagent_start`. Supply each choice that must stay fixed.

| Choice | On retry or continuation |
| --- | --- |
| Account | A named account stays fixed, even with on-limit failover. A model pin alone leaves the account pool available. |
| Model and effort | A conflicting continuation or a required effort downgrade is refused. A confirmed mismatch stops the worker and withholds its answer. |
| Access | An omitted resume access inherits the old setting. A requested permission change still goes through the usual checks. |
| Required documents | The job keeps its [read-first files](hosts.md#what-reaches-a-worker). Relative names resolve in the new working folder. |

Check `model_check` and `effort_check` separately. A request or a missing provider report cannot confirm what ran. Nested jobs inherit strict handling of their own choices. See [pin tests](../tests/test_strict_pins.py) and [continuation tests](../tests/test_worker_context.py).

## Claude weekly resets

By default, csa favors accounts with more quota left (`account_order = "usage"`). To use the quota that expires soonest, set this in `config.toml`.

```toml
[claude]
account_order = "first_reset"
```

For a new worker without an account pin, csa first looks for Claude subscriptions that can run the requested effort. It favors those with more than 10% left in both the five-hour and weekly windows. It uses weekly resets from readings at most 30 minutes old. Among those accounts, it saves the active Claude Desktop seat for last and picks the earliest reset on the others. If csa can't identify the Desktop seat, the reset alone decides. A missing, expired or stale week gets no reset preference. A known full window still blocks starts until it resets.

Team and Pro accounts can share this order. Include the primary with `include_primary = true` if needed. Fallback accounts still come after regular accounts. Pins, limits, continuations and interactive `csa launch` keep their usual rules.

[Picking a pool](pick.md) uses the same policy when csa chooses the account. For a pool with named accounts, put them in the same `accounts` list in `pick.toml` and set `account_order = "first_reset"` on that pool too. Otherwise the list keeps its written order. Advice uses cached readings. A start checks usage and slots again.

## Explicit-only accounts

Set `explicit_only = true` in an account entry to keep it out of automatic selection and failover. This applies to every runtime. The account runs only when a start or a continuation names it: `--account NAME` on `csa run`, `csa start`, `csa message` or `csa resume`, or the MCP `account` field on `subagent_start`, `subagent_message` or `subagent_resume`. It must also be enabled and pass the other limits. With only explicit-only extra accounts and `include_primary = false`, unpinned jobs still fall back to the primary account.

Without a conflicting [strict pin](#strict-pins), name the destination account on the continuation (`csa message <job> --account NAME "<text>"`, `csa resume <job> --account NAME`, or `account` on `subagent_message` / `subagent_resume`) and the conversation carries over. Claude Code and Antigravity try to copy the session to the named account. If the transfer fails, check the job warnings. The runner can start a new session with the original task and available output. A failed transfer during a model switch stops the attempt. The other runtimes cannot move a session between account folders, so the continuation stays on the job's own account and says so. Onto an explicit-only account requires naming it. A job that started on an explicit-only account moves to a named other account the same way; unnamed, it stays only if it started there, otherwise the continuation is refused with the account it requires named. Naming the caller's own account is allowed for a continuation; fresh starts there are still refused (see the same-account rule in [Claude Code](claude-code.md#choosing-accounts-and-failover)).

`csa accounts list`, `subagent_accounts` and the `Room:` line show the flag. It defaults to `false`. `override` does not make an explicit-only account eligible for an unpinned job.

On a usage limit with `failover = "on-limit"`, the next attempt goes to another enabled worker account: never an explicit-only one and never the caller's own account. A fresh job pinned to a regular account does not fail over; a continuation that named its account without strict pins leases that account first (explicit-only and the caller's own included) and may then fail over the same way. With `failover = "off"` the limited job stops where it is, and its final message names the way on: `csa message <job> --account <name>`.

## Account kind, label and pane section

Each account entry can describe itself; csa never treats an account differently because of its name.

```toml
[[claude.accounts]]
name = "deepseek"
kind = "openrouter"                 # "subscription", "api" or "openrouter"
label = "DeepSeek"                  # shown in `csa usage` and the status pane instead of the name
section = "DeepSeek (OpenRouter)"   # the pane shows this key's OpenRouter spend under its own heading
```

| Key | Meaning |
|---|---|
| `kind` | How the account is paid for. `subscription` is a plan login whose limits `/usage` reads. `api` is a pay-per-token key: no plan reading, and job costs count as billed. `openrouter` is a key used through OpenRouter: job costs use OpenRouter prices. Unset: csa reads the account folder's `settings.json`; an OpenRouter `ANTHROPIC_BASE_URL` means `openrouter`, any other base URL, API key, auth token or `apiKeyHelper` means `api`, and anything else `subscription`. |
| `label` | Display name for the account's row. Unset: the account name. |
| `section` | Heading for the account's OpenRouter key spend (this month, and this week against `openrouter_weekly_cap_usd`) in the pane, shown after the Antigravity rows. Unset: the spend goes under Other accounts. |

## Renaming an account

An account can answer to more than one name. To rename one, give it the new `name` and list the old one in `aliases`:

```toml
[claude]
primary_name = "main-seat"         # the primary account; it still answers to "primary"
# primary_aliases = ["older-name"] # its other earlier names

[[claude.accounts]]
name = "office"
aliases = ["work"]
```

Every place that takes an account name takes an alias too: `--account`, `csa accounts`, `csa message`, the tools, `pick.toml` and `[review]`. csa stores and shows the account's own name. `csa accounts list` shows the aliases.

- Nothing is rewritten and no folder moves. Job folders, usage, cooldowns, weekly starts and spend stored under an old name count for the account that has it as an alias, also when a job that was already running at the rename goes on writing the old one. If both names have a cooldown, the later end holds.
- An account without a `home` line stays in the folder of its old name, unless a folder with the new name exists. Log in again only if you move the folder yourself.
- Keep the old name as an alias for as long as you keep its jobs. Without it, csa no longer knows whose cooldowns and jobs those are. Spend is stored by folder and still counts.
- To undo a rename, swap the two: the old name becomes `name` again and the new one goes into `aliases`, so what was stored in between still counts. For the primary account, remove `primary_name` and put its name into `primary_aliases`.
- A name or alias used twice within a runtime is a config error. `primary` always means the primary account.
- An older csa ignores these settings and shows the new name as a new account, so update csa first.
- `CSA_LIMIT_ACCOUNT` in an `on_limit` command carries the new name.

## Account spend caps

Spend caps currently enforce budgets for Claude workers; other runtimes reject these spend settings. Add these lines to an existing `[[claude.accounts]]` entry, keeping its `name`, `home` and `enabled` settings:

```toml
explicit_only = true
spend_caps = [
  { amount_usd = 300, window = "24h" },
  { amount_usd = 500, window = "7d" },
]
# spend_since = "2026-10-23"  # optional: exclude costs settled before this UTC date
```

Both caps apply: a $300 allowance over the previous 24 hours and $500 over the previous 7 days. Rolling windows move continuously with the current time. An attempt settled exactly 24 hours or 7 days ago has left that window; an attempt settling now counts.

| Key | Meaning |
|---|---|
| `spend_caps` | List of simultaneous caps, each with a positive, finite `amount_usd` and a `window`, such as `"24h"` or `"7d"`. Every cap must have room for the next attempt. Unset means no list of caps. |
| `spend_since` | Optional ISO UTC date or datetime that excludes costs settled earlier, for example `"2026-10-23"` or `"2026-10-23T14:30:00Z"`. A date starts at midnight UTC; a datetime without an offset is UTC. Other timezone offsets are rejected. Each window also respects this accounting start. Move it forward to start counting anew. |
| `spend_cap_usd` | Older single-cap form: positive, finite USD cap for accounted spend. Use this with `spend_period` instead of `spend_caps`; combining the two forms is rejected. |
| `spend_period` | Period for `spend_cap_usd`: `"month"` by default, or `"day"`, `"week"`, `"total"`. Calendar periods use UTC: days start at midnight, weeks on Monday, and months on the first. `"total"` never rolls over. |
| `soft_spend_caps` | `true` makes this account's caps refuse new starts only: a running job is never stopped, and `override_spend` lets a start through. `false` by default; no effect without caps. See [Soft spend caps](#soft-spend-caps). |
| `job_budget_usd` | Most one attempt may spend, passed as its `--max-budget-usd`. Without it an attempt reserves the whole remainder, so a second job on the account finds no room until the first settles. With it, several jobs fit under the caps at once, and a job that hits it stops; a follow-up continues the same session with a new reservation. |

csa sums each account's attempt `cost_usd`, including failed attempts, using the time each attempt ends. Costs come from Claude Code's `total_cost_usd`, normally a list-price estimate; managed pricing can change that estimate. A capped attempt that ends without a usable cost consumes its full granted budget, including cancellation, timeout or crash. csa does not guess prices from incomplete token events. Existing job history is imported; records with neither cost nor saved budget also consume allowance conservatively. Set `spend_since` to exclude history you intend to leave outside the allowance. Spend history survives normal job-record cleanup in a separate ledger.

Before starting an attempt, csa subtracts settled spend and running reservations from each cap. It uses the smallest available remainder as the attempt's budget, or `job_budget_usd` when that is smaller. If any window has less than $1 available, the start is refused with the spend, cap and blocking window. For example, $240 spent in 24 hours and $430 in 7 days leaves $60 and $70 respectively, so the next attempt receives $60.

csa reserves that budget under a lock and passes it to Claude as `--max-budget-usd`. The reservation counts against every cap until settlement. Concurrent starts see that reservation and can use only room left under every cap; increasing `max_jobs` or using an override cannot allocate the same money twice. All running reservations count even as windows advance or `spend_since` changes. A budget stop has outcome `budget` and ends without retry or failover. `when_full = "queue"` and the override options cannot bypass these spend checks; only [soft caps](#soft-spend-caps) let an `override_spend` through.

`csa accounts list`, `subagent_accounts`, `csa doctor` and the `Room:` line show every cap with its spent, reserved and remaining USD. Remaining is the amount available after reservations. `csa accounts reset NAME` clears cooldowns; use `spend_since` to reset spend accounting. A future `spend_since` refuses jobs until that time. Continuing a job that was started by naming an explicit-only account counts as naming it again: a follow-up message to the finished job (`subagent_message`) and a start with `resume_job` but no `account` both run on that account, under its spend caps, cooldowns and other limits. A continuation that names a different account moves the job there where the runtime transfers the session (Claude Code, Antigravity); on the other runtimes it stays on the explicit-only account and the continuation says so. The named account's own limits apply either way.

### Soft spend caps

By default a cap is hard: a job gets the remainder as its budget and stops when it is spent. If your caps are a precaution, for example so an unattended night doesn't cost too much, make them soft:

```toml
[[claude.accounts]]
name = "api-key"
home = "C:/Users/me/.claude-api"
explicit_only = true
spend_caps = [{ amount_usd = 50, window = "7d" }]
soft_spend_caps = true
```

At or over any of its caps, the account takes no new job, and the refusal says so. Below them a job starts even with a few cents left, and csa passes it no `--max-budget-usd`. It finishes whatever it costs, including its retries, follow-up messages and auto-continue turns on that account. `override_spend=<the user's words>` (`--override-spend`) lets a job start past the cap; the words are recorded as [for any override](#user-authorized-overrides). An `override` given for more parallel jobs doesn't pass a soft cap, whatever it says.

**How far over it can go.** csa learns a job's cost when an attempt ends, so running jobs don't count until then. Every job started below the cap runs to its end, and the account can go over by the full cost of all jobs running at that moment. `max_jobs` limits how many that is. For a tighter bound, also set `job_budget_usd`: running jobs then count with that budget, so jobs started together go over by less than one budget. Overrides, further turns of a running job and Claude's own overshoot come on top. `job_budget_usd` still stops a job that reaches it. It is never set for you.

**What counts as a new start:**

- Continuing a stopped or paused job. It keeps the original job's `override_spend`; without one it is refused at the cap and can continue later. Changing a running job's access, folder or account pauses it first, so at the cap it stays paused.
- A helper started by a job. The job's own `override_spend` doesn't cover it.
- Failover. An account at its soft cap is skipped unless the job has an `override_spend`. If no other account is left, the job ends and can be continued.
- `when_full = "queue"`. A start at the cap is refused at once. If the cap is reached while a job waits for a slot, the job ends with outcome `budget` before its worker starts.

**Attempts without a cost** (cancelled, timed out, crashed) count as the average of the account's attempts with a known cost, at least $1, and never more than the attempt's own budget. Under hard caps they use up their whole budget. The figure can be too low for a long job you cancelled.

Listings and the `Room:` line add `soft cap`, for example `api-key explicit-only [$52.10 / $50.00 7d, $0.00 remaining, soft cap]`, and `csa usage` shows `/ $50.00 soft cap`. If you switch the setting on while jobs run, those jobs keep the budget they started with. A limit set at the provider applies as before.

### OpenRouter weekly soft cap

A Claude account can run Claude Code against OpenRouter through the account folder's own `settings.json` (`ANTHROPIC_BASE_URL` set to `https://openrouter.ai/api` and the key in `ANTHROPIC_AUTH_TOKEN`). Claude Code's cost estimate is far too high for non-Anthropic models, so don't use `spend_caps` there. Use a soft cap on the key instead:

```toml
[[claude.accounts]]
name = "deepseek"
home = "C:/Users/me/.claude-deepseek"
explicit_only = true
openrouter_weekly_cap_usd = 20
section = "DeepSeek (OpenRouter)"   # optional: its own heading in the status pane
```

Before a start on that account, csa asks OpenRouter (`GET /api/v1/key`) how much the key has spent in the current UTC week, Monday to Sunday, and caches the answer for a minute. The figure is the key's total, so use outside csa counts too. At or above the cap, csa refuses the start; `override_spend=<the user's words>` lets one through, as for [soft spend caps](#soft-spend-caps). Running jobs are never stopped, and their follow-up turns go on at the cap. If OpenRouter can't be reached, the job starts with a warning. The `Room:` line shows the spend, for example `deepseek explicit-only [OpenRouter key $7.25 / $20.00 this week, soft cap]`. This setting is for Claude accounts only and never changes the key's own limit on OpenRouter.

Jobs on an account whose settings point at OpenRouter record no `cost_usd`. Claude Code's estimate is kept as `claude_code_estimate_usd` on each attempt, and the job summary's `cost_note` gives the key's spend this week from OpenRouter instead. `subagent_accounts` shows that weekly figure as `openrouter_key_week_usd` in place of the estimate-based `spent_usd`.

The estimate can be higher than the invoice, so this accounting errs on the safe side. Resumed Claude sessions can report earlier spend again, and summing attempt costs can count it again. Claude checks its native budget after a response completes, so the last response and native subagents stopping can exceed it. Set an organization or workspace spend limit in the Anthropic Console as the authoritative billing-side control, and leave headroom. The local cap covers csa workers using this state folder; interactive sessions and other machines need their own controls. See [spend-cap research](research/spend-caps.md) for sources and caveats.

## Reasoning summaries

`[codex] reasoning_summary` defaults to `"detailed"`. Allowed values are `"detailed"`, `"concise"`, `"auto"`, `"none"` and `"off"`. New runs and resumes get `-c model_reasoning_summary="<value>"` unless your Codex config already sets it (including project config and the active profile). `"none"` requests no summaries; `"off"` adds nothing. Other runtimes do not accept this key. See [Codex reasoning summaries](codex.md#reasoning-summaries) for model support and display details.

## Limits

CLI Subagents counts active jobs in `~/.cli-subagents/jobs` before it starts one. That covers nested subagents and other chat sessions on the same machine. With the default `when_full = "refuse"`, a full explicit account, plan, runtime or global cap refuses the start at once. The message names the cap and what to do instead. Accounts using only `max_jobs_per_account` queue extra jobs in the runner instead.

Plan presets and extra caps are opt-in. By default, each account runs one worker (`max_jobs_per_account = 1`). The usage ceiling also applies by default: accounts at or above 95% of a known usage window get no new starts. Presets apply only when you set `plan`.

| Key | Where | Meaning |
|---|---|---|
| `plan` | `[codex]`, `[claude]`, `[antigravity]` (the primary account) and each `[[<runtime>.accounts]]` | A preset: `free`, `plus`, `pro`, `max-5x`, `max-20x`, `team`, `ultra` and so on, per runtime (table in [research/limits.md](research/limits.md)). `"auto"` reads a Claude account's plan from its login info. No `plan` means no preset. |
| `max_jobs` | an account entry | Most jobs running on that account. Beats the preset. |
| `max_effort` | an account entry | Highest effort. A higher request is lowered to it and the job gets a warning. |
| `models` | an account entry | Models this account may run. A job asking for another model skips the account. |
| `soft_model_limits` | an account entry | `true`: `models` and `max_effort` on this account are your own rules, so `override_model` passes them. `false` by default: they say what the account offers, and nothing passes them. A plan preset is never passed. |
| `primary_max_jobs`, `primary_max_effort`, `primary_models`, `primary_soft_model_limits` | `[<runtime>]` | The same four for the primary account. |
| `model_rules` | `[[model_rules]]`, top level | Which model runs at which effort, on every runtime and account ([below](#model-rules)). |
| `max_jobs` | `[<runtime>]` | Most jobs running on that runtime, over all accounts. |
| `max_jobs_by_room` | `[<runtime>]` | Optional quota-scaled runtime cap; descending `[percent_left, jobs]` steps (below). |
| `pools` | `[[<runtime>.pools]]` | Optional model globs, caps, rolling weekly budgets and separate cooldowns (below). |
| `max_jobs` | top level | Most jobs running over all runtimes. |
| `usage_ceiling` | `[<runtime>]` | Default `0.95`. With `when_full = "refuse"`, an account at or above this share of its 5-hour or weekly window gets no new jobs. It applies only when usage is known; csa never guesses. |
| `usage_ceiling_windows` | `[<runtime>]` | Optional list of window names that `usage_ceiling` counts. For example `usage_ceiling_windows = ["five_hour"]` makes only the 5-hour window block new jobs, so a nearly full weekly window no longer refuses starts. Unset counts every window. |
| `when_full` | `[<runtime>]` | `"refuse"` (default): full explicit caps refuse the start. `"queue"`: admit jobs despite full slots, cooldowns or the usage ceiling, with the exceptions below. |
| `max_jobs_per_account` | `[<runtime>]` | Default `1` for accounts without an explicit cap or plan preset. Extra jobs wait for a slot in the runner; this setting alone never refuses a start. |

Order for one account: its own `max_jobs`, then its plan preset, then `max_jobs_per_account`. A `fallback = true` account still comes after every other account.

`when_full = "queue"` skips admission checks for global and fixed runtime `max_jobs`. It still checks model allowlists, `max_jobs_by_room` and pool weekly budgets. The runner waits up to 15 minutes for busy account, pool, global or runtime slots (including `max_jobs_by_room`). It re-checks account eligibility, model allowlists, cooldowns, account caps and pool limits. It does not enforce `usage_ceiling` again. If no eligible account remains, such as when all accounts are cooling down, the job can end with `no_account` at once.

```toml
[codex]
plan = "plus"                       # the primary account: 4 jobs at once
usage_ceiling = 0.95

[[codex.accounts]]
name = "free-2"
home = "~/.cli-subagents/homes/codex/free-2"
plan = "free"                       # 1 job, effort up to high
fallback = true                     # only after the other accounts
models = ["gpt-6-luna"]             # the free plan's model
```

A refusal looks like this:

```
Codex is at its limit: 4 of 4 subagents running (plan preset plus: 4 per account; change with max_jobs). Start this with runtime claude, or wait for one to finish.
Only if the user explicitly asked for more parallel jobs, start again with override=<their words>; otherwise ask the user (say how much of the 5-hour window is left) or use the home model.
Room: Claude 2 accounts (no usage data) · Codex primary 8% left (5h, resets 03:12)
```

The `Room:` line is also in the `subagent_start` and `subagent_accounts` results. With quota steps or pools configured, it appears in the `csa run --follow` header too. It shows what is already known, marks old data with its age (`as of 2 h ago`) and leaves out accounts with no data. Codex usage is read from the newest rollout file in each Codex account folder (the `rate_limits` field only). Claude usage comes from the events of jobs that already ran. Antigravity shows job counts and cooldowns, with no remaining-quota estimate. Nothing starts a job to measure usage.

`csa accounts`, `subagent_accounts` and `csa doctor` list each account's cap, effort cap and model list, and where each one comes from. Where usage is known, they show each window's percentage used (`usage`) and when it resets (`usage_resets`), in local time with a countdown, for example `"five_hour": "2026-10-18 01:26 (in 4 h 15 min)"`. For Claude accounts they also suggest a plan (read from the account's non-secret `.claude.json` metadata, in this priority: team/enterprise organization markers (`organizationType`/`seatTier`), then a known `subscriptionType`, then `organizationRateLimitTier`, then `userRateLimitTier`). A suggestion is not applied until you set `plan`.

### Model rules

Agents sometimes start a model at an effort you wouldn't pick. `[[model_rules]]` says which pairs you want; csa refuses the others before the start and names the right one. The check is the same from every app, and helpers can get a stricter one. Without rules nothing is checked.

```toml
[[model_rules]]
models = ["sonnet"]
efforts = ["medium"]            # one effort: also filled in when a start names none
instead = "opus at high"        # what a refusal suggests besides the allowed efforts

[[model_rules]]
models = ["opus"]
efforts = ["medium", "high"]    # several: a start must name one, or set default = "high"

[[model_rules]]
models = ["fable"]
efforts = []                    # never, unless the user asks for it

[[model_rules]]
models = ["*"]                  # every model no other rule names
efforts = ["low", "medium", "high"]
```

| Key | Meaning |
|---|---|
| `models` | Globs for model IDs, in any case. A plain word such as `"opus"` stands for the family: the alias and every ID with that word. `"*"` covers the models no other rule names, wherever it stands. Otherwise the first rule that names the model applies. |
| `efforts` | The efforts it may run at. An empty list: only with the user's words. Left out: any. |
| `default` | The effort of a start that names none. |
| `instead` | Text for the refusal: what to use for work this model shouldn't do. |
| `helpers` | `false`: a job csa started may not start these models itself; the main session and its native subagents may. `true` by default. |

```text
Your user's model rules don't run sonnet at high. Use effort medium. Or use opus at high. Only if the user asked for exactly this model and effort, start again with override_model=<their words> (flag --override-model).
```

- With rules, a start must say its model, because csa can't see which one the CLI would choose. An account whose `models` holds one entry, or `default_model`, fills it in.
- An alias such as `opus` also falls under a rule written for one ID (`claude-opus-5-6`), when no rule names the alias or the family.
- Antigravity IDs carry their effort: `gemini-4-neon-high` runs at high, and the refusal names the ID to use. For an ID with no effort that `agy` takes none for (`claude-sonnet-4-6`), only a rule without `efforts` lets it start.
- An account whose effort cap would turn an allowed pair into a refused one is passed over, at the start and on failover.
- A continued job keeps its model and effort, also when a rule came later. A continuation that changes them is checked, and needs its own `override_model`: the one of the original job covers only the original pair.
- A job that asks for a model kept from helpers is told to take another one, do the work itself or report that it needs that model. With `models = ["*"]` and `helpers = false`, jobs may start only the models that other rules name.
- `override_model=<the user's words>` lets the pair of that start through, for example `"user said: opus at max for this"`. `override` and `override_spend` never do. The job's warnings say what was let through. When no account offers the pair, the refusal says that no override lifts it.
- `models` and `max_effort` on an account are something else: what that account offers. If yours are a preference, for example on a pay-per-token key that could run any model, set `soft_model_limits = true` there. With one entry in `models` and one effort in its rule, a start on that account needs neither `model` nor `effort`.

[`csa pick`](pick.md) adds the same text to a pool whose pair a rule refuses. `pick.toml` says which model to prefer for a tier; the rules say what may start at all, also without `pick.toml`.

### User-authorized overrides

Three options hold the user's own words for one start, one per kind of limit. None lifts another's limit, and csa never searches the words for a meaning: the option decides.

| Option | Flag | Lifts |
|---|---|---|
| `override` | `--override` | The number of jobs and the usage ceiling: global, runtime and per-account job caps (including plan presets and `max_jobs_per_account`), `max_jobs_by_room`, `usage_ceiling`, pool `per_account`, `total` and `weekly_jobs`, and `when_full` queueing |
| `override_spend` | `--override-spend` | Spend caps with [`soft_spend_caps = true`](#soft-spend-caps) and `openrouter_weekly_cap_usd` |
| `override_model` | `--override-model` | [`[[model_rules]]`](#model-rules), and `models` and `max_effort` of an account with `soft_model_limits = true` |

Nothing lifts the rest: other spend caps, real quota or usage-limit cooldowns (pool cooldowns too), `models` and `max_effort` of other accounts, plan presets, explicit-only selection, the session's own account, login, depth and access. Each refusal names the option that lifts it, or says that none does. A start that meets two limits needs both options.

`subagent_start`, `subagent_message` and `subagent_resume` take them as fields; `csa run`, `csa start`, `csa message` and `csa resume` as flags. Empty or whitespace-only values are rejected.

```bash
csa run --runtime codex --override "user asked for 6 Codex agents" "Review the parser"
```

Never set one on your own judgment; use it only when the user asked in this conversation for more jobs, for that spending or for exactly that model and effort, or confirmed after you warned them and told them how much of the 5-hour window is left. Otherwise follow the refusal's suggestion or use the home model. Use the reported usage and reset time; if the 5-hour window is unknown, say so.

Override jobs count toward later starts and keep their normal quota records. The words are stored in the job's spec and status, and shown by `csa jobs`, the `csa run --follow` header, `subagent_status` and `subagent_result`. A continuation of a stopped job (a follow-up to a finished job or `resume_job`) keeps the original job's words, since the user authorized that work; its `override_model` only while the model and effort stay the same. A follow-up can give new ones. Jobs stored by an older csa have only `override`, which lifts job caps and the usage ceiling. Without an `override`, a continuation is never refused by a job cap (global, runtime, account, pool or `max_jobs_by_room`): it waits in the runner for a free slot, for up to 45 minutes instead of 15. Cooldowns, the usage ceiling, budgets, spend caps and an account's `models` still refuse it, and the refusal says to continue the job later rather than start a new one.

### Quota-scaled caps

`max_jobs_by_room` is optional under any runtime. Each step is `[percent_left, jobs]`, in descending order, ending at 0 percent. The first step with **more than** that percentage left sets the runtime cap. The job caps must be nonnegative integers and cannot increase as quota falls.

```toml
[codex]
max_jobs_by_room = [[75, 4], [50, 3], [25, 2], [5, 1], [0, 0]]
web_search = "live"
```

This example allows 4 jobs above 75 percent, 3 above 50, 2 above 25, 1 above 5, and none at 5 percent or less. An exact threshold uses the next step: 75 percent allows 3 jobs. csa uses each account's smaller remaining share across its open 5-hour and weekly windows, then takes the highest share among eligible regular accounts. Fallback accounts do not raise the cap. A job pinned to one account with `account` is judged by that account's share alone, fallback accounts included, so a free fallback account with room still takes pinned jobs when the main account's week is spent. Windows that already reset are ignored. With no known usage it uses the top step. Antigravity reports no remaining quota, so it always uses the top step.

The lowest applicable cap wins. A lower cap refuses new starts, including with `when_full = "queue"`; jobs already running keep going. A refusal names the current percentage and cap:

```text
Codex has 28% of its quota left, so 2 jobs at a time (max_jobs_by_room); 2 are running. Run this on Claude, or wait for one to finish.
```

### Model pools

Optional `[[<runtime>.pools]]` tables split model limits and cooldowns within an account. The first pool whose `models` globs match the requested model wins. A job without a model uses `default_model`. A job matching no pool keeps the account-wide rules.

| Pool key | Meaning |
|---|---|
| `name` | Unique simple name within this runtime. |
| `models` | Nonempty list of model globs. Matching is case-sensitive. |
| `per_account` | Most running jobs from this pool on one account. |
| `total` | Most running jobs from this pool across all accounts. |
| `weekly_jobs` | Most jobs started from this pool per account in a rolling 7 days. |
| `cooldown_minutes` | Pool cooldown when an error gives no reset time or Retry-After. Falls back to the runtime's value. |

The four numeric pool keys are optional positive integers. Account, runtime and global caps still apply. For example:

```toml
[antigravity]
max_jobs = 6
max_jobs_per_account = 3

[[antigravity.pools]]
name = "argon"
models = ["gemini-4-argon-*"]
per_account = 1
total = 2
weekly_jobs = 3
cooldown_minutes = 10080

[[antigravity.pools]]
name = "hydrogen"
models = ["gemini-4-hydrogen-*"]
total = 6
```

A pooled usage-limit error cools down only that account's pool. Its reported reset time wins; otherwise csa uses Retry-After, then the pool or runtime cooldown. Other pools on the account stay available. Failover selects another account with a free pool slot and weekly budget, where failover is enabled.

Weekly counts come from job records. A job counts once on each account it started on, including failed and cancelled jobs and each account used during failover. Follow-up turns within the same job do not add starts. Refused jobs and jobs that never started do not count. Waiting jobs reserve budget until they start or finish, so a burst cannot overbook it. When `weekly_jobs` is configured, automatic cleanup keeps at least 7 days of job records even if `job_retention_days` is lower. Deleting those records by hand removes their budget history.

```text
Argon budget used up: 3 of 3 jobs this week on every account (weekly_jobs in pool argon). Use Opus instead.
```

The alternative names depend on which other installed runtimes have room. `csa accounts`, `subagent_accounts`, `csa doctor` and the `Room:` line show the current quota cap and each account's pools, for example `Argon: 1 running of 1, 2 of 3 this week, cooling down until ...`. Pool totals appear across accounts too. `csa accounts reset <name>` clears the account's pool cooldowns as well as its account-wide cooldown; it does not clear weekly counts.

### What goes where

- Defaults: one running worker per account with extra jobs queued, `usage_ceiling = 0.95` when usage is known, and `when_full = "refuse"` for explicit caps. Plans and extra caps are opt-in.
- Your `config.toml` holds your plans and caps: `plan`, `max_jobs`, `models`, `fallback`.
- Your agent instructions (`CLAUDE.md` and the like) hold preferences, such as which model to use for what kind of task.
- csa decides by itself: it counts running jobs, checks cooldowns and usage, picks an account, and lowers the effort when the account's plan needs it.

## Sandbox

On supported Windows, each OpenCode shell command runs inside csa's MXC process sandbox; see [Sandbox](sandbox.md). `csa setup` installs it and `csa update` keeps it current (`--no-sandbox` skips both).

```toml
[sandbox]
# enabled = false                       # run shell commands without the sandbox (default: on where Windows supports it)
# path = "C:/tools/mxc/wxc-exec.exe"    # use this wxc-exec.exe instead of csa's own install
```

`enabled` is `true` or `false`; leaving it out turns the sandbox on where this Windows supports it and off elsewhere. With `enabled = true` the sandbox is required, and on a system that can't run it the affected jobs fail. A job that should run in the sandbox never runs without it: when MXC is missing or its probe fails, the job ends as `error` and says what to do. `path` must be the full path of `wxc-exec.exe`; csa then doesn't install MXC itself, but `csa setup` and `csa doctor` still check its signature and probe it.

Claude Code main sessions have a separate opt-in mode:

```toml
[sandbox.claude]
mode = "off"                 # "off", "powershell" or "block-bash"
additional_dirs = []          # absolute existing folders in addition to the project
timeout_seconds = 120         # command timeout cap; 1..86400
```

To enable it, set the mode, run `csa setup` or `csa update`, then restart Claude Code.
These commands merge csa's sandbox hooks into the user's `settings.json` in
`CLAUDE_CONFIG_DIR` or `~/.claude`, with a backup and other settings and hooks
preserved. With `mode = "off"`, the same commands remove only those hooks.
No sandbox hooks ship in the plugin, so the default mode adds no per-command
hook startup. `csa doctor` reports hook installation and any mismatch with the
mode. See [Claude Code main sessions](sandbox.md#claude-code-main-sessions) for
the modes, required Claude Code version and command boundary.

## Scratch copies

`folder` under `[scratch]` is the full path of the folder in which [`csa scratch make`](scratch.md) puts its copies. `{parent}` in it stands for the name of the folder that the repository lies in. Without the setting they go to `.worktrees` beside the repository.

```toml
[scratch]
folder = "~/copies"
```

## Files

| Path | Contents |
|---|---|
| `config.toml` | The configuration above |
| `homes/<runtime>/<account>/` | Account folders (login, state, sessions, linked shared setup) |
| `homes/antigravity/primary/` | The folder Antigravity jobs on your primary account run in (its login stays in the OS keyring; an empty `antigravity-unified-session` file in it tells `agy` which entry to use) |
| `homes/antigravity/.reviewer/<account>/` | The bare folder the Antigravity reviewer runs from |
| `jobs/<job_id>/` | `spec.json`, `status.json`, `events.jsonl`, `result.md`, `stderr-*.log`, `runner.log`, the message logs `channel/inbox.jsonl` and `channel/outbox.jsonl`, for Claude workers the `mcp.json` and `settings.json` they launch with, and for Antigravity and OpenCode workers the review gate's `review-context.json`, `review.jsonl` (every decision) and `review-cache.json`. OpenCode command sandboxes add `sandbox-bin/` and private one-use requests/backend policies in `sandbox/`, removed after use |
| `sandbox/mxc-<version>/<arch>/` | The MXC release csa installed (`wxc-exec.exe` and its files) with `csa-install.json`, its record of what it installed |
| `state/<runtime>-usage.json` | Last known usage, cooldowns and last use per account |
| `state/<runtime>-spend.json` | Durable per-attempt spend and running budget reservations; job retention does not remove this history |
| `state/leases/` | Lock files for per-account job slots |
| `state/scratch/` | What `csa scratch` knows about each copy it made |
| `cache/claude/<account>/` | Generated `settings.json` overlay and MCP config passed to workers |

Job records and generated files contain your prompts, results and MCP server settings. They stay on your machine and are created with owner-only permissions where the OS supports it.

## Environment variables

| Variable | Effect |
|---|---|
| `CLI_SUBAGENTS_HOME` | Use a different root folder (`csa --home <folder>` sets it for one command) |
| `CLI_SUBAGENTS_DEPTH` | Set by CLI Subagents in workers; used to refuse nested delegation |
| `CLAUDE_CONFIG_DIR` | Default for `[claude] primary` when the config doesn't set it. A save by csa writes the primary in use at that time into the config |
| `CODEX_HOME` | Default for `[codex] primary` when the config doesn't set it, with the same note |
| `CLI_SUBAGENTS_SANDBOX_COMMAND` | For tests: a JSON list (`["python", "fake_wxc.py"]`) that stands in for `wxc-exec.exe` and counts as a supported system |

Workers start from a cleaned environment. Variables that identify or authenticate the host session (`ANTHROPIC_*`, `CLAUDE*`, `CODEX_COMPANION_*` and similar) are removed, so a worker can only use its own account's login. Put environment settings you want workers to have into the `env` block of your primary `settings.json`; it is passed on, minus login-related keys.
