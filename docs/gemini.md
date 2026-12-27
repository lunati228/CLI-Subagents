# Gemini through Antigravity CLI

CLI Subagents runs Gemini (and the other models Antigravity offers) through Google's Antigravity CLI, `agy`, with `runtime: "antigravity"`.

Check Google's terms first. The [Antigravity FAQ](https://antigravity.google/docs/faq#can-i-use-antigravity-cli-headless-mode-in-third-party-coding-agents-or-automate-account-switching) says consumer plans don't support wrapping `agy` inside third-party coding agents or automating account rotation, and points that use to a Gemini Enterprise or AI Studio API key. Use this runtime with an account route Google allows. Details are in [provider terms](research/provider-terms.md).

## Setup

1. Install Antigravity CLI from [Google's documentation](https://www.antigravity.google/docs/cli/) and run `agy` once to sign in.
2. Install `csa` (see the [Claude Code guide](claude-code.md#1-install)).
3. Check: `csa accounts --runtime antigravity` lists the binary, its version and whether it can list models.

There is nothing else to configure. Jobs run on the account you signed in with in `agy`. Extra Google accounts are optional; see [More than one Google account](#more-than-one-google-account).

agy updates itself: it renames `agy.exe` to `agy.EXE.<time>.old`, then a background copy of itself (`--bg-updater`) writes the new one. On Windows a job that ends while that copy runs waits for it, up to 5 minutes, before csa stops the job's processes. If an update was cut off anyway (a reboot, for example) and only the `.old` copy is left, csa puts `agy.exe` back from it before the next job.

## Native agents when Antigravity is the host

Run `csa setup --host antigravity` and start a new session. The main agent
runs jobs with the `subagent_*` MCP tools: start, short waits, `subagent_peek`
to look without disturbing a job, `subagent_message` to answer or continue it.
Setup also installs a companion plugin (`cli-subagents-relays`) that carries
the shared skill. Earlier versions put four viewer agents in it; setup and
`csa update` remove them. See [host setup](hosts.md#antigravity).

## Using it

```bash
csa run --runtime antigravity --model gemini-4-hydrogen-high --access read "Review src/auth.py for bugs"
```

From a host, pass `runtime: "antigravity"` to `subagent_start`. `agy models` lists the model IDs your account can use. `effort` maps to `--effort`, except for model IDs with an effort suffix (`-minimal`, `-low`, `-medium`, `-high`, `-xhigh`, `-max`) or a `claude-` or `gpt-` prefix. For those models, csa omits `--effort` and adds a warning.

| `access` | Antigravity mode |
|---|---|
| `read` | `--mode plan`, behind the review gate: reads, read-only commands and the parent channel |
| `edit` | `--mode accept-edits --sandbox`, behind the review gate: edits in the project, commands in agy's sandbox |
| `full` | `accept-edits` plus `--dangerously-skip-permissions`: no gate, no sandbox |

The review gate answers the permission questions a headless `agy` run can't ask you. See [Safety](#safety).

Antigravity's own auto mode (a reviewer agent for commands) isn't available on every account or on Windows. Where your account has it, set `edit_permission_mode = "auto"` under `[antigravity]` in the config; AGY falls back to its default mode with a warning when it isn't available.

Read jobs can search the web (`search_web`, Google search) and fetch pages (`read_url_content`). In a test on 2026-10-17, a Flash worker fetched a Reddit listing from `www.reddit.com` (`old.reddit.com` sent it to a login page) and found Reddit threads through search. It also found a recent YouTube video with its title, channel, date and description, but couldn't watch it or read a transcript, and presented the description as what was said in the video. Ask for source URLs and check what you rely on.

The whole generated prompt travels as a command-line argument and is limited to 24,000 characters, including injected worker, host, parent channel and safety notes. Point to files instead of pasting them. The job's `timeout_seconds` is passed to `agy` as `--print-timeout`.

## Messages

Workers get `message_parent`, `ask_parent` and `check_parent_messages` through `csa-parent`. Each managed worker has a temporary home with its own `config/mcp_config.json`, which includes that job's ID. The account setup lock is released before the worker starts. If setup waits 30 seconds for the lock, failover can try another account with room. The primary file-login fallback has no parent channel. See [Limits](#limits-1).

Jobs started from Claude Code also get that session's MCP servers in the same file (`share_parent_mcp = true`, the default). Your own Gemini servers win when a name appears in both.

A message steers a running Antigravity worker, no pause needed. A `csa message` or `subagent_message` sent while the job runs is added to its conversation before the next model call, by a `PreInvocation` hook (`agy_steer.py`) in the worker's temporary home; a command or model call already under way finishes first. If agy doesn't report the message as added (it came after the last model call, for example), the runner delivers it as a follow-up turn.

The review gate reads the same messages. A direct permission from the main session, in the task, a message or an answer to `ask_parent`, lets the reviewer allow exactly the action it names ("you may force-push the branch docs-old"), and a later message can withdraw it. General wording permits nothing extra. No permission lifts the fixed rules or covers credentials, sending secrets out, the sandbox, agent hooks and settings or the gate itself, and a message from another worker is never a permission. OpenCode jobs use the same gate and the same rule. A `subagent_message` sent to a finished job continues the same conversation as a new job.

## Helpers of their own

With `max_depth = 2`, an Antigravity worker one level below your session can start helpers, under the same rules as Codex and Claude workers. Its temporary home gets one more MCP server in `config/mcp_config.json`, named `subagents`, with the job tools (`subagent_start`, `subagent_wait`, `subagent_peek`, `subagent_message`, `subagent_result` and the rest), and its task note says how to use them. The entry carries the job's id, its depth and your real `HOME` (agy starts MCP servers with the worker's own temporary home and, on an extra account, the SSH variables of its file login; the server drops those, so a helper on your primary account doesn't ask for a login). Two jobs on one account each have their own file, so a worker's tools act only for its own job.

- A helper runs one level down. There the entry, the note and the trust are gone, and csa refuses a start anyway (`max_depth`).
- A helper gets at most the worker's access, and its folders must lie inside the worker's folders or other checkouts of the same repository. Caps, pools, spend caps and cooldowns apply as for any start.
- Waits from an Antigravity worker end after 240 seconds, as for Codex; the worker calls `subagent_wait` again.
- The gate approves calls to the job's own `subagents` server without a reviewer, as Codex approves its job tools. A server of yours with that name is left out of such a job (with a warning); in other jobs it stays and goes to review.
- Nothing the worker sees names the product: the server runs with `--neutral`, which rewrites its descriptions, errors and hints (`csa peek <job>` becomes `subagent_peek`).
- csa doesn't pick the helpers' models. The worker reads your instructions and chooses by your delegation rules, as Codex workers do.

## More than one Google account

This is at your own risk. Google's [Antigravity FAQ](https://antigravity.google/docs/faq#can-i-use-antigravity-cli-headless-mode-in-third-party-coding-agents-or-automate-account-switching) says consumer plans don't support automating account switching. Nothing changes until you add an account. Once you do, jobs switch between your accounts automatically, as they do for Claude and Codex; set `failover = "off"` under `[antigravity]` to keep them on your main account.

### How it works

Each extra account gets a folder under `~/.cli-subagents/homes/antigravity/`. During sign-in, `agy` runs with `HOME` and `USERPROFILE` pointing there. CLI Subagents sets `SSH_CONNECTION`, `SSH_CLIENT` and `SSH_TTY` so `agy` stores a file login there. Workers link the account's `antigravity-cli` directory into their temporary home, so they share the account's login and conversations. On macOS and Linux, the extra account's XDG folders also stay in its account folder. Your primary account uses the OS keyring and keeps its conversation state in `homes/antigravity/primary`.

This relies on `agy` behaviour that Google doesn't document. If a later `agy` stops honouring it, the login won't stick in the folder: `csa doctor --runtime antigravity` then shows the account as not logged in, and its jobs end with the outcome `auth` and the login command to run.

Your setup in `~/.gemini` is linked into each account folder, so there is still one copy of it:

| What | How it gets into the account folder |
|---|---|
| `GEMINI.md`, `AGENTS.md`, `config/GEMINI.md`, `config/AGENTS.md` | hard links |
| `config/rules/`, `antigravity-cli/rules/` | one folder link each |
| `config/skills/`, `antigravity-cli/skills/`, `antigravity-cli/plugins/` | one link per entry; the cli-subagents plugin is left out, and a worker that may start helpers gets the `subagents` server instead ([Helpers of their own](#helpers-of-their-own)) |
| `config/config.json` | copied unless it sets `enableAdc`, which can select a login of its own |
| `config/hooks.json` | written in the worker's temporary home with your hooks and the review gate |
| `antigravity-cli/settings.json` | written before each job: your settings with `toolPermission` set to `request-review`; left out when they set `modelProvider` |
| `config/mcp_config.json` | written in the worker's temporary home with your MCP servers, the Claude session's servers, `csa-parent` and, when the worker may start helpers, `subagents` |
| `.gitconfig` (next to `.gemini`) | written in the worker's temporary home; copies only `user.name`, `user.email` and `user.signingkey` from your git config, so git keeps your identity without credential helpers, URL rewrites or other sections, while `git config --global` in the worker only changes this file |

Managed primary jobs get the same setup, including settings with `modelProvider` or `enableAdc`. When sync first replaces an account's existing `settings.json`, `hooks.json` or `mcp_config.json`, it keeps a copy beside the file (`*.before-cli-subagents`).

Every job refreshes its setup. `csa accounts sync NAME --runtime antigravity` refreshes the persistent account folder used by `csa launch`. The account folder's MCP config contains the shared user servers.

### Steps

1. Run `csa accounts add NAME --runtime antigravity`. It creates the folder, links your setup, prints the risk note and starts `agy` in that account's environment.
2. `agy` prints a Google sign-in link. Open it, sign in with the other account, paste the code back into `agy`, then exit `agy`. Odd characters may show up in the prompt because `agy` queries the terminal when it thinks it runs over SSH; ignore them. To sign in later or again, run `csa accounts login NAME --runtime antigravity`.
3. Run `csa doctor --runtime antigravity`. It lists each account with its folder, whether a login file exists, whether it's enabled, and any cooldown.
4. Pin a job to the account with `account: "NAME"` (`--account NAME` on the command line). Use [strict pins](configuration.md#strict-pins) to keep that account on continuations. Rotation between accounts is on by default for eligible jobs, and `failover = "off"` under `[antigravity]` turns it off.

With `failover = "on-limit"`, the default, a new job goes to the least recently used account that isn't cooling down. `include_primary = false` leaves the primary out of that rotation. When an account runs out of quota during a job, csa tries to continue the conversation on the next account. The copy includes `conversations/<id>.db`, its write-ahead log if present, and `brain/<id>/`. The first turn after the move starts with a cold prompt cache. If the destination already has the same or a newer copy, csa keeps it. If the copy fails, the job starts a new conversation with any available partial output. Limit failover goes only to another enabled worker account, never an explicit-only one and never the caller's own account.

A stopped Antigravity job can also be continued on a named account, conversation kept: `csa message <job> --account NAME "<text>"`, `csa resume <job> --account NAME`, or `account` on `subagent_message` / `subagent_resume`. The conversation is copied to that account as above, explicit-only accounts included when named. Naming the caller's own account is allowed for such a continuation.

An unpinned `resume_job` first tries the account that ran the previous job. If its quota reset is scheduled before the prompt cache expires, csa waits for it. If the reset is at or after expiry, csa tries another account right away. When the owner's slots are busy, csa waits for a slot until the cache expires, then tries another account. `csa follow` prints the reason for each decision.

The window starts at the previous turn's recorded end. Set `resume_cache_minutes` under `[antigravity]` to change the 60-minute default. `opus_resume_cache_minutes` defaults to 5 for `claude-opus-*`. Set either window to `0` to skip cache-based waiting for those models. A resume without a model uses the previous job's model when recorded.

For a stopped Antigravity job, you can use `csa run --runtime antigravity --resume-job JOB --model gemini-4-neon-high`, with `--account NAME` to continue it on that account instead. This sends the requested model and the original conversation ID to `agy`. A model switch tries the owner first and skips waiting for the old model's prompt cache. If the conversation cannot be copied or `agy` refuses the resume, csa reports the error and keeps the original resume point and model for a retry. Compatibility with existing Opus thinking blocks still needs a live check.

In rotation, accounts without a login file are skipped. A job pinned to one ends with `auth`. With `failover = "off"`, unpinned new jobs use the primary account and unnamed continuations stay with their previous account; a limited job stops and its final message names `csa message <job> --account <name>`. A continuation that names an account still moves there, `failover = "off"` or not.

### Limits

- `agy` reports no usage figures, so rotation picks the least recently used account, not the one with the most quota left.
- MCP servers and hooks run with the account folder as their home folder, so whatever they keep under `~` (caches, their own logins) is separate for each account.
- `agy` quota errors include wording such as "quota", "resource exhausted", "rate limit" or "429". A reset such as `Resets in 147h42m` supplies the cooldown end. When the model matches a configured pool, the cooldown applies to that account's pool. Other models can still run there.
- `csa launch --runtime antigravity --account NAME` opens an interactive session on an extra account; it doesn't take a job slot.

## Safety

A headless `agy` run can't ask you anything. Without help it refuses every action that needs a yes (shell commands, MCP tool calls, reads outside the project), and often stops right there with an empty answer. CLI Subagents answers those questions with a review gate, so read and edit jobs can work on their own without you approving each step.

### How the gate works

The gate is a `PreToolUse` hook in the worker's folder. `agy` calls it before every tool call, and it answers "approve" or "deny":

1. Fixed rules decide the clear cases at once, with no model call.
   - Approved: reads inside the project (`add_dirs` included), ordinary workspace edits in edit jobs, reading the instruction files and skill folders of the session that started the job (so a worker started from Claude Code can read your `CLAUDE.md`), the `csa-parent` tools, the job's own `subagents` tools when it may start helpers, and plainly read-only commands such as `git status` or `ls`. In edit jobs, sandboxed commands pass unless the rules flag something risky. Edits to instruction files, `settings.json`, `hooks.json`, `.mcp.json`, CI workflows and editor or container configuration go to review unless a deny rule applies.
   - Denied: logins, keys and tokens (`~/.ssh`, `.env`, `*.pem`, credential stores, agent login files), CLI Subagents' own state, edits to `.git` and to agent configuration (`.agents`, `.gemini`, `.claude`, `.codex`), force pushes, publishing and deploying, deletes outside the project, credential tools, and encoded or downloaded code. In read jobs: every edit.
2. A chain of reviewers judges the rest. Each is a separate model call with no tools that sees the action, a few facts about the job the original task, recent tool-call summaries and a written policy, and answers with one JSON object. The default chain is Claude Haiku at medium effort, then GPT-6 Luna at medium effort on the primary Codex account. The next reviewer is asked only when one gives no verdict (a limit, a missing login or CLI, an error, a timeout, an answer that isn't the JSON or two that contradict themselves). A refusal has to name the policy rule it rests on; code quality or a step that seems unnecessary is no reason. The reviewer also sees what the worker said it is doing, as untrusted text that permits nothing, except for actions the rules call risky or that touch agent settings. A denial is final, and so is an approval rated high or critical risk, which counts as a denial. If no reviewer gives a verdict, the action is denied.

A denial goes back to the worker with its reason and a hint about what would be acceptable, and the worker carries on another way. After three refusals in a row it is told to stop trying variants and ask the main session. A shell command is reviewed every time it runs, because the scripts and manifests it runs may have changed since. Any other action is reviewed once per job, and a repeat with the same arguments (for an edit, the same content) reuses the answer.

Read-only shell commands use an allowlist of known options. Output files, preprocessors, external diff and textconv helpers, indirect file lists, and unknown options go to review, including attached forms such as `sort -oFILE`. Ordinary commands such as `git status`, `git log`, `git diff`, `Get-Content README.md`, `ls` and `dir` still pass, also joined with `;` or `&&` and cut or sorted through a pipe (`git log | head`). `rg pattern README.md` passes when the named file exists. Searches of directories (`rg pattern .`, `grep -r`), content globs (`cat **/*`), pipelines that open further files (`ls | Get-Content`), and native directory-wide content searches (`grep_search`) go to review in read jobs because they can reach secret files beyond the literal paths in the call. The same shell searches go to review in edit jobs with `sandbox = false`. Each path in a PowerShell list (`a,b`) and the target of a provider path (`FileSystem::C:\x`) is checked on its own. Network and device paths (`\\server\share`, `\\?\`, `\\.\`, `\??\`) outside the job's folders are denied without being opened, because opening one connects to that server from your machine. Name individual files for reads that need no review. With the reviewer off, these broader reads are denied.

Secret-name checks include Windows stream aliases (`.env::$DATA`, `.env:stream`), case differences and trailing dots or spaces. Ambiguous DOS short names such as `CREDEN~1.JSO` are denied.

The shared shell parser also sends single-quoted commands and shell escapes it cannot interpret consistently to review. Globs for commands such as `find`, `fd`, `tree` and `sort` need review because a matching filename could be interpreted as a write or execution option.

If anything goes wrong, the gate fails closed: a missing or broken job file, unreadable input, or a crash means deny. The worker folders keep `toolPermission = "request-review"`, so if the hook doesn't load at all, `agy` falls back to refusing those actions instead of running them.

### The sandbox

Edit jobs run with `agy --sandbox`. Commands then run in an OS sandbox: they can write only to the project and the temp folders, can't read the rest of your home folder, and have no network. A command that needs more (installing packages, `git push`) asks to leave the sandbox, and the reviewer decides, as in Codex. Checked on Windows with agy 1.3.6; macOS and Linux follow Google's docs but are untested here.

The sandbox doesn't protect `.git` or agent settings inside the project. In edit jobs, the gate sends sandboxed commands that name them (`.git/hooks`, `core.hooksPath` and the like) to the reviewer, but a disguised write can get through. In read jobs, interpreter code and other commands that aren't plainly read-only always go to review, even if sandboxing is enabled. A sandbox that permits workspace writes cannot enforce read access or prevent a script from installing hooks that run later.

### Compared with Codex and Claude Code

- Codex auto-review: the OS sandbox holds every command, and a second model judges only what wants out of it, with the conversation in view. Edit jobs here work the same way, except the reviewer doesn't see the conversation.
- Claude Code auto mode: a classifier judges risky actions as they come, with your messages in view; there is no sandbox by default. Read jobs here work like that, with fixed rules in front.
- The reviewer uses the original task to judge whether a consequential action is in scope. A push or an MCP call that sends or changes things outside your machine still needs specific authorization.

### Cost

Reads, ordinary workspace edits, read-only commands and sandboxed commands that pass the fixed rules cost nothing extra. A reviewed action starts with a Haiku call on your primary Claude account. The chain uses the configured Luna fallbacks only when the previous reviewer gives no verdict. An explicitly configured `agy` reviewer runs in a bare folder whose hook denies every tool. If csa cannot prepare that folder, it skips the reviewer.

### Watching it

`csa follow` and the live view of a running job print one `review:` line per decision, except routine approvals of reads and edits. The job folder keeps every decision in `review.jsonl`.

### Settings

The reviewer chain is shared with the OpenCode gate under `[review]`, or set for this gate alone with `[[antigravity.reviewers]]`. Entries take `provider` (`claude`, `antigravity` or `codex`), `model`, `account` and `timeout`. Claude and Codex entries also take `effort`.

```toml
[[review.reviewers]]
provider = "claude"
model = "haiku"
effort = "medium"

[[review.reviewers]]
provider = "codex"
model = "gpt-6-luna"
account = "spare"   # optional: a second Codex account of yours
effort = "medium"

[[review.reviewers]]
provider = "codex"
model = "gpt-6-luna"
account = "primary"
effort = "medium"
```

The older `reviewer` (`"agy"`, `"claude"`, `"codex"` or `"off"`), `reviewer_model` and `reviewer_account` keys under `[antigravity]` still work as a one-entry chain. `sandbox = false` sends every non-read-only command to the reviewers. See [Review gate](configuration.md#review-gate) for the details, including how Codex runs as a reviewer.

### Limits

- `access: "full"` skips the gate and the sandbox.
- If your primary account's login is a token file in your home folder (`agy` does that when it finds no keyring, as on many Linux servers), its jobs keep running in your real home without the gate or parent channel. Edit jobs still request `--sandbox` when enabled. Managed read and edit jobs stop before launch if the gate could not be installed.
- In edit jobs, broad content searches can still show lines from secret files. Read jobs send these searches to review; the reviewer must assess whether their scope excludes secrets.
- MCP servers that need their own OAuth login are signed in per folder, so they may ask again in a worker folder.
- `csa launch` on an extra account opens `agy` in a folder that has the gate's hook; outside a job the hook stays out of the way and `agy` asks you as usual.
- Jobs on your primary account keep their conversations in their folder, not in your own `agy` history.

## Quota pools and Argon

Quotas depend on the Google AI plan. Google's [plans page](https://antigravity.google/docs/plans) (checked 2026-11-27) says paid AI Pro gets a quota that refills every 5 hours until a weekly limit, with Gemini 4 Neon, Carbon, Argon and Hydrogen inside one shared Gemini quota. Free and AI Plus get a smaller quota that refreshes only weekly, with Gemini 4 Hydrogen (and Gemini 3.8 Flash until 2026-11-30). Google publishes no request counts; quota use follows the amount of work, so long or wordy jobs use more. On a weekly-only plan, keep Hydrogen jobs short and cap how many run at once.

agy reports no remaining quota. csa knows only recorded job starts and usage-limit failures. Configure separate `argon` and `hydrogen` pools to cap concurrency and track a rolling weekly job budget; see the [pool example](configuration.md#model-pools). These controls are off until configured. A pooled quota failure cools down only that account's pool, using a reported reset time or its configured cooldown. With failover enabled, the job moves to another account that has room in the pool.

The example matches `gemini-4-argon-*` and budgets 3 Argon jobs per account in 7 days, with at most 1 running on each account and 2 across accounts. Hydrogen allows 6 across accounts; on AI Plus a lower cap such as 2 suits the weekly quota. These are example caps, not Google's published job allowances. The assumed Argon IDs are `gemini-4-argon-low`, `gemini-4-argon-medium` and `gemini-4-argon-high`; use the IDs your agy version lists. They have not been tested live here.

`csa accounts --runtime antigravity`, `subagent_accounts`, doctor and the `Room:` line show each pool's running jobs, weekly count and cooldown. When every eligible account has used its Argon budget, the refusal names `weekly_jobs in pool argon` and suggests an available alternative.

## The standalone adapter

[`adapters/antigravity/`](../adapters/antigravity/) is the original Windows MCP server for AGY. It runs `agy` through ConPTY (older versions printed nothing to a pipe) and routed shell commands through its own reviewer and a signed approval broker. The review gate above replaces that reviewer, and current `agy` versions print to a pipe, so the core runtime is the one to use.
