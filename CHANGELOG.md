# Changelog

## 0.2.112 (unreleased)

- `csa pin` keeps a session's new workers and their helpers on the account the user named. Other accounts, failover and other ways around it are refused before anything starts. Native subagents in Claude Code are checked by the plugin's hook. Codex and Antigravity get theirs with `csa pin hooks --install`. Sessions without a pin work as before. See [account pins](docs/account-pins.md).

## 0.2.109 (unreleased)

- Managers can delegate approved Codex reports and file changes to a personally billed GitHub Codespace. The new command verifies the remote account, checkout and returned patch separately from local jobs.

## 0.2.108 (unreleased)

- Cloud managers can reserve native slots, check a published branch in the default environment and verify the first checkout before starting more workers. Public search is opt-in for reports without a repository.

## 0.2.107 (unreleased)

- Command summaries in follow, peek and the live feed mask recognized credential arguments before shortening them. Original event files are unchanged.
- Refreshing a paused job after cancellation in another client now removes the obsolete controls.
- The delegation command now shows how to keep explicit account, model and effort choices fixed. The OpenCode guide and quick start distinguish guarded jobs from full access.
- The upgrade check now starts a job through an MCP server loaded from either 0.2.101 or 0.2.106, before and after the server has listed its tools.

## 0.2.106 (unreleased)

- Cloud checkout checks accept the same GitHub origins as the local preview and stop when Git cannot verify a clean checkout. Prepare a fresh preview for unsent repository tasks. Previously submitted native turns can still be collected.
- [Installation instructions](llms-install.md) now cover all hosts in one place. The quick start checks each runtime without launching paid or quota-consuming jobs.

## 0.2.105

- Route same-account Cloud launches to the native Codex CLI. Verify distinct ChatGPT users across login folders. Keep local collection and recovery available from any manager.

## 0.2.104

- Approve a batch once and run independent Codex Cloud workers within the configured CSA limits. Collect each result separately.
- Compress patches, check their digest and replay them locally. Large changes can also use the original patch file with the desktop record.

## 0.2.103

- Add a separate, manager-only `csa cloud` workflow. It requires an approved preview and a Codex desktop receipt. Returned patches stay outside the checkout for local review.

## 0.2.102

- Reject Codex Cloud and remote routing flags in local launch commands. Refuse hosted execution requests and saved jobs instead of silently running them locally.

## 0.2.101

- Managed Antigravity workers can discover global Claude skills and their references. Native names and manual-only skills retain their precedence.
- [Worker context](docs/hosts.md#what-reaches-a-worker) is opt-in. Use `--read-first` for required project documents. Secondary Codex profiles can install their own context hook. A job from another checkout leaves the installed hook alone.
- `--strict-pins` keeps named choices on retries and continuations. Model and effort evidence are reported separately. Omitted access on a resumed job now inherits its previous access.

## 0.2.100

- `csa pick --pool NAME` limits the suggestions to the named pool. When it cannot take the job, the caller should ask before switching. Local delegation rules also decide when to resume a conversation or start fresh.
- `csa context --install` leaves manual-only Claude skills out of automatic discovery in Codex and Antigravity. It keeps the original files available for explicit requests and preserves links it does not own.
- Job summaries distinguish a requested model from the model the worker reported. A confirmed mismatch wakes a waiting caller. The caller still decides whether to cancel the running job. A missing model report leaves the check unverified.

## 0.2.99

- The Usage panel leaves out accounts that are turned off, and `csa usage` no longer lists their spend. Before, an OpenRouter key shared with an account that is on was listed twice.
- The Usage panel names every Claude seat by its account name; the plan stands beside it. Before, a seat was called just "Pro" or "Max" when no other had that plan.
- After a change to `config.toml`, the Usage panel no longer shows the stored figures from before it, so a renamed account has its new name at once.

## 0.2.98

- csa now says when a Claude Code or Antigravity job runs on another model than the start named: `csa run --watch` and `csa watch` return at once with a `[csa] WRONG MODEL` line, `csa peek` shows it, and the job carries a warning. The job itself runs on until you cancel it. In 834 recorded jobs every reported model was the one asked for, so it would have said nothing there.
- Fixed in `csa scratch` on macOS and Linux: landing a file renamed only in its case deleted it on macOS, `--link` refused a folder that is itself a symlink, and a linked folder that someone added to the index was treated as part of the copy.

## 0.2.97

- New: `[[model_rules]]` says which model may run at which effort. A start that breaks a rule is refused with the right pair in the message, from every app and for helpers. A rule with one effort fills it in when a start names none. `helpers = false` keeps a rule's models from jobs csa started: such a job is told to take another model, do the work itself or report back. Without rules nothing changes. [Details](docs/configuration.md#model-rules)
- New account setting `soft_model_limits = true`: `models` and `max_effort` on that account are your own rules, so `override_model` passes them. Without it they stay hard, as before.
- One option per limit, each with the user's own words: `override` (`--override`) lifts job caps and the usage ceiling, `override_spend` (`--override-spend`) soft spend caps and `openrouter_weekly_cap_usd`, and `override_model` (`--override-model`) model rules and `soft_model_limits`. None lifts another's limit, so an `override` no longer passes `openrouter_weekly_cap_usd`. Each refusal names the option that lifts it, or says that none does. Stored jobs with only an `override` go on; it lifts their job caps. [Details](docs/configuration.md#user-authorized-overrides)
- New: `csa pick --tier high --kind debug` says which model and account should take a piece of work, best first, each with its start line for the app that asks. The order is yours, from `~/.cli-subagents/pick.toml`; csa adds which pools have room, judged as a real start judges it, and which account the session is on. It only advises, starts nothing and calls no model. `reserved_for = "main"` keeps a pool for the main session: its native subagents (`--subagent`) then get only the session's own account, through the app, and jobs csa started get nothing of it. `reserved_for = "app"` keeps a pool from those jobs only. Subagents and jobs get `subagent_start` calls instead of `csa run` lines. The start lines leave the access open (`--access '<read|edit>'`) unless the kind or `--access` sets it. [Details](docs/pick.md)
- New: `csa scratch make`, `diff`, `land` and `remove` handle throwaway copies of a checkout. A copy is a git worktree with your uncommitted and untracked files; `--link node_modules` links ignored folders into it. Landing refuses and changes nothing when a file changed on both sides; removing refuses unsaved work and never touches what a link points to. [Details](docs/scratch.md)
- New account setting `soft_spend_caps = true`: `spend_caps` and `spend_cap_usd` then only refuse new starts. A running job is never stopped and gets no `--max-budget-usd`, and `override_spend` starts a job past the cap. Without the setting caps stay hard. [Details](docs/configuration.md#soft-spend-caps)
- New: rename an account without losing its history. `aliases = ["old-name"]` on an account, and `primary_name` with `primary_aliases` for the primary account, keep the old names working wherever csa takes an account name; jobs, usage, cooldowns and spend stored under them still count. [Details](docs/configuration.md#renaming-an-account)
- The first line of `csa run --watch`, `csa watch` and `csa follow`, `csa peek` and the job card in the Agents pane now say which plan the job's account has and that the job is a separate process, not part of the app: `account work (max-20x plan; separate process, not part of this app)`. API-key and OpenRouter accounts say so instead of a plan. `csa jobs --json` has it as `account_plan`.
- A running job on an account at its `openrouter_weekly_cap_usd` now takes follow-up messages and auto-continue turns. Before, the next turn was refused and the job ended early.
- The review gate for Antigravity and OpenCode jobs refuses less harmless work. In OpenCode `edit` jobs with the sandbox, scripts, pipes and chains that only touch the project run without a reviewer and without any network; deletes, changing git commands, logins, agent settings and network use still go to the reviewer. In `read` jobs, files that don't exist and joined or filtered read-only commands pass. The reviewer judges danger only, must name the rule behind a refusal, is asked again when its answer contradicts itself, sees what the worker says it is doing (as untrusted text that permits nothing), and the worker hears what would be acceptable. Of 9,318 logged calls, 711 instead of 3,254 need a model (`docs/evidence/review-gate.md`); with Haiku as the reviewer, 39 of 39 harmless and 39 of 39 dangerous invented actions were judged right (36 and 39 before). A script or command that plainly changes an agent's hooks or settings is refused by rule. How Claude Code and Codex do it: `docs/research/review-gate-intent.md`.
- Effort `max` now reaches Codex as `max` when the model offers it; before, csa always ran it at `xhigh` without saying so. When the model or an older Codex (below 0.138.0) doesn't offer it, the job runs at the next level down and says why. The first `[csa]` line and `csa peek` now show the effort a job really runs at, also when an account's `max_effort` lowers it. [Details](docs/codex.md#effort-max)

## 0.2.96

- A message now steers a running Antigravity job: the worker reads it before its next model call, so there is no need to pause the job first. In two live runs it arrived 2.3 s after sending; before, it waited for the whole turn to end. How: `docs/research/2026-12-22-agy-steering.md`.
- The review gate for Antigravity and OpenCode jobs now reads the main session's messages and answers, also those from before a pause, and up to 6,000 characters of the task instead of 1,200. A direct permission lets the reviewer allow exactly the action it names; a later message withdraws it. It never covers credentials, sending secrets out, the sandbox, the gate itself or the fixed rules, and a message from another worker is never shown as one. Measured: `docs/evidence/direct-permission.md`.

## 0.2.95

- Antigravity jobs on the primary account no longer fail with "Authentication required" after an update of the Antigravity app. The app moves the login to a new keyring entry and marks that with an empty file in `~/.gemini`; without that file in the job's own folder, `agy` 1.6.1 found no login. Job and reviewer folders now get the same marker.

## 0.2.94

- Ordinary edits by Antigravity and OpenCode jobs no longer go to the reviewer just because `~/.claude`, `~/.codex` or `~/.gemini` holds more than 256 files. Of 482 files in this repo, 482 needed a reviewer before and 4 do now. A file with a second hard link is still reviewed there. Numbers and limits: `docs/evidence/edit-review-rate.md`.

## 0.2.93

The most serious bugs fixed so far are now covered by property tests: each checks one rule against many generated cases instead of one example. Writing them turned up 40 more bugs, all fixed here. What each property covers, and how it was seen to fail: `docs/research/2026-12-22-property-tests/`.

Accounts and limits:

- A start now checks the `/usage` reading of every Claude subscription seat, not only the primary's, so a seat whose week is used up takes no more jobs. The seats are read in parallel: 7.4 to 10.1 s for three seats, 9.1 to 11.0 s for one, at most once in 3 minutes.
- A rate-limit event without a figure no longer erases the stored one, which made a full account look free.
- `retry after 2 days` was read as 2 seconds. Durations with days or several parts now count in full, and a second limit answer never opens a cooling account early.

Jobs and messages:

- Half an emoji in a worker's text no longer ends its job as an error or blocks a message; a `?` takes its place in the job record.
- A Codex run whose failure arrives as plain text no longer counts as a success.
- Resuming an old job with a damaged link goes to the newest job of the conversation, instead of running two turns on it at once. Other damaged job files no longer crash a resume.
- A cut-short or malformed line in a job's message log no longer loses or blocks the messages after it.

Review gate:

- The gate judges a command by what it runs. Quoted words, typographic quotes, wrappers such as `bash -c`, blocks and other spellings of a path no longer get a milder verdict.
- More secrets are masked in the gate's log: quoted flag values, escaped JSON and any `Authorization` scheme.
- A linked folder under `.claude` no longer sends every edit to the reviewer.
- None of 12,005 recorded calls gets another verdict than before (file edits not included).

Setup, account sync and MCP servers:

- An interrupted account sync no longer loses the last copy of a shared folder, leaves half a folder behind or replaces a link you pointed elsewhere. Shared entries are no longer removed and added again on every sync.
- MCP servers you rejected in a project's settings or turned off in a plugin are no longer shared with workers. A server that would put a secret on a Codex worker's command line (`-e SERVICE_TOKEN=...`, `https://token@host`, a secret variable in the url) is left out, with a warning.
- Folder names with `$` or `%` survive a save of `config.toml`, and a Codex `config.toml` with a byte order mark is read.
- Installing and removing csa's block in an instruction file no longer adds blank lines.
- One malformed frame no longer stops the MCP server.
- Text piped to csa on Windows (`csa message JOB -`) and hook events keep their accents and emoji.

## 0.2.92

- The Usage pane and `csa usage` show every Claude seat's 5-hour and weekly figures again. Claude Code 2.1.354 prints parts such as `day 5 of 7` between a figure and its reset, and csa dropped each window written that way, so a nearly full seat could look like one with room. Unknown parts are now skipped, and a window csa can't read marks the check as failed instead of disappearing. Proof: `tests/test_props_usage_text.py` fails on 0.2.91.
- Antigravity quota checks no longer fail at random. `agy usage` takes about 5 s with agy 1.6.1, right at csa's old 5 s limit; it now gets 14 s and the version check 6 s. A failed check names its own cause instead of always blaming an old agy version.
- When two Claude seats have the same plan, the Usage pane shows the second one by its account name instead of a plan name both share.

## 0.2.91

- Claude Opus 5.6 and Sonnet 5.6 jobs now show a cost. csa had no price for the two models, so `csa jobs`, `csa usage` and the Agents pane left their cost out. Rates are from Anthropic's pricing page (2026-12-21): $4 / $20 per million input / output tokens for Opus 5.6 and $2 / $10 for Sonnet 5.6, the same as the 5.5 models. Proof: `test_opus_and_sonnet_5_6_jobs_have_a_cost` in `tests/test_json_feeds.py` fails without the new prices. The [delegation rules](docs/delegation.md) examples now name Opus 5.6.

## 0.2.90

- New `queue_minutes` per runtime (default 15): how long a new job waits for a free job slot before it ends as `no_account`. Continuations still wait at least 45 minutes. With a single account, the final message now says the job slot stayed taken by other jobs, instead of suggesting another account that doesn't exist. On 2026-12-17 and 12-18, 26 OpenCode jobs waited 15 minutes behind OpenCode's one slot and never started. Replaying them: with one slot, a 60-minute wait would have started 11 of the 26; with three slots, a 60-minute wait starts all 26 (median wait 2 minutes). Proof: `docs/research/2026-12-18-free-quota-queue/README.md`.
- A free-tier limit that the `on_limit` command could not fix now cools down only until the known reset time, without letting a job through early to check. Together with a model pool for the free models ([OpenCode](docs/opencode.md#free-model-limits-and-data-terms)), csa refuses free-model starts and continuations at once once every network exit is used up. On 2026-12-18 two "resume" messages after that point each started a job that failed 6 seconds later; with the pool both are refused before they start.

## 0.2.89

- An OpenCode job that had a web search question cancelled earlier now resumes when it later loses the connection or hits a limit. `opencode run` (2.4.2 and 2.5.1) reports only its first failure, so the cancelled question hid the real error and the job ended. csa now reads the error OpenCode was retrying. If there is none, it resumes the conversation, because a new process reports the real error.
- Re-judging the recorded jobs (2026-12-10 to 12-16): 3 more of them now resume, 5 stay errors, and no success changes. Proof: `docs/research/2026-12-16-error-resume/README.md`.

## 0.2.88

- OpenCode jobs that lose the connection, time out at the provider or hit a provider server error now resume the same conversation, on the capacity-retry schedule (30, 60 and 120 s). Before, they ended as `error` at once. New `on_limit_for_errors = true` also runs the `on_limit` command first in these cases and after capacity errors (off by default), so a network exit can be switched while the job is stopped anyway; if the command fails, the timed retries follow. The command gets `CSA_LIMIT_KIND` (`usage_limit` or `error`), and each resume is listed in the job's warnings with the original error. A missing model, a failed login or a sandbox problem still ends the job at once.
- An OpenCode job whose answer was complete is no longer reported as `error` when OpenCode then cancels a question nobody can answer ("Cancelled a request for input this run cannot answer: Web Search"). It ends as `success` with that note in its message.
- Re-judging 1,595 recorded OpenCode jobs (2026-12-10 to 12-16): of 574 errors, 478 were finished answers and now count as `success`, 89 were connection losses that now resume, and 7 stay errors; all 1,021 successes stay successes. Proof: `docs/research/2026-12-16-error-resume/README.md`.

## 0.2.87

- agy's self-update can no longer leave the PC without agy.exe. agy renames agy.exe to `agy.EXE.<time>.old` and then has a background copy of itself (`--bg-updater`) write the new one. csa ends each worker by killing every process it started, so a short agy job cut the updater off between those steps. On 2026-12-12 that left only the `.old` copy, and every Neon, Hydrogen and Opus-via-agy job failed at start until agy was restored by hand. On Windows a finished job now waits for agy's updater (up to 5 minutes) before stopping its processes, and if an update was cut off anyway, csa puts agy.exe back from the newest `.old` copy before the next job. With a fake agy that updates during a 0.5 s job: before, agy.exe was missing after 3 of 3 jobs; after, the update finished in 3 of 3 (the job closed about 1.8 s later), and with the updater still cut off csa restored agy.exe in 3 of 3. Proof: `docs/research/2026-12-13-agy-update-survives/README.md`.

## 0.2.86

- New `proxy` and `on_limit` settings, on a runtime section or per account ([configuration](docs/configuration.md#proxy-and-usage-limit-hooks)). `proxy` sets `HTTP_PROXY`/`HTTPS_PROXY` and their lowercase forms for workers, and adds `localhost`, `127.0.0.1` and `::1` to `NO_PROXY`. `on_limit` is a command csa runs, without a shell, when a job hits a usage limit, with `CSA_LIMIT_*` variables describing the limit. If it exits 0 within `on_limit_timeout` (default 120 s), csa clears the account's cooldown and continues the same job and conversation on the same account, up to `on_limit_retries` times per job (default 3). Jobs limited together on one account share one run. A nonzero exit or a timeout ends the job as before. With a fake worker that stays limited until the hook runs, a job used to end at `usage_limit` after 1 attempt; now it succeeds after 2 attempts and 1 hook run (`docs/evidence/on-limit-measurement.md`).

## 0.2.85

- `csa jobs` and `subagent_list` list only the calling session's jobs and their helpers, so a session never has to read other sessions' task names to find its own. Each top-level job records an owner: the desktop app's session id, which survives app restarts, rewinds and compactions (Claude Code's own session id changes on each of those), else Claude Code's session id, else Codex's thread id. `--all-sessions` (`all_sessions: true`) lists every session's jobs; workers still see their own helpers. Jobs started before this release match only on Claude Code's current session id, so older ones show up under `--all-sessions`. With 50 sessions of 10 jobs each, `csa jobs` went from 500 rows (35 KB, 15-17 s) to the session's 10 (0.8 KB, 0.25-0.7 s), and `subagent_list` from 100 rows with none of the session's jobs to exactly its 10. Proof: `docs/research/2026-12-12-own-jobs/README.md`.

## 0.2.84

- A stopped job can continue on another account and keep its conversation: `csa message <job> --account NAME "<text>"`, `csa resume <job> --account NAME`, or `account` on `subagent_message` and `subagent_resume`. A running job is paused first, as with `--access` and `--cwd`. Claude Code and Antigravity copy the session to the named account; Codex and OpenCode can't move a session, so the job stays on its own account and the reply says so. Before, a job started on an explicit-only account (the CLI seat, for example) could only continue there, and naming another account was refused, so the caller started a fresh job and lost the context. Continuing onto your own session's account is now allowed too (a fresh start there is still refused). The refusal text points to the new option. On a usage limit with failover on, a continuation that named its account may also move to another enabled worker account, never an explicit-only one or your own. With failover off, the job's final message names `csa message <job> --account <name>`. Before → after with fakes: `Resuming explicit-only account 'explicit1' requires account='explicit1'` and `csa message --account` exit 2 → the continuation runs on the named account, with all 65,536 transcript bytes carried over. Proof: `docs/research/2026-12-12-resume-other-account/README.md`.
- Job starts no longer write the session index while holding the admission lock. 0.2.83 put that write inside it, so every start held the lock longer as the index grew, and a Windows CI job timed out in `test_caps_exact_under_concurrency`. With a 5,000-entry index, the median lock hold per start went from 91-108 ms to 42-68 ms. Proof: `docs/research/2026-12-12-pane-session-reads/README.md` (follow-up section).

## 0.2.83

- The status band shows running csa jobs without opening the Agents pane. Its background polling only started on a session start or attach, so after a plugin reload, or when the start came before the desktop surface was ready, nothing polled until a click opened the pane. Polling now also starts on the band's first draw, and once only. A job this session starts or continues (`csa run`, `message`, `start` or `resume` in Bash, or the subagent tools) is picked up about 2 s after the call instead of at the next poll. A slow or failed read no longer shows "No subagents running": the band keeps the last count and says "Updating…". The jobs list gets 15 s instead of 5 s, and a failing read is retried at least every 30 s instead of backing off to 5 minutes. Proof: pane tests in `tests/csa-band.test.ts`, including a pickup after a simulated reload with the pane closed.
- `csa jobs --session` reads only that session's job folders. A small index (`state/session-jobs.json`) records each job's session, parent and continuation when it is created and is rebuilt in one scan when it is missing or out of date. Output is unchanged (2,364 rows, same bytes); on 5,002 job folders the in-process read went from 1.07 s to 0.48 s and the warm command from 2.4 s to 1.75 s. Proof: `docs/research/2026-12-12-pane-session-reads/README.md`.

## 0.2.82

- Codex sessions you open yourself now load your Claude Code context at startup, on resume and again after every compaction. Before, csa's shared-context block only named the files, so Codex had to read them itself: in one real session that read was cut off before the notes index, and after compaction nothing brought the files back. Setup now adds a `SessionStart` hook to `~/.codex/hooks.json` that loads your Claude instruction files (following `@` imports that Codex doesn't load itself) and the `MEMORY.md` index of the project and of each parent folder that has notes. It also links your Claude skills into `~/.codex/skills`, so Codex lists them itself. Approve the hook once with `/hooks` in Codex. The block, now version 3, asks Codex and Antigravity to read the files again after every compaction. The hook prints 5.3K to 10.6K tokens in about 0.3 s for four real folders; live with Luna in this repo, a question only a note answers went from unanswered (block only) to answered correctly in 2 of 2 runs, and again after two forced compactions. Full suite: 1,811 tests passed (8 skipped). [Setup](docs/codex.md#claude-code-context-in-your-own-sessions) · [Measurements](docs/evidence/codex-context-hook.md)

## 0.2.81

- Codex jobs on `gpt-6.3-astra` now get a cost estimate at OpenAI's standard rate ($8 in, $0.40 cached, $40 out per 1M tokens; pricing page checked 2026-12-12). Before, they showed no cost because the rate table didn't know the model. The README, docs and example skills use Astra 6.3 instead of Sol 6.2 in their examples. Proof: `test_job_cost_for_subscriptions_deepseek_and_missing_usage` in `tests/test_json_feeds.py` (an Astra 6.3 job priced at $0.00764 for its fixture tokens; without the rate its cost kind is `none`).

## 0.2.80

- A worker that ends its turn while helper jobs it started are still running no longer ends its own job with them. The runner resumes the same job and conversation in place (at most `auto_continue_max_turns` times, default 20; counter kept in the job status) with a fixed message naming the still-running helpers and telling the worker to wait with `subagent_wait` and carry on until its task is done. Each continue is a `csa.auto_continue` event and shows in `csa peek`. Automatic continues are separate from follow-up turns, never happen with an open question to the parent, and never continue past a job's timeout: a timed-out job's result instead notes the helpers still running, which keep running after it ends. Per runtime: `auto_continue_with_helpers = false` turns it off. See `docs/configuration.md`. Proof: `docs/research/2026-12-11-auto-continue/README.md`. Measured with a scripted fake orchestrator that ends its turn after starting a slow fake helper: with this off the job ended after 1 turn while the helper still ran; with it on the job was auto-continued 2 times and ended only after the helper finished (same script, `measure_auto_continue.py` there).

## 0.2.79

- The status pane's Agents list no longer loses jobs that are still running. `csa jobs --json --all` used to stop after the 20 newest jobs, finished ones included, so a long-running job dropped out once 20 newer jobs had started. The limit now counts finished jobs only: every queued, running or waiting job is always listed, and older finished jobs cost one small status read each. With 21 active jobs the warm read went from 0.71 s (20 rows, the running job missing) to 0.82-0.93 s (46 rows, all active jobs). `--limit N` without `--all` also lists every active job now. Proof: `docs/research/2026-12-11-jobs-list-active/README.md`.

## 0.2.78

- Starting many jobs at once no longer fails part of them with `TimeoutError: timed out waiting for lock admission.lock`. A start now waits for the admission lock as long as other starts keep taking and releasing it, and gives up only when one holder keeps it for 30 s; the error then names that holder's pid. Counting and starting stay under the same lock, so job and pool caps are unchanged. With 16 parallel starts that each hold the lock for 3 s, 10 succeeded and 6 timed out before; all 16 succeed now. Proof: `docs/research/2026-12-10-admission-lock-queue/README.md`.

## 0.2.77

- Accounts can now say what they are, so csa no longer gives particular account names special treatment. `kind` is `subscription`, `api` or `openrouter`; when it is unset, csa reads it from the account's `settings.json` (an OpenRouter base URL means `openrouter`, any other base URL, API key, auth token or `apiKeyHelper` means `api`). `kind` decides caller matching, the `/usage` check, job cost kinds and OpenRouter prices. `label` sets the name the status pane shows, and `section` files an OpenRouter key's spend under its own pane heading. See `docs/configuration.md`, "Account kind, label and pane section". Proof: `docs/research/2026-12-10-account-kinds/README.md`.
- The default review chain is now Haiku, then Luna on the primary Codex account. It used to include a second Codex account by name. If you relied on that, add a `[review]` chain to your config.
- Docs, tests and research notes no longer hold the maintainer's paths, host name, private project names or spend totals, and 55 status pane screenshots that showed them were removed. `docs/research/REDACTIONS.md` lists the replacements; measurements and conclusions are unchanged.
- README: says what csa is for and how it compares with multi-agent apps.

## 0.2.76

- Relay-start modes removed: `csa run --relay` / `--relay-file`, `csa relay-path`, the `--window` follow mode, the `[relay] worker_text` setting and the plugin's `relay-write` hook are gone, and `csa follow` streams every event again. Proof: `docs/research/2026-12-10-remove-relay-start/README.md`.
- Review gate round-3 fixes (branch `gate-fix3`, base 0.2.75 + issue-2 gate branch; proof: `docs/research/2026-12-09-issue2-gate-sbx-agy/README.md` round-3 section, verdicts in `verdicts.md` there): abbreviated `git`/`rg` long options (e.g. `git grep --open-files-in-pag=<cmd>`) and short bundles (`git grep -iO<cmd>`, `git log --ext-diff`) no longer auto-approve as sure search/read arguments, and path-qualified programs (`./rg`, `C:/tools/rg`) get no sure lowering; hardlink candidates now derive from the gate's protected-path definitions (incl. `.git/config.worktree`, `~/.claude.json`, `~/.config/git/config`, `~/.gemini/settings.json`, workspace `.vscode`/`.husky`/`.devcontainer`/`.opencode`), with walk truncation failing toward review; log redaction covers `podman login -p` in all positions, `setx` value-flag forms, and all-digit passwords of any `mysql*`/`mariadb*` program; nested command dicts and the scan depth cutoff deny on known-dangerous content instead of routing to the reviewer; reviewer descendant-kill no longer reports success when pid enumeration was truncated by a cap.
- Agents/Usage/Cost panes: pressing a band button now returns to the main conversation (`$.ui.view({})`) before opening the pane, so the pane switches into view even while the app's Background tasks pane is shown (previously `focus: true` alone could be refused and the pane opened underneath). A denied or failed return still opens the pane. Proof: `docs/research/2026-12-10-perf-pane/README.md`.
- Panes: opening a pane no longer waits for a data refresh (the pane draws from cached atoms first and the refresh runs after the draw), and an unchanged jobs poll no longer redraws the pane. Proof: `docs/research/2026-12-10-perf-pane/README.md`.
- Panes: the job-detail live feed backs off from every 2.5 s to every 10 s while nothing new arrives (reset on new items), and a failing jobs poll backs off exponentially to at most one try per 5 min (reset on success), keeping the last data on screen. Proof: `docs/research/2026-12-10-perf-pane/README.md`.
- Panes: the Usage pane's git read caches `git rev-parse` per working directory (spawned once per directory instead of every 30 s); `git status` freshness is unchanged. Proof: `docs/research/2026-12-10-perf-pane/README.md`.
- `subagent_wait` (`tools.wait_any`) and `ask_parent`'s reply wait (`messages.wait_for_reply`) now back off like `jobs.wait_for` (1s doubling to a 2s cap, reset on any change, never overshooting the deadline; worst-case added latency 2.0s), halving idle wakeups from 1.0/s to 0.5/s steady state (fake-clock traces in `tests/test_perf_poll_probes.py`: idle sleeps in 7s 7→4). Runtime version/auth probes (`account_report`, doctor) are cached per process for 60s via one shared helper in `runtimes/base.py` (keyed on binary, env fingerprint and account; failures are never cached, so an install or login mid-process is seen on the next call): measured locally with a counting fake binary (n=5, 3 version+auth rounds median wall 0.517s→0.171s, spawns per round 2→⅔, i.e. 1 per probe per TTL instead of per call).
- Cheaper live-feed polls: the `peek --since` cursor now carries a snapshot of the cost accumulator, so a poll advances the job's cost from the new events only instead of re-reading the whole `events.jsonl` whenever a cost event landed (same cost values; version 1 cursors from an older csa recount once and upgrade). Measured locally over a seeded 20,021-event (3.3 MB) log, 5 reps, median/worst wall 22.64/30.76 ms -> 5.39/10.96 ms and bytes read from the log per poll 3,333,965 -> 348 (golden + byte-count tests in `tests/test_perf_livefeed.py`). No quota spend (fakes/local timing only).
- MCP server cold start is leaner: importing the tools layer no longer loads accounts, jobs, limits, messages, plans, quota, spend, usage_view, config, hosts or the runtime adapters up front (each loads on first use), the retention cleanup runs on a background thread instead of before the first response, and requests run on a fixed pool of 8 workers instead of a thread each. Measured on the test PC (n=5, `python -m cli_subagents mcp` spawn → initialize): median 0.388 s → 0.266 s, worst 0.395 s → 0.312 s; `-X importtime` cumulative for `cli_subagents.tools` 185.5 ms → ~19 ms, for the `mcp_server` entry 259.5 ms → ~115 ms. Tool schemas and results are unchanged; if the process exits before the cleanup thread runs, the next startup does it.
- Idle polling in `csa follow`, `csa watch` and `subagent_wait`'s backing wait now backs off instead of ticking at a fixed rate: the sleep doubles while nothing changes (follow 0.5s→2s cap, watch 2s→5s cap, `jobs.wait_for` 1s→2s cap) and drops straight back to the base interval on any change (new events, fresh worker news, or any status field other than `updated_at`), and a sleep never overshoots its deadline. Worst-case added detection latency is the cap: follow 2.0s, watch 5.0s, wait 2.0s (fake-clock tests in `tests/test_poll_backoff.py`). Measured locally over a simulated idle 20s on a fake job (counting sleeps/read_status calls, no quota spend): sleeps per 20s follow 40→12 (steady state 2.0/s→0.5/s), watch 10→5 (0.5/s→0.2/s), wait_for 20→11 (1.0/s→0.5/s); a flip at t=20s was picked up at 21.5s (follow), 21.0s (watch) and 21.0s (wait_for). `tools.wait_any` and `messages.wait_for_reply` got the same backoff in a follow-up change above.
- Bounded the read-path job scans: `list_jobs` now reads each `status.json` once for ordering, `continued_by` and the listed entries (specs are read once, only for listed jobs) instead of re-reading status and spec per listed job; `peek` snapshot reuses its loaded status for the continuation chain, and finished feed rows for runtimes without cost events no longer stream the whole log. Outputs are unchanged (golden + read-count tests in `tests/test_perf_readpath.py`). Measured locally in-process on 22 seeded jobs, 5 reps, median: `list_jobs` limit 20: 27.9 ms -> 11.0 ms, status.json opens 83 -> 22, spec.json opens 39 -> 20; limit 5: 35.7 ms -> 4.7 ms, status opens 53 -> 22; snapshot status opens 2 -> 1; the feed's per-row event streaming and the session-mode spec/status scan stay (every row's cost and every session edge are only in those files), and `count_active` was already single-pass. No quota spend (fakes/local timing only).
- Faster review-gate cold start: a per-command hook call the fixed rules settle no longer imports the model reviewer or the install helpers (the decision store loads only when a verdict must be logged or cached; same verdicts). Interleaved before/after on one loaded machine, n=7: median 0.210s → 0.157s, worst 0.294s → 0.214s per cold hook invocation.
- Faster cold start: `csa --version` and `--help` no longer import the config, context, rules and runtime modules just to print the version or usage (warm median wall 0.230s → 0.133s for `--version`, reviewer A/B on the test PC, 2026-12-10; proof: `docs/research/2026-12-10-perf-cli/README.md`).
- Pause and resume a running job: `csa pause <JOB>` (or `subagent_pause`) stops the worker but keeps its conversation; the job reads `paused` and counts against no limit while paused. `csa resume <JOB> [text]` (or `subagent_resume`) continues it as a new job in the same conversation, and also works on a cancelled job. `csa cancel <JOB>` on a paused job cancels it for good. The job feeds show `paused`, and `csa watch` and `csa follow` end with a PAUSED line instead of FAILED.
- Verified and fixed the open core/cli review findings (54 real of 59 checked; proof: `docs/research/2026-12-09-issue2-core-cli/README.md`). Highlights:
  - Job runner: a job cancelled while queued or during prep no longer launches; stdout EOF and busy descendants no longer defeat the timeout; usage-limit cooldowns publish before the lease is released; a failed session transfer now starts the replacement worker with the original task and previous output instead of only the follow-up; never-started phantom sessions are no longer offered as resumable, and legacy records no longer get "nothing ran" advice without evidence; a queued job whose launcher died is marked lost after a 120 s grace.
  - Messages and follow: JSONL records containing U+2028/U+2029/U+0085 no longer vanish; live follow-ups keep their whitespace and full length; delivery is claimed only after the result frame is flushed; sync `csa run` waits for the runner's real deadline (queue included); following from a late offset streams instead of loading the whole log.
  - `jobs --json` and the live feed now carry the real outcome and message (not only the pane word "failed"), read active logs in one streaming pass, and a foreground `csa run` announces a truncated result with the full-result path before claiming delivery.
  - Config and setup: reviewer account/model case is preserved and `agy` reviewer entries can no longer save into an unloadable config; a relative `--home` binds once to the invoking directory; the same folder cannot be registered for two runtimes (primaries included, junction aliases too; a pre-existing colliding config now warns loudly at load instead of refusing to load, so csa accounts can still repair it); `csa launch` gets the batch-argument guard workers have; doctor isolates per-account probe failures and prints host login hints for primary accounts; update verifies the marketplace source before enabling, creates no Claude settings on Codex-only machines, skips the Antigravity plugin while a Windows package reinstall is deferred, shows the full interpreter path in the manual command, and fails when plugin discovery is unknown instead of reporting success.
  - Sync: directory copies are staged and swapped (initial copies too) with the manifest saved after each placement, so a failed or interrupted copy no longer destroys the last usable tree; a failed cleanup keeps its manifest entry for the next retry; a damaged manifest warns and preserves account files.
  - MCP: a cancelled wait no longer consumes or claims the result (including `ask_parent`); an invalid-UTF-8 frame is a parse error, not a server exit. Antigravity workspace MCP servers are shared only from `trustedWorkspaces` projects; servers needing a `headersHelper` are skipped with a warning for Antigravity; Windows env references match case-insensitively.
  - Jobs: `--max-turns 0` is now rejected instead of silently uncapped; a known zero cost is reported as 0.0; same-second jobs list in true creation order. Rule files keep their previous mode on replacement; the POSIX relay inbox is tightened to owner-only; the build backend floor is `setuptools>=77.0.3` with a CI wheel build.
- Antigravity pool cooldowns (e.g. Opus via agy) no longer present as a whole-account limit in `csa usage`, the `Room:` line, or refusal text while Gemini pools still have quota; the Room headline now follows the requested model's group, and stale/failed usage checks are labelled with a sanitized stored error. Proof: `docs/research/2026-12-10-agy-quota-pools/README.md`.
- Verified and fixed the accounts/limits/spend/runtime-adapter review findings (issue 2, acct-rt area): 46 real findings fixed, 2 already fixed upstream, grades re-assessed in `docs/research/2026-12-09-issue2-acct-rt/verdicts.md`; proof and test counts in that folder's `README.md`. Highlights: the refusal `Room:` line now refreshes Claude usage instead of showing days-old figures; queued jobs reserve their weekly start; spend/ceiling refusals no longer fire because of an unrelated account; account effort caps now cover effort encoded in the model (agy `-high` suffixes, OpenCode `#variant`); a corrupt spend ledger no longer blocks uncapped runtimes; disk-quota errors no longer cool down provider accounts; terminal auth failures are no longer misread as quota limits; final-depth Codex workers can no longer spawn native subagents; disabled or broken optional reviewers no longer block or get used.
- Antigravity reset parsing accepts more wordings ("will reset in 5h", word units, clock times); OpenCode workers receive the env vars their provider config explicitly references.
- Review gates, Windows sandbox and the standalone Antigravity adapter: fix the verified issue-2 findings (48 real of 49 checked; proof: `docs/research/2026-12-09-issue2-gate-sbx-agy/README.md`). Highlights: sandbox recovery records can't quarantine later host changes and PowerShell wrapper exit codes are truthful; per-root enclosing-`.git` grants and host-discovered Programs/NuGet read access; the agy review gate redacts credentials from summaries, rejects duplicate-key reviewer JSON, sends attached risky build options to review, logs fixed denials, coordinates concurrent identical reviews, classifies broad reads before bounded glob expansion, and exempts only per-statement git revision operands from the DOS-name check; the adapter binds approvals to a per-launch identity, locks approval slots, reads requests without following links and capped, executes approved commands in PowerShell (the shell AGY proposed them for), never re-runs a delegation after a PTY capture failure, and validates prompts including the execution contract. AGY-14's per-launch identity reaches AGY-spawned children via the environment only (unverified live; fails closed if stripped).
- Lease (CORE-8): the runner no longer leases an account that admission excluded at the usage ceiling; the ceiling check now runs at lease time in `accounts._acquire` with admission's own computation (explicit override still bypasses). Proof: `docs/research/2026-12-10-open-items/README.md`.
- POSIX `kill_tree` (CORE-18) snapshots descendants via `/proc` before signalling, so `setsid` escapees and reparented children are terminated too; Windows is unchanged. A daemon whose ancestors all exited before the call stays undiscoverable (documented).
- `csa usage` plan label for Claude seats follows the current login: team/enterprise organization markers (`organizationType`/`seatTier`) and a known `subscriptionType` now outrank a stale personal `userRateLimitTier`, so a Team seat no longer shows as `max-5x`.
- Antigravity adapter (AGY-14 residual): subprocess tests now prove the per-launch runtime identity reaches the hook and broker through environment inheritance and that a stripped environment fails closed (approval denied, unconsumed). The real-agy hop remains unverified live.
- Every Claude subscription seat now gets its real plan figures, not only the CLI seat: `csa usage` reads `/usage` (Haiku 5.5 at low effort, 15 s, the same caching and 30-minute model-turn back-off) for each account signed in to claude.ai, and the Agents pane shows those seats in the Claude section under the CLI seat with the same checked/expired/refresh-failed notes. API-key and OpenRouter accounts (any account with its own base URL or key) are skipped and keep their rate-limit-event figures. Proof: `docs/research/2026-12-10-pro-usage-row/README.md`.
- A usage refresh reads every subscription seat in parallel behind one shared version probe, so its slowest part is the slowest seat (15 s timeout) instead of the seats one after another (30 s): the pane's 22 s refresh budget now covers a cold refresh. Spend ledger reads and the active-job count run with the provider reads instead of trailing them. Proof: `docs/research/2026-12-10-usage-speed/README.md`.

## 0.2.75

- A Claude seat signed in to the calling session's own account is now always refused, with a message naming the account, and `--allow-same-account` can no longer start a job there: the same account is never a second seat. csa now reads the desktop app session's account from the variables the app sets (`CLAUDE_CODE_ACCOUNT_UUID`, `CLAUDE_CODE_ORGANIZATION_UUID`) instead of `~/.claude.json`, which holds the CLI seat's own login, and a seat is the account and organization together, so one person's Team seat and personal Pro plan count as two seats.
- The CLI seat's usage check (`claude -p /usage`) is pinned to Haiku 5.5 at low effort, gets 15 s instead of 7 s, and waits 30 minutes after any reply that came from a model instead of from Claude Code itself (even on a forced refresh). Before, a failing check could send `/usage` to the default model (Fable) about once a minute. Proof: `docs/research/2026-12-10-cli-seat-identity/README.md`.

## 0.2.74

- Antigravity jobs in a git worktree no longer end when the model reads the worktree's `.git` file: the settings csa generates now allow `read_file` for exactly the `.git` entry of the job's folder and its added folders (nothing else; secrets stay with the review gate). A folder whose path contains parentheses gets no such rule — agy's rule syntax cannot express it.

## 0.2.73

- OpenCode: sandboxed jobs can run shell commands again. OpenCode 2.4 checks a command's folder after csa's shell hook, and the hook had left approved commands parked in the job folder, so every command was refused in headless runs.

## 0.2.72

- New live feed: `csa peek <job> --json --since <cursor>` returns only what is new since the last read: the worker's thinking, messages, steps, notes and questions, with state, heartbeat, step count and cost. It reads from the cursor's byte offset, so a poll costs about 1 ms of work at any log size (the full snapshot: 57 ms at 5,000 events, 190 ms at 20,000). Shape: `docs/live-feed.md`. Plain `peek --json` is unchanged. Proof: `docs/research/2026-12-08-live-view/README.md`.
- Claude jobs on Anthropic accounts ask Claude Code for thinking summaries (`showThinkingSummaries`), which the API leaves empty on Claude 5 models by default (387 of 401 Opus 5.5 blocks were empty). Billing is the same. A `false` you set stays. Not yet checked on a real Opus job.
- The Agents pane shows a running job's live feed in its details, newest first, with thinking set apart from steps, read every 2.5 s while the details are open. A job this session started sends a notification when it ends.
- The viewer relay agents are retired: the four `cli-subagents-*` agents, their Codex roles and their Antigravity copies are gone, and `csa setup`/`update` remove the installed ones (a copy you edited is backed up first; a link is left with a note). `csa follow --view` is gone. Skills and docs no longer tell managers to start a viewer.

## 0.2.71

- `csa message JOB --access read|edit|full --cwd PATH --add-dir PATH` (and `access`, `cwd`, `add_dirs` on `subagent_message`) continue a job with other access, folder or extra folders, up or down. A running job is paused first (cancelled with its conversation kept), then continued; the worker gets one line saying what changed. Same checks as a new job: a helper stays within its parent's access and folders, the folder must exist. OpenCode and Antigravity jobs keep their folder. Before, a continuation always kept the old job's access and folder. Codex continuations now pass `-C` (and, for edit, the writable roots) so a resumed thread works in the job's folder instead of the one it was saved with. Proof: `docs/research/2026-12-08-continue-access/README.md`.

## 0.2.70

- `csa usage` (text) no longer crashes with a NameError on a Claude account whose figures come from `claude /usage`.
- After a restart, the `SessionStart` hook (now also on `startup`) lists this session's running jobs with the `csa watch <job>` command to re-attach each watcher, so the agent does it without being asked.
- Faster start for the read commands (`jobs --json`, `peek`, `status`, `result`, `usage --json --cached`, `--version`): they no longer import setup, OpenRouter, the runtime adapters or `urllib`. Median `jobs --json --all` and `peek --json` on the test PC: see `docs/research/2026-12-08-csa-startup/README.md`.

## 0.2.69

- The Agents pane no longer empties when a `csa jobs` read is slow. A timed-out read used to switch the pane to the running-only feed for the rest of the session, so finished jobs vanished and the pane said "No agents or jobs". Now only a csa that rejects `--session` turns the filter off, and a failed read keeps the last list with "Updating…". Job details and the git line keep what they showed the same way. Proof: `docs/research/2026-12-08-pane-status/README.md`.
- Finished cards colour their status: done in green, failed and "hit usage limit" in red, cancelled in blue. The Finished line counts each kind in the same colours.
- The status band draws as soon as a chat opens. The session hooks no longer wait on `csa` before they return.
- Job details open at once for finished jobs. Their peek is kept, and unfolding Finished reads the first three in the background. With the Agents pane on All, this session's list is read once a minute instead of every 10 seconds: 71 `csa` starts per 10 minutes instead of 121.
- The band counts a subagent that is waiting between turns, for example on a long command or a timer, so the count no longer drops and comes back.
- A viewer relay for a job from another session shows that job's model and effort, not the relay's own Haiku, and counts in the band.
- Band buttons ask for focus when they open a pane, so the pane can come up over the app's Background tasks panel.
- Fix portable test fixtures for setup, sandboxing, and reviewer commands, and remove the test suite's dependency on a local OpenCode install.
- Fix a timing flake in the worker MCP server test: a slow runner could end `serve()` before the `subagent_wait` reply.

## 0.2.68

- The Agents pane folds a continued job into one card with the chain's duration and cost. The card opens the newest run.
- Antigravity job cards show effort encoded in the model ID, including Opus and Neon.

## 0.2.67

- Managed context and delegation-rule changes preserve hard links to account homes.
- Antigravity setup and update install the local plugin and register the MCP server with the installed `csa` path. Desktop-only installs work without `agy`.
- Codex loads a compatible hook configuration while Claude Code still loads the desktop status mod and lifecycle hooks.
- A worker's MCP job tools can see and manage only the helpers it started and their descendants. Main sessions still see all jobs.
- Retry short-lived Windows file locks when quarantining newly created protected paths.
- Stabilize Windows live-event, shell relay, and sandbox rename tests. Test fixtures also keep Claude transcript paths short and reap detached runners before cleanup.
- The Desktop status band reads calmer: percentages are smaller and lead by weight, labels and details drop to plain dimmed text, and every row shares one column grid, so token counts, reset times and the Week meter line up. Tracks are a little thicker and the band sits centred in its card. Proof: `docs/research/2026-12-08-band-final/README.md`.
- The Agents pane shows each job as a card, like the app's own task list. A card opens with the model and effort in the band's amber, then the title, where the job runs, and a live line with a status dot. Ages and outcomes share one right column. Finished folds into one line that counts failures and opens ten rows at a time.
- A press anywhere on a card's text opens it, and the pane shows the job at once while its details load. The press no longer waits for `csa peek`, and pressing again no longer restarts the wait.
- Switching to All shows the list at once. The pane reads every session's jobs in the background when it opens, and a read of the session's own jobs no longer holds the All read back until the next poll.
- The job detail puts the model and state under the title and shows each tool call's name ahead of its command, cut at the line's end.
- Proof: `docs/research/2026-12-08-agents-pane/README.md`.
- Close the OpenCode session database after reading model identity so the lookup releases the Windows file handle.

## 0.2.66

- The Desktop status band keeps all three rows present while usage loads, gives labels and percentages more room, grows the meter tracks with the window, and highlights the active subagent count.

## 0.2.65

- The Usage pane checks the Claude CLI seat directly and shows when it was checked, with a separate Fable weekly figure when available.
- Usage puts Claude, Codex Main, Gemini Neon and DeepSeek first. It shows the OpenRouter key’s monthly spend above its weekly soft cap and moves the remaining pools into muted sections.
- Refresh requests fresh usage, shows progress while it runs, and reports a failed read without clearing the previous figures.

## 0.2.64

- The Desktop status band groups context and session totals, plan usage, and activity on three rows across the prompt width. The three meters use equal tracks. The 5-hour and weekly bars fill as usage rises, and the Usage pane shows the same percent-used figures.
- Click the session total to open Spend beside the chat. It lists amounts by model and cost type, including completed csa jobs and their helpers.
- Agents keeps a continued job's original task title. Click the title to open its details or the viewer transcript. Heartbeats describe csa actions in plain language.

## 0.2.63

- `csa usage --json` shows account labels, known plans, expired quota windows and spend cap status. `--cached` reads the last saved snapshot across sessions.
- Antigravity quota refreshes keep the last successful observation when a probe fails and retry that account after one minute.
- `csa jobs --json --session ID` filters to a host session and its helpers. The feed includes shorter heartbeats, job outcomes, durations and per-job cost where usage is available.
- The Desktop band fits on one line: context, the last turn's cache hit and duration with idle time against the cache TTL, this app's 5-hour meter, `N subagents running`, a `Usage` button, and session age, prompts and cost on the right. The cost opens a card with one line per model for this chat, its subagents and this session's csa jobs, each marked billed, estimated or no data.
- The Usage pane groups accounts by provider with one row per account (5-hour and weekly side by side, percent left, reset) and puts the window with least left at the top. Spend over its cap shows in red. The pane opens on `csa usage --json --cached` and refreshes in the background every 5 minutes; Refresh shows `Updating…` while it runs.
- The Agents pane shows this session by default, running agents first and finished ones below. Titles drop the `[depth …]` header and heartbeats read as plain text. A press on a native agent opens its transcript. A csa job and its viewer relay show as one row with the job's model, and a press opens the relay's transcript.
- Proof: `docs/research/2026-12-07-panel-v2/README.md` (prior art, where each upstream item went, screenshots from fixture data, tests).

## 0.2.62

- New jobs from a main Claude Code, Codex or Antigravity session skip its own account. Naming that account, or having it as the sole option, points you to the host's native subagent tool. Use `--allow-same-account` or the MCP field `allow_same_account` with the user's own words if they explicitly want csa on that account.
- `csa usage` reports account quota windows and configured spend caps. Use `--json` for the desktop panel.
- Antigravity account selection uses each model group's remaining quota. After a usage-limit error, CSA holds the cooldown until Google's reset when it knows that time.
- `csa jobs --json` lists active jobs with their latest neutral progress and the Claude Code session that started them, when available. `--all` includes recent finished jobs.
- The Claude Code plugin adds a compact Desktop status band with an active subagent count, context and plan meters, and prompt-cache idle time. Open the agent list to view csa heartbeats, tool calls and recent output. The Usage pane shows the app's own limits alongside csa account limits and spend caps.

## 0.2.61

- `max_jobs_by_room` counts only the windows in `usage_ceiling_windows` when that is set. A plan with no 5-hour limit (ChatGPT Pro, for example) can now step its job cap on the weekly window alone, so a full 5-hour figure no longer cuts the cap while the week still has room.

## 0.2.60

- Sessions you open yourself in Codex (app or CLI) or Antigravity (app or `agy`) start with your Claude Code context. `csa setup` adds a short managed block to `CODEX_HOME/AGENTS.md` and `~/.gemini/GEMINI.md` that points at your global `CLAUDE.md` and rules, the `CLAUDE.md` files of the working folder and its parents, your Claude skills and the folder's project notes (with Claude Code's folder-name rule), and maps Claude Code tool names to the app's own. Nothing is copied, and text outside the markers is never changed. `csa context` shows, installs, checks or removes it; `csa setup --no-context` skips it. Job starts and `csa update` rewrite a block of an older version and never add one.
- Antigravity reads your Claude skills folder directly: setup adds one entry to its discovery manifest `~/.gemini/config/skills.json`, leaving out names its own skill folders already have. Codex has no setting for another skills folder, so the block's pointer covers it there.
- The note for a worker in another CLI drops the global files and skill folders when the worker's own global file already has a current block, and keeps the job folder's part. It now also names the instruction files of parent folders (a workspace-level `CLAUDE.md`, for example), which it used to miss, and the folder's Claude Code project notes. OpenCode workers accept those parent files too, each only inside its own folder.
- Proof: `docs/research/2026-12-01-shared-context/README.md` (sources for what each app reads, tests, and a check of the prompt Codex 0.172.0 builds from a block).

## 0.2.59

- Antigravity workers can start helpers of their own, under the same rules as Codex and Claude workers. With `max_depth = 2`, a worker one level below your session gets a `subagents` MCP server in its own temporary home with the job tools (start, wait, peek, message, result and the rest) and a short note on how to use them. Its helpers run one level down with no tools of their own, get at most the worker's access and folders, and count toward every cap, pool and spend cap. Two jobs on one account each get their own entry.
- The review gate lets a job's own `subagents` calls through without a reviewer, as it does for `csa-parent`; other MCP servers are reviewed as before.
- Nothing the Antigravity worker sees names the product: `csa mcp --neutral` rewrites the tool descriptions, errors and hints (`csa peek <job>` becomes `subagent_peek`), and `--host antigravity` caps its waits at 240 seconds as for Codex.
- The server gets your real `HOME` back and drops the SSH variables of an extra account's file login, which agy passes on to its MCP servers. Without that, an Antigravity helper started from a worker on an extra account asked for a login (found by the load test).
- Proof: `docs/research/2026-12-01-agy-helpers/README.md` (unit tests, a load test with six Antigravity parents, and a live Neon job whose free DeepSeek helper counted the files in a folder).

## 0.2.58

- One way to run jobs, the same for every model and tier: the manager runs each job itself, with no relay in between. `csa run --watch` (with `--prompt-file`) starts a job and waits for it as one background command: no model calls, one neutral line every 5 minutes, and an exit with a short summary and the next command when the job finishes, fails, is cancelled or asks a question. `csa watch <job>` does the same for a running job, and `csa message <job> --watch` (with `--text-file`) answers, follows up or continues a stopped job and waits again.
- `csa peek <job>` and the `subagent_peek` MCP tool look at a job without disturbing it: state, whether its runner and worker still run (and the newest job of its chain), current step, last tool calls with short results, files edited, open questions, last message and the event log's path. Peek before you resume: a job whose worker is still alive (an Antigravity worker can outlive a PC or app restart) is no longer resumed; csa says to watch or message it instead.
- The relay agents are now viewers: started with `view=<job>` for jobs at effort high or above, they mirror the worker's progress for the user (`csa follow --view`) and never start, message, answer or cancel a job, take its questions or claim its result. DeepSeek and medium or low jobs get only the heartbeat. Relays used about 46 Haiku requests per hour of DeepSeek work (14,769 over 415 relays since 2026-10-23); the heartbeat uses none. The skill, host notes, `/cli-subagents:delegate`, the rules template and the docs describe the new flow.
- A torn `status.json` (left as blank padding by a PC restart on 2026-12-01) no longer blocks other jobs. Job records are synced to disk before the rename (about 0.6 ms a write), and an unreadable record counts as a lost job once its runner is gone: admission, spend caps, listing and resume skip or rebuild it from `spec.json` and the event log, with a warning, and keep the damaged file as `status.damaged`.
- Proof: `docs/research/2026-12-01-unified-jobs/README.md` (load test with five jobs and nested helpers, live checks, the relay measurement).

## 0.2.57

- Relays of DeepSeek workers no longer get the worker's own words while it runs. A relay that copied DeepSeek's think-aloud text was still refused with `[reasoning_extraction]` after 0.2.45 (job 20261201-144755-13b5ec). csa now writes their MESSAGES block and `[csa] title:` line itself from tool events only: commands with their exit status, files edited and read, searches, test counts read from tool results and the step count, for example "DeepSeek ran the test suite (npm test) (exit 1)." The result is unchanged; the worker's notes for the main session follow it. The new `[relay] worker_text` setting (`"auto"`, `"always"`, `"never"`) extends this to other workers or turns it off.
- Relay progress names the worker model in the third person: other workers' messages come under a line like "Codex (worker) reports:", titles read "Codex: <newest message>", and the relay instructions say the relay reports another model's work and never speaks as the worker. Proof: `docs/research/2026-12-01-relay-neutral-progress/README.md`.

## 0.2.56

- Nested helpers can start in other checkouts of the parent job's repository again: its registered linked worktrees, and its main checkout when the parent runs in a linked worktree. 0.2.54's CORE-2 fix had refused them, which stopped loops that give each Builder its own `git worktree add` folder. csa finds these checkouts by reading git's metadata files (never by running `git`), checks each entry points both ways, and ignores links, missing folders and stale entries. Everything else outside the parent's folders stays refused. Proof: `docs/research/2026-12-01-nested-worktree-roots/README.md`.

## 0.2.55

- Antigravity jobs can share an account up to its configured limits. Each managed worker gets its own MCP config and parent channel.
- If Antigravity account setup times out waiting for its lock, failover tries another available account. A resume carries the conversation over using the existing transfer support.
- A Codex gate reviewer whose account serves the model only through Code Mode no longer fails every review. It runs once more with only the Code Mode host allowed, and any tool item in its output still fails it.
- A Claude gate reviewer that exits with an error now names the reason (for example a usage limit) in the review log.
- agy's `update_steps` (its own task list) passes the gate without a reviewer.
- Antigravity workers find your git name and e-mail. Their temporary home gets a `.gitconfig` that includes your own git config files.

## 0.2.54

Security and reliability fixes from an outside review (issue #2): all 39 critical and high findings outside the review gate, one commit each, with a test that fails before the fix. Proof: `docs/research/2026-11-28-issue-2-fixes/README.md`.

- Windows sandbox (SBX-1 to SBX-13): denial text can no longer become PowerShell syntax; MXC integrity is checked before it runs; workspace git metadata, re-resolved workspaces, account homes and credential stores can no longer widen grants; sandboxed commands keep the project's own tools on PATH.
- Runner and jobs (CORE-1 to CORE-7): the detached runner starts isolated (`python -I`); nested helpers stay inside the parent's folders; orphan cleanup needs a positive process match; continuations go to the newest job in a chain; follow-ups that can't get an account are reported, not lost; private copies keep their permissions; sync checks contents before deleting.
- CLI, setup and MCP sharing (CLI-1 to CLI-10): untrusted project MCP config isn't merged; servers with secrets in arguments or per-tool limits aren't shared; settings and config edits are serialized; setup and doctor report disabled hooks.
- Accounts and spend (ACCT-1, -2, -3, -5): OpenRouter keys go only to the exact OpenRouter origin; spend survives account renames and imports job-level costs; OpenCode model variants match their pools.
- Runtimes (RT-1, -6, -7, -8, -10): read-only Claude workers can't edit; Codex trust settings are kept; OpenCode's database is protected; instruction links are checked; only csa's own MCP tools are auto-approved.

## 0.2.53

- Antigravity can copy a conversation to another account on resume or quota failover. A resume prefers the
  previous account and waits if its slot may free up before the prompt cache expires. The default windows
  are 60 minutes for Gemini and 5 minutes for Opus. Transfers refuse linked paths and preserve newer copies.
  See
  [docs/research/2026-11-28-agy-cross-account-resume](docs/research/2026-11-28-agy-cross-account-resume/README.md).
- Antigravity recognises terminal third-party quota errors in result responses and parses relative resets
  such as `Resets in 147h42m` for cooldowns, including configured model pools.
- A stopped Antigravity job accepts an explicit `model=NAME` in a resume relay. If the copy or resume fails,
  csa retains the original resume point and model.
