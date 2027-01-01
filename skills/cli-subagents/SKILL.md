---
name: cli-subagents
description: Run work on another account or agent CLI with CLI Subagents. In Claude Code use csa run --watch, csa peek and csa message. Elsewhere use subagent_start, subagent_wait, subagent_peek and subagent_message. For work on the account your session already uses, use your host's native subagent tool.
---

# CLI Subagents

Follow the user's local delegation rules first, including fresh starts, access, routing and permitted fallbacks. A continuation command or refusal hint describes a capability. It grants no permission. If the user required a specific pool, account, model or effort and it can't be honored, ask before switching. A worker reports the conflict to its parent.

From a main session, use the native **Agent** tool in Claude Code, **`spawn_agent`** in Codex, or **`invoke_subagent`** in Antigravity for work on your current account. Use csa to run on another account or CLI. Automatic selection and failover skip your own account for a new job. If it is the only one, or you name it, csa directs you to the native tool. Workers that start helpers through csa follow the usual depth and job limits.

Shared context and tools depend on runtime and setup. Include the relevant rules in the task and verify required access before relying on a worker. OpenCode uses the user's one profile and keeps the job on it after a free-model limit.

Cloud dispatch is separate and requires explicit approval for the scope, environment and repository. For the Codex manager's own login use the official `codex exec --cloud` directly. Claude and Codex on a verified different login can use `csa cloud start`. Keep quota and local review checks on both routes. See [Cloud batches](../../docs/codex-cloud.md).

## One way to run a job

Every job runs the same way, for every model and tier: you (the manager) start it, keep a heartbeat on it, peek at it, message it and collect its result yourself, with no relay in between.

In Claude Code, or any host whose shell runs commands in the background:

1. Write the complete task to a file (your scratchpad), then start the job and its heartbeat in one Bash call with `run_in_background: true`:

   ```bash
   csa run --watch --runtime codex --model gpt-6.3-astra --effort high --access edit --cwd <project> --prompt-file <task file>
   ```

   The first output line is `[csa] started job <JOB>`; read the output file once for JOB. The command makes no model calls and stays quiet: one neutral line every 5 minutes (`--every 0` for none). You are told when it exits: the job finished, failed, was cancelled, or asks you a question. Its last lines give the outcome, the question or the start of the result, and the exact command to run next. Start independent jobs one after another, one background command each, then keep working.
2. Check on it whenever you like with `csa peek <JOB>`. It only reads: state, whether the runner and worker still run, model and account, elapsed time, current step, the last tool calls with short results, files edited, open questions, the last message (`--no-text` leaves the worker's words out) and the path of the full event log.
3. Talk to it directly, in the background: `csa message <JOB> --watch "<text>"` sends a follow-up and waits again; add `--reply-to <ID>` to answer a question. A running Claude or Antigravity worker reads it at its next step, so never pause a job just to steer it. If the review gate refused an Antigravity or OpenCode worker something you want done, permit exactly that action by name ("you may delete E:\old-copy"); within what the user authorized you to allow. Long text goes in a file: `--text-file PATH`. `csa pause <JOB>` stops its worker but keeps its conversation (it counts against no limit while paused); `csa resume <JOB>` continues it later as a new job. `csa cancel <JOB>` stops it for good and also cancels a paused job; `csa resume <JOB>` works on a cancelled job too. `csa result <JOB>` prints the whole result. To continue a stopped job on another account, name it: `csa message <JOB> --account <name> "<text>"` or `csa resume <JOB> --account <name>` (see [Continuing a stopped job](#continuing-a-stopped-job)).
4. Check the work before relying on it: read the diff, run the tests, confirm the files exist.

Use explicit `--access read` for lookups and reviews that only read. When the user specifies an account, model or effort, pass that choice with `--strict-pins` (`strict_pins: true` in MCP) at creation. A confirmed mismatch stops that job. Check `model_check` and `effort_check` separately. A missing report is unverified. For a required project plan or research file, use `--read-first relative/file.md` (`read_first` in MCP) on Claude, Codex or managed Antigravity.

Options: `--runtime` (`claude` by default, `codex`, `antigravity`, `opencode`), `--model`, `--effort`, `--access read|edit` (`full` only when the user asked), `--account NAME` only when needed, `--timeout SECONDS` (default 1800), `--override`, `--override-spend` and `--override-model` with the user's own words, under the Limits rule below. In a `-p` run, background commands stop after 30 minutes: add `--max-wait 1700` and run `csa watch <JOB>` again after its STILL RUNNING line.

csa never starts a fresh job on a seat signed in to your own session's account, not even when asked: it is not a separate seat. If it refuses with "same account as this session", use your native subagent tool, or tell the user the seat needs `claude auth login` with another account. A continuation is different: naming your own account on `csa message` or `csa resume` for a stopped job is allowed and moves the job there (see [Continuing a stopped job](#continuing-a-stopped-job)).

## When the user names an account for the workers

As soon as the user says which account this session's workers should use, set it before the first start, with their words:

`csa pin set claude:NAME --words "<the user's words>"`

- Add `codex:NAME` or `antigravity:NAME` if they named those too, and `--only` if they meant all workers, not just one CLI's.
- It holds for your native subagent tool, for csa and for every helper. If the pinned account is your session's own, use the native tool. Otherwise start workers with `--account NAME`.
- Full, cooling down or refused: wait or ask. Never pick another account, a shell command such as `claude -p`, or a new chat to get around it.
- A refusal may name a `pin` id. Repeat the MCP call with it.
- `csa pin clear --words "<the user's words>"` only when the user lifts it. A worker or subagent never sets or clears a pin.
- `csa pin show` says what is pinned. In Codex and Antigravity it also says if the native tool isn't guarded yet: tell the user, and install the hook only with their consent.

## What the user sees

The user watches jobs in the Agents pane: one card per job with its model, state, heartbeat and cost. Opening a running job shows its live feed: the worker's thinking (where its CLI gives it), steps, messages and notes, read with `csa peek <JOB> --json --since <cursor>` (shape in [docs/live-feed.md](https://github.com/lunati228/CLI-Subagents/blob/main/docs/live-feed.md)). You start nothing extra for it, at any effort or model. Never start an agent just to show a job.

## Continuing a stopped job

A job that stopped before it finished (pause, usage limit, cancel, timeout, error, or `lost` because the PC, the app or its runner died) keeps its worker conversation. Check local delegation rules before resuming. If they require a fresh worker, start one with the brief, later instructions, last report and working folder or branch. Otherwise, when recovering an interrupted session, continue it and never start a new job for the same work in parallel.

1. Peek first: `csa peek <JOB>` (`subagent_peek` elsewhere). Its verdict line says whether the job, or the newest job of its continuation chain, still runs. Antigravity workers often keep running after a restart of the PC or the app. A job that still runs is watched (`csa watch <JOB>` in the background) or messaged, never resumed; csa refuses to resume it.
2. Continue it: `csa resume <JOB> --watch` in the background (add follow-up text after the job id if there is any), or `csa message <JOB> --watch "The usage limit reset. Continue where you stopped."` (`subagent_resume` or `subagent_message` elsewhere). It continues the conversation as a new job and watches that one.
3. Find the job with `csa jobs --resumable` (`subagent_list` with `resumable_only: true`): this session's stopped jobs nobody continued yet, with their task. Both list only your own jobs and their helpers; `--all-sessions` (`all_sessions: true`) adds other sessions' jobs, which are never yours to continue or cancel. Continue the newest job of a chain (`continued_by` names the next one).

A stopped job can also continue on another account, conversation kept: `csa message <JOB> --watch --account <name> "<text>"`, `csa resume <JOB> --account <name>`, or `account` on `subagent_message` / `subagent_resume`. Claude and Antigravity transfer the session to the named account; other runtimes stay on the job's own account and the continuation says so by name. Naming the account you are on is allowed for a continuation (a fresh start there is still refused; see above). An `explicit_only` account takes a continuation only when it is named, and a job that started on one moves to another account when that other account is named; unnamed, it stays only if it started there, otherwise csa refuses and names the account to use. If a different account is required on a runtime that cannot transfer, do not resume on the old one. Follow the user's rules for a fresh start or ask.

A continuation inherits overrides. Check that the user's approval still covers this run before resuming. A follow-up can carry new ones under the Limits rule. Without an `override`, a continuation that only meets a full cap waits for a free slot instead of being refused. A cooldown, the usage ceiling or a budget can still refuse it; then continue it later the same way. Only a job that never started its worker has nothing to continue; start that one again.

## Switching a job's access, folder or account

Change access (`read`, `edit` or `full`), folder or account with `csa message <JOB> --watch --access edit --cwd <worktree> "<next phase>"` (`--add-dir PATH` replaces its extra folders, `--no-add-dir` drops them; `access`, `cwd` and `add_dirs` on `subagent_message`). For the account, add `--account <name>` (or `account` on `subagent_message`): Claude and Antigravity try to transfer the session. If the copy fails, check `warnings`. The worker may start a new conversation with the original task and available output. Other runtimes stay on the original account and say so. A stopped job continues with the new values. A running job is paused first (its worker stops, its conversation is kept), then continues with them; the reply says it paused. Up and down both work. The worker gets one line saying what changed. The same rules as a new job apply: `full` only when the user asked, a helper never above its parent's access or outside its folders, the folder must exist. A job that hasn't reported a session yet can't be paused; wait or cancel it. Claude Code and Codex jobs can change folder; OpenCode and Antigravity jobs keep theirs (access and extra folders still switch).

## A copy for a job that edits

`csa scratch make <name> --link node_modules`, run in the checkout, prints the folder of a copy with all uncommitted files. Start the job there with `--cwd`. Then `csa scratch diff <folder>` shows its changes, `csa scratch land <folder>` applies them to the checkout, and `csa scratch remove <folder>` deletes the copy. Use `--discard` only for work nobody needs. Don't delete a copy by hand: a recursive delete can follow a link into the real folder.

## The loop with the MCP tools

Use these where you can't run a background shell command (Codex and Antigravity hosts, other MCP clients), or when `csa` isn't on your PATH.

1. Start: `subagent_start` with a complete task (`prompt`), the project folder (`cwd`, absolute) and `access` (`read` for analysis and review, `edit` for changes). Claude workers on `read` get read-only tools (file reading, search, web) plus shell commands with read-only options, including `git diff`; a worker hook rejects writes, execution helpers and named secret paths. Start several jobs before waiting if the work is independent.
2. Wait: `subagent_wait` with the job IDs. It returns when a job finishes or a subagent sends a message or question. Call it again for the jobs still running.
3. Look without disturbing: `subagent_peek` shows the same read-only snapshot as `csa peek`. Peek before you continue a stopped job.
4. Answer: if a result shows `open_questions`, reply with `subagent_message` and `reply_to` set to the question id. To give a running subagent new instructions, send `subagent_message` without `reply_to`; don't pause it first. In Claude Code a hook also wakes an idle session when a job finishes or asks something, so you can end your turn after starting jobs.
5. Collect and check: finished jobs come back with `outcome` and `result`. `success` means the subagent finished. Collecting a result claims it and suppresses later automatic notifications. Explicit `subagent_result` or `csa result` calls can return it again. Still read the diff, run the tests and confirm the files exist before relying on it.
6. Follow up: `subagent_message` to a finished or stopped job continues the same conversation as a new job. Use it only when local rules allow reusing that conversation. See [Continuing a stopped job](#continuing-a-stopped-job). `subagent_pause` pauses a running job (its worker stops, its conversation is kept, and it counts against no limit); `subagent_resume` resumes a paused or cancelled job. Either one takes `account` to continue the stopped job on another account, conversation kept where the runtime transfers it (Claude, Antigravity).

## Writing the task

The subagent can't see this conversation. State the goal, the files or folders involved, what it must not touch, decisions already made, how to verify the result, and what to report back. Point to files instead of pasting them.

Optional arguments: `runtime` (`claude` by default, `codex`, `antigravity`, `opencode`) when a specific agent or a second opinion from another vendor helps; `model`; `effort`; `max_turns`; `timeout_seconds` (default 1800); `resume_job` to continue an earlier job's conversation; `account` to pin one account; `add_dirs`. Turn-limit support depends on the runtime.

`access: "full"` skips the CLI's own permission checks. Use it only when the user asked for that.

Codex and Antigravity workers have their own web search and page reading, which reach sites such as Reddit that block other tools, so they suit web research. Antigravity workers find YouTube videos and read their title and description, but can't watch them or read transcripts.

## When to pick OpenCode

Use `opencode` for personal projects when the user wants OpenCode or a free model and their vendor rules allow it. csa discovers OpenCode v2 (`@opencode/cli`) when `opencode` is on PATH. A missing binary adds no setup task; `[opencode] enabled = false` disables it. OpenCode is a worker only, not a supported host.

Omit `model` to keep the user's OpenCode model. When none is configured, csa uses `opencode/deepseek-v4.1-flash-free`. An unavailable model fails the job; csa never lets OpenCode fall back to another model. `effort` becomes the model's variant (`low`, `high` or `max` on the default model); an effort the model lacks fails with a clear message. Free models are for personal projects only. The provider says DeepSeek does not train on your data, but Anomaly's unpaid-content terms still apply. Big Pickle, MiMo and Flint may use collected data and the Nemotron endpoints log it; csa never defaults to them and blocks them unless the user chose that model. Free limits are per IP per day and reset at UTC midnight. On `provider.free-limit`, stop without account rotation; wait for the reset or follow the user's fallback rules.

On supported Windows, OpenCode `edit` workers' shell commands run in fresh MXC containers (workspace writes, protected git/agent settings, no Git Bash). Fixed-rule builds/tests have no internet egress, with host loopback allowed; reviewed commands get egress. OpenCode, its file tools, the gate and reviewer chain stay on the host with normal state and logins. File tools rely on gate paths. `read` allows workspace reads/list/search and no commands, so its file reads have no OS containment. `edit` adds workspace edits and ordinary read-only commands. The default reviewers are Claude Haiku at medium effort, then GPT-6 Luna at medium effort on the primary Codex account; configure `[review]` or `[[opencode.reviewers]]`. Reviewers off or unable to decide means denial. Both levels deny Code Mode `execute`, subagents and MCP servers other than `csa-parent`, send web fetch/search to review and ignore project OpenCode config. `full` uses `--auto` without gate or sandbox and requires the user's explicit request. See [OpenCode](../../docs/opencode.md) and [Sandbox](../../docs/sandbox.md), including Fence for macOS/Linux.

## Limits

Limits are enforced by csa. If a start is refused, use its suggestion only within the user's instructions. Use the reported quotas.

Accounts marked `explicit_only` require an explicit `account`; automatic selection and failover skip them. Naming one on a continuation (`csa message` / `csa resume --account`, or `account` on `subagent_message` / `subagent_resume`) counts as naming it, and naming another account moves a job that started on one. Limit failover goes only to another enabled worker account: never an explicit-only one and never your own account. With `failover = "off"` a limited job stops, and its final message names the command to continue it on another account (`csa message <JOB> --account <name>`). All account spend caps apply together, including rolling windows, and nothing bypasses them, except caps marked `soft cap`: those only refuse new starts, running jobs finish, and `override_spend` lets one through. A `budget` outcome stops without retry or failover, so follow its message or wait for room under every cap.

The user may also have model rules: which model runs at which effort, and which models a job csa started may not start itself. A start that breaks one may suggest another pair on refusal. Take it only when allowed. If the message asks for the model or the effort, name it. Only if the user asked for the refused pair, use `override_model`.

Never set override, override_spend or override_model on your own judgment; use one only when the user asked for more jobs, for spending past a cap, or for exactly that model and effort in this conversation, or confirmed after you warned them and told them how much of the 5-hour window is left. Use csa's reported usage and reset time; if the window is unknown, say so. Otherwise ask the user or use an authorized fallback.

Put the user's own words in the option for that limit; none lifts another's, and the refusal names the right one:

- `--override "user asked for 6 Codex agents"` (`override`): job caps, quota steps, the usage ceiling, pool budgets and queueing.
- `--override-spend` (`override_spend`): soft spend caps and the OpenRouter weekly cap.
- `--override-model` (`override_model`): the user's model rules, and an account's model list and effort cap where the user marked them as their own rule.

Empty values are rejected. Nothing lifts cooldowns after real usage-limit errors, hard spend caps, the models and efforts an account offers, login, depth and access. Such jobs count toward later starts, and the words are stored and shown in job lists, follow headers and status/result summaries. A new start needs its own words. A continuation of a stopped job keeps the original job's unless its follow-up gives new ones; another model or effort needs a new `override_model`.

## Outcomes

| outcome | What to do |
|---|---|
| `success` | Check the work |
| `paused` | The worker stopped on purpose and the conversation is kept; the job counts against no limit. Resume it with `csa resume <JOB>` (or `subagent_resume`), or cancel it for good with `csa cancel <JOB>` |
| `usage_limit` | A strictly pinned account stays fixed, including on resume. With on-limit failover, jobs without a named account can rotate. A continuation that names an account without strict pins tries it first and can then rotate. Automatic failover skips explicit-only accounts and your own account. With `failover = "off"` the job stops and its final message names `csa message <JOB> --account <name>`; switch only if authorized, or wait for reset. OpenCode free limits never rotate accounts; check the UTC reset time. |
| `no_account` | All accounts are busy or cooling down; continue the job later, or tell the user |
| `auth` | For an extra account, ask the user to run `csa accounts login <name>`; add `--runtime codex` or `--runtime antigravity` for non-Claude accounts. For a primary login, use the vendor CLI (`claude auth login`, `codex login`, `agy` or `opencode auth login`). OpenCode has no extra account folders in this version. |
| `timeout`, `max_turns` | Narrow the task or raise the limit |
| `error`, `lost` | Read `message` and `warnings`. `lost` means the runner died (the PC was switched off, or a crash); the job keeps its conversation. If local rules allow resuming, continue the job once at most. `model at capacity after N retries` means csa already waited and retried, and the model stayed overloaded. Fall back as your delegation rules say; do not manage another retry timer. |

## Per host

Read the note for the CLI you are running in once: [Claude Code](hosts/claude-code.md), [Codex](hosts/codex.md) or [Antigravity](hosts/antigravity.md). It covers how waiting works there and where to put new skills, MCP servers and instructions so every subagent shares them.

- Claude Code: `csa run --watch` and `csa message --watch` as background commands; Claude Code tells you when each exits.
- Codex: waits end after 240 seconds; call `subagent_wait` again until the jobs finish.
- Antigravity: keep waits to a few minutes and call again.

## What subagents get

A worker may get shared settings or paths to instructions and skills. A path doesn't prove the worker read a file or that the host's hooks run there. Claude, Codex and OpenCode workers get `message_parent` (progress notes), `ask_parent` (a question; it waits for your answer) and `check_parent_messages` (follow-ups you send). OpenCode also receives instruction-file paths in its config and exposes the parent tools individually with `codemode: false`. Antigravity workers get them in their own temporary home; the primary file-login fallback has no parent channel. See [Gemini messages](../../docs/gemini.md#messages). With `max_depth = 2`, Claude, Codex and Antigravity workers one level below you may start helpers of their own (at most their own access and folders; their helpers can't go further); OpenCode workers can't. Antigravity workers get these tools from a `subagents` server, described without the product name ([Gemini helpers](../../docs/gemini.md#helpers-of-their-own)). Tools built into the Claude desktop app itself (its browser or terminal panes, for example) aren't available to them. Plugins from another CLI are not translated into OpenCode plugins.

Never put secrets or credentials in a prompt.
