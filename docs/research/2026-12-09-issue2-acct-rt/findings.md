# Open issue-2 findings for ACCT, RT (46)

From the seven-reviewer Codex review of CLI Subagents 0.2.49 (commit 2bcca17, 2026-11-28), static review, tests not run. Critical and high findings were fixed in 0.2.52 and 0.2.54; these medium and low ones were never checked. The code has changed a lot since 0.2.49 (now 0.2.72).

### [ ] ACCT-6: A model-encoded effort can exceed the account’s effort cap
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/plans.py:173`, `src/cli_subagents/runner.py:451`, `src/cli_subagents/runtimes/opencode.py:539`, `src/cli_subagents/runtimes/antigravity.py:889`
- Problem: `cap_effort()` inspects only the separate `effort` argument. Both adapters support model selections that already specify an effort.
- Failure scenario: On an OpenCode account capped at `low`, requesting `opencode/deepseek-v4.1-flash-free#max` with no separate effort reaches the adapter as `max`. An Antigravity `-high` model can likewise retain high effort after admission says it lowered the request.
- Suggested fix: Resolve the effective effort before applying the account cap. Lower the variant where supported and refuse incompatible fixed-effort models.

### [ ] ACCT-7: A successful cooldown probe keeps disabling quota checks
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/accounts.py:211`, `src/cli_subagents/limits.py:133`, `src/cli_subagents/quota.py:55`, `src/cli_subagents/accounts.py:80`
- Problem: After `cooldown_probe_at` passes, the probe remains due until the original cooldown ends. A successful attempt and fresh usage observations leave that flag in place.
- Failure scenario: An account successfully probes a three-day cooldown and reports fresh 99% usage. Subsequent admissions treat usage as unknown, ignore the 95% ceiling and select the highest `max_jobs_by_room` step for the remainder of the old cooldown.
- Suggested fix: Complete the matching account or pool probe when it succeeds. Preserve any newer cooldown recorded concurrently.

### [ ] ACCT-8: Unpinned queued jobs do not reserve their weekly starts
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/limits.py:439`, `src/cli_subagents/jobs.py:212`, `src/cli_subagents/quota.py:129`
- Problem: A job queued behind a full slot receives no assigned account. Weekly reservations count only jobs with an account, so subsequent admissions cannot see that commitment.
- Failure scenario: One account has `per_account=1`, `weekly_jobs=2` and one running job. Two more unpinned jobs are both admitted in queue mode against the single remaining weekly start. One later ends with `no_account`.
- Suggested fix: Assign and reserve an eligible account’s weekly start under the admission lock, even when its execution slot is busy.

### [ ] ACCT-9: One depleted account prevents queueing on another account
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/limits.py:209`, `src/cli_subagents/limits.py:426`, `src/cli_subagents/limits.py:439`
- Problem: Admission raises a spend refusal if *any* candidate was spend-blocked and none can start immediately. It loses the distinction between a depleted account and another account that only needs a free slot.
- Failure scenario: Account A has exhausted its budget. Account B has budget and its one execution slot is occupied. An unpinned request in queue mode is refused for A’s spend, although it could wait for B. The same branch ordering affects the OpenRouter soft cap.
- Suggested fix: Keep candidates that pass spend checks eligible for queueing. Issue a spend refusal when spending rules eliminate every otherwise usable candidate.

### [ ] ACCT-10: A full job cap can hide a continuation’s usage refusal
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/limits.py:377`, `src/cli_subagents/limits.py:441`, `src/cli_subagents/limits.py:464`
- Problem: A continuation returns as soon as it has a capacity reason to wait. Its usage-ceiling and cooldown refusal checks come afterward.
- Failure scenario: In refuse mode, an unrelated job fills the global cap and the continuation’s account is at 99% usage. I confirmed the continuation is accepted to wait. When the global slot opens, the runner can start it above the ceiling.
- Suggested fix: Determine whether the continuation has an account that passes its usage and cooldown rules before allowing it to wait for capacity.

### [ ] ACCT-11: An account on pool cooldown can raise the runtime concurrency cap
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/quota.py:52`, `src/cli_subagents/limits.py:223`, `src/cli_subagents/limits.py:328`
- Problem: `room_cap()` excludes account-wide cooldowns but includes an account whose matching model pool is cooling down. Its quota raises the allowance available to other accounts.
- Failure scenario: Account A has 90% remaining and cannot use pool P. Account B has 10% remaining and can use P. With steps `[[75,4],[5,1],[0,0]]`, I confirmed P gets a runtime cap of four although its only eligible account qualifies for one.
- Suggested fix: Exclude accounts with an active cooldown for the requested pool before selecting the best remaining percentage.

### [ ] ACCT-12: Enabling a concurrency cap misses workers already running
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/limits.py:334`, `src/cli_subagents/limits.py:373`, `src/cli_subagents/runner.py:364`
- Problem: Workers create global and runtime execution-slot records only for caps enabled at launch. A newly enabled cap sees an empty set of locks.
- Failure scenario: Start a Claude worker without a global cap. Set global `max_jobs=1`, then submit a Codex job in queue mode. The new runner takes the first global slot and runs alongside Claude.
- Suggested fix: Track global and runtime execution ownership for every worker, or reconcile live workers without slot records when enforcing a newly enabled cap.

### [ ] ACCT-13: Corrupt historical spend data blocks uncapped workers
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/spend.py:125`, `src/cli_subagents/spend.py:290`, `src/cli_subagents/runner.py:409`
- Problem: Every attempt imports spend history before launch, including attempts on runtimes that cannot have a dollar cap. An unrelated historical import error becomes the new job’s `budget` outcome.
- Failure scenario: An old Codex job has truncated `status.json` and a valid Codex `spec.json`. Every subsequent Codex worker stops before launch with a spend-history error.
- Suggested fix: Preserve the damaged history and fail closed for affected capped jobs and cleanup. Allow uncapped execution to proceed while retaining its own accounting record.

### [ ] ACCT-14: Recovery can charge yesterday’s cancelled job to today’s budget
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/spend.py:144`, `src/cli_subagents/spend.py:177`, `src/cli_subagents/jobs.py:467`
- Problem: An existing reservation with no attempt-level `ended_at` skips the fallback to the terminal job’s `finished_at`. Recovery then uses the time someone next reads the ledger.
- Failure scenario: A $10 reservation is force-cancelled before midnight UTC. Its status records the finish time. The first spend query the following day charges the full $10 against the new day.
- Suggested fix: For a terminal job whose owner processes have exited, use its recorded finish time before falling back to recovery time. Keep the conservative charge amount.

### [ ] ACCT-15: Decimal rounding can refuse an account with exactly $1 remaining
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/spend.py:211`, `src/cli_subagents/spend.py:298`, `src/cli_subagents/limits.py:209`
- Problem: Monetary subtraction uses binary floats. Admission compares the result directly with `$1`, and reservation floors it to six decimals.
- Failure scenario: A `$2.30` cap minus `$1.30` spent yields `0.9999999999999998`. The account displays `$1.00` remaining and refuses the attempt.
- Suggested fix: Use decimal arithmetic or fixed-point USD units consistently for balances, admission and reservation.

### [ ] ACCT-16: Changing the default model retroactively consumes another pool’s budget
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/quota.py:24`, `src/cli_subagents/quota.py:107`, `src/cli_subagents/jobs.py:177`
- Problem: Historical pool lookup applies today’s runtime default to saved jobs whose model and pool were both unset.
- Failure scenario: An unpooled Claude job runs with the CLI’s native default. Later, the user sets `default_model="opus"` and adds an Opus pool with one weekly start. The old job consumes that start, and the first actual Opus request is refused.
- Suggested fix: Use the pool or explicit model saved with the job. Preserve a recorded unpooled start when its historical model is unknown.

### [ ] ACCT-17: A partial rate-limit event erases other open windows
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/accounts.py:73`, `src/cli_subagents/accounts.py:80`, `src/cli_subagents/accounts.py:47`
- Problem: A single-window event replaces the entire stored `windows` dictionary.
- Failure scenario: Claude reports `seven_day` at 98%, then reports only `five_hour` at 10%. Both resets are in the future. The second event removes the weekly figure, permitting a start that the 95% ceiling should refuse.
- Suggested fix: Merge single-window updates by window name under the usage lock and preserve the other open windows.

### [ ] ACCT-18: Concurrent limit responses can shorten an active cooldown
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/accounts.py:152`, `src/cli_subagents/accounts.py:172`, `src/cli_subagents/runner.py:275`
- Problem: The lock serializes writes, but each limit response unconditionally replaces the previous deadline and probe time.
- Failure scenario: Two workers on one account hit limits. The first records a weekly cooldown with its first probe in one hour. The second records a 60-second retry. The account becomes eligible after 60 seconds, before the weekly limit’s first permitted probe.
- Suggested fix: Preserve overlapping active limit deadlines per window or scope. Allow a subsequent probe result to replace the particular cooldown it tested.

### [ ] ACCT-19: Codex refresh can select an older usage snapshot from a newer date folder
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/usage_view.py:29`, `src/cli_subagents/usage_view.py:59`, `src/cli_subagents/limits.py:371`
- Problem: Rollouts are ordered by modification time only within each day folder. Refresh stops at the first file with usable figures.
- Failure scenario: A session opened Monday continues Tuesday afternoon and reports 99% usage. A Tuesday-morning session reports 20%. Refresh selects the morning file because its directory date is later, allowing a start against the older figure.
- Suggested fix: Rank candidates across date directories by last observation or modification time before choosing a snapshot.

### [ ] ACCT-20: Codex refresh can give an old snapshot a new timestamp
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/usage_view.py:47`, `src/cli_subagents/usage_view.py:51`, `src/cli_subagents/usage_view.py:55`, `src/cli_subagents/accounts.py:44`
- Problem: Refresh reads the snapshot before sampling the file’s modification time. It also compares against cached account state outside the write lock.
- Failure scenario: Refresh reads 20%, then Codex appends a 99% snapshot before `stat()`. Refresh stores 20% with the new timestamp. I confirmed the next refresh reads 99% and discards it because the timestamps are equal. Overlapping refreshes can also overwrite a newer observation.
- Suggested fix: Bind the timestamp to the observation actually read, retry if the file changes during the read, and compare observation times under the usage lock.

### [ ] ACCT-21: Rotating an OpenRouter key reuses the previous key’s spend
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/openrouter.py:51`, `src/cli_subagents/openrouter.py:54`, `src/cli_subagents/openrouter.py:64`
- Problem: The cache is keyed by account name and consulted before resolving the current key.
- Failure scenario: The cached key has spent $0. The account switches to a key that has already spent $30 against a $20 soft cap. Both admission and execution can use the cached $0 for the remainder of the minute.
- Suggested fix: Resolve the current key first and associate cache entries with a non-secret fingerprint of that key and the applicable UTC week.

### [ ] ACCT-22: An account that never runs the job can permanently lower its effort
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/limits.py:410`, `src/cli_subagents/jobs.py:175`, `src/cli_subagents/runner.py:451`
- Problem: Admission overwrites the requested effort using its predicted account. Execution can lower that value again but cannot recover the original request after selecting a different account.
- Failure scenario: Busy account A caps effort at `low`. Available account B allows `high`. I confirmed that a `high` request provisionally assigned to A runs on B at `low`, even though A never executes it.
- Suggested fix: Persist the original requested effort and derive the effective effort from the account actually leased for each attempt.

### [ ] ACCT-23: A missing launcher PID file makes a live runner invisible to admission
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/limits.py:104`, `src/cli_subagents/jobs.py:224`, `src/cli_subagents/jobs.py:235`, `src/cli_subagents/runner.py:100`
- Problem: `count_active()` requires `runner.pid`, even when `status.json` contains the live runner’s PID and start stamp. The launcher writes the separate PID file after spawning the runner.
- Failure scenario: The launcher exits between spawning the worker’s runner and writing `runner.pid`. The runner continues writing heartbeats. Admission counts zero active jobs and accepts another request that an explicit cap should immediately refuse.
- Suggested fix: Use the validated PID and start stamp from status when available, with the launcher’s PID file as the startup fallback.

### [ ] ACCT-24: Expired usage still changes account selection
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/accounts.py:202`, `src/cli_subagents/accounts.py:426`, `src/cli_subagents/limits.py:141`
- Problem: Admission ignores expired windows when checking eligibility, but ranking still uses their utilization and can give them priority over the session-owner preference.
- Failure scenario: The account holding a Claude conversation has an expired 99% window. Another account has a live 90% window. A continuation selects the other account and initiates a session transfer even though the owner’s window has reset.
- Suggested fix: Use the same time-aware utilization calculation for ranking and admission, passing the same `now` and window selection.

### [ ] ACCT-25: Valid `Retry-After` values fall back to the configured cooldown
- Area: Accounts, limits, spend
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/accounts.py:21`, `src/cli_subagents/accounts.py:86`, `src/cli_subagents/accounts.py:134`
- Problem: The parser accepts numeric durations only, and the caller discards a valid zero delay. HTTP also permits an absolute date.
- Failure scenario: At 12:00 UTC, a `Retry-After` HTTP date naming 12:05 produces a 60-minute default cooldown. I confirmed `Retry-After: 0` produces the same hour-long cooldown.
- Suggested fix: Parse HTTP dates as UTC deadlines and honor zero as an immediately eligible retry.

### [ ] RT-15: A malformed primary Codex config overwrites a valid account config
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/codex.py:618`, `src/cli_subagents/runtimes/codex.py:624`, `src/cli_subagents/runtimes/codex.py:640`
- Problem: When merged TOML fails validation, the adapter writes the unvalidated primary text. A new destination skips validation entirely.
- Failure scenario: A sync runs while the primary config contains an unfinished table header. The adapter replaces a valid account config with malformed TOML. Launch fails, and subsequent syncs can lose account-specific trust settings.
- Suggested fix: Parse the source before merging and validate every candidate replacement. Leave the last valid destination in place on failure.

### [ ] RT-17: Depth-two Codex workers retain native subagent spawning
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/codex.py:668`, `src/cli_subagents/runtimes/codex.py:694`, `src/cli_subagents/agy_review/reviewer.py:232`, `docs/delegation.md:97`
- Problem: At the final delegation depth, the adapter disables CSA’s MCP server but leaves Codex’s native multi-agent features enabled. A native child does not pass through CSA’s job admission or depth counter.
- Failure scenario: A depth-two helper starts with native multi-agent support enabled in its Codex config. It can spawn another helper below the documented final depth.
- Suggested fix: At the final depth, explicitly disable the native multi-agent features as the Codex reviewer already does.

### [ ] RT-19: Extra Antigravity accounts inherit the host’s ADC selector
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/antigravity.py:155`, `src/cli_subagents/runtimes/antigravity.py:438`, `src/cli_subagents/runtimes/base.py:98`, `docs/research/antigravity-multi-account.md:47`
- Problem: The Google environment scrub omits `AGY_ADC_AUTH`, which selects Application Default Credentials.
- Failure scenario: A host exports `AGY_ADC_AUTH=true` and a job selects an extra account with a valid file login. The worker retains the ADC selector and attempts to use ADC, potentially authenticating with machine credentials or failing despite the valid account login.
- Suggested fix: Clear `AGY_ADC_AUTH` alongside the other Google identity selectors for file-backed extra accounts and their reviewers.

### [ ] RT-20: Claude failover can reactivate a project-disabled MCP server
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/claude.py:500`, `src/cli_subagents/runtimes/claude.py:554`, `src/cli_subagents/mcp_translate.py:194`
- Problem: The Claude adapter copies primary user and project-local MCP definitions without applying the selected project’s `disabledMcpServers`. The cross-runtime translator already reads that list.
- Failure scenario: A global MCP server is disabled for one project on the primary account. After failover, the extra account receives an explicit job MCP config containing the server and has no corresponding disable entry.
- Suggested fix: Apply the primary project’s disabled-server set before writing the extra account’s job config.

### [ ] RT-21: Codex reads project configuration that the native CLI would ignore
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/codex.py:139`, `src/cli_subagents/runtimes/codex.py:172`, `src/cli_subagents/runtimes/codex.py:193`, `docs/research/codex-multi-account.md:46`
- Problem: The adapter treats every discovered project `.codex/config.toml` as active. Codex loads this layer only for trusted projects.
- Failure scenario: An explicitly untrusted checkout contains malformed project TOML. The native CLI would ignore it, but CSA aborts before launch. A project-only CSA server alias can also produce an incomplete override for a server absent from Codex’s effective config.
- Suggested fix: Use the effective trust decision when discovering project layers and generate complete overrides for names absent from the active configuration.

### [ ] RT-22: Codex silently drops additional writable directories on resume
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/codex.py:675`, `src/cli_subagents/cli.py:92`, `src/cli_subagents/tools.py:407`
- Problem: The public job paths accept and forward `add_dirs` for continuations. The Codex adapter emits them only for a fresh `exec`.
- Failure scenario: A user resumes an edit job and grants a second checkout that the original session never had. The resumed worker starts successfully but cannot write to the newly authorized checkout.
- Suggested fix: Apply the effective additional writable roots through a configuration override supported by `exec resume`.

### [ ] RT-23: Returning a Claude session to a previous account loses new sidecar files
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/claude.py:412`, `src/cli_subagents/runtimes/claude.py:414`, `src/cli_subagents/runner.py:440`
- Problem: Transfer replaces the main transcript but copies its sidecar directory only if the entire destination directory is absent. An existing or partially copied directory is treated as complete.
- Failure scenario: A session moves from A to B, creates new tool results or subagent transcripts on B, then returns to A. Transfer reports success, but A’s refreshed transcript refers to files that exist only on B.
- Suggested fix: Merge or stage all required sidecar files on every transfer. Report success only after the transcript and sidecars are consistent.

### [ ] RT-24: Antigravity can report a denied task as successfully completed
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/antigravity.py:368`, `src/cli_subagents/runtimes/antigravity.py:371`, `tests/test_agy_gate.py:235`
- Problem: The parser substitutes the last progress text for an empty final response before checking `denied_actions`. A progress update therefore defeats the check for a refused action.
- Failure scenario: The worker says “I will check the files,” then exits zero with `status=SUCCESS`, an empty response, and a denied required action. The parser returns success with that progress sentence as the final answer. I confirmed this in memory.
- Suggested fix: Check the raw terminal response for the denied-action condition first. Retain earlier text as partial output on the error result.

### [ ] RT-25: Claude and Codex can classify a terminal authentication failure as a quota failure
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/claude.py:261`, `src/cli_subagents/runtimes/claude.py:275`, `src/cli_subagents/runtimes/codex.py:508`, `src/cli_subagents/runtimes/codex.py:516`, `src/cli_subagents/runner.py:259`
- Problem: Both parsers search earlier retry diagnostics for quota wording before honoring terminal authentication evidence. Claude also omits the terminal `errors` array from quota and authentication classification.
- Failure scenario: A recoverable rate-limit event precedes a final `401 Unauthorized`. Both parsers returned `usage_limit` in memory, allowing the runner to cool down a healthy quota pool. Conversely, Claude returned a generic error when a genuine terminal quota message appeared only in `errors`.
- Suggested fix: Classify the terminal status and all terminal error fields first. Consult prior retries only when the terminal failure lacks a diagnosis.

### [ ] RT-26: Local disk quota errors put provider accounts on cooldown
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/codex.py:59`, `src/cli_subagents/runtimes/antigravity.py:383`, `src/cli_subagents/runtimes/opencode.py:244`, `src/cli_subagents/runner.py:259`
- Problem: All three parsers treat the word `quota` in process diagnostics as evidence of provider exhaustion.
- Failure scenario: A CLI fails to save its session and writes `could not write the session: disk quota exceeded` to stderr. All three parsers returned `usage_limit` in memory. With failover enabled, CSA can cool down the account and retry against the same full disk.
- Suggested fix: Prefer typed provider errors and provider-specific wording. Classify operating-system storage errors separately.

### [ ] RT-27: Disabled accounts can still be selected as reviewers
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/reviewers.py:48`, `src/cli_subagents/runtimes/reviewers.py:81`, `src/cli_subagents/runtimes/reviewers.py:103`, `src/cli_subagents/config.py:230`
- Problem: Reviewer resolution checks whether an account exists, but never checks `account.enabled`. Doctor and the actual review chain both use that resolution.
- Failure scenario: A user disables an extra account that is named in `[review]`. Ordinary jobs stop selecting it, but doctor still reports its reviewer ready and review requests continue using the account.
- Suggested fix: Reject disabled named accounts in shared reviewer resolution and report the reason through doctor and chain fallback.

### [ ] RT-28: A broken optional reviewer can prevent the worker from launching
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/reviewers.py:155`, `src/cli_subagents/runtimes/antigravity.py:819`, `src/cli_subagents/runner.py:488`
- Problem: Chain construction catches only `Unavailable`. Filesystem errors and lock timeouts while preparing one reviewer escape and discard the entire chain.
- Failure scenario: Claude is a usable first reviewer, but the fallback Antigravity reviewer directory is read-only. Preparing that fallback raises `PermissionError`, and the worker fails before it can use Claude or perform any task.
- Suggested fix: Convert reviewer-specific preparation failures into an unavailable-reviewer result, record the reason, and keep the usable entries.

### [ ] RT-29: OpenCode loses environment credentials explicitly referenced by its provider config
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/opencode.py:285`, `src/cli_subagents/runtimes/base.py:27`, `docs/research/opencode-runtime.md:161`
- Problem: OpenCode reuses the user’s provider config but restores only `OPENCODE_*` variables after the shared environment scrub. Explicit references to variables such as `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` resolve without their values.
- Failure scenario: A native OpenCode provider authenticates using `{env:OPENAI_API_KEY}`, with no stored credential. The same provider launched by CSA receives no key and fails authentication.
- Suggested fix: Support passing explicitly selected provider environment variables to OpenCode while preserving account isolation for other runtimes.

### [ ] RT-31: Codex reviewers receive an unsupported `max` effort value
- Area: Runtime adapters
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/reviewers.py:120`, `src/cli_subagents/runtimes/codex.py:683`, `src/cli_subagents/agy_review/reviewer.py:244`, `src/cli_subagents/config.py:135`
- Problem: Reviewer configuration accepts `max` and forwards it unchanged. The regular Codex adapter already maps `max` to Codex’s supported `xhigh`.
- Failure scenario: A review chain with a sole Codex reviewer configured at `effort="max"` launches it with `model_reasoning_effort="max"`. The reviewer cannot return a verdict, so actions requiring review are denied.
- Suggested fix: Share the Codex effort normalization between workers and reviewers.

### [ ] ACCT-26: Relay copy verification accepts messages with reversed meaning
- Area: Accounts, limits, spend
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/identity.py:261`, `src/cli_subagents/follow.py:819`
- Problem: A 90% character-similarity score acknowledges a block even when the relay changes an operative word.
- Failure scenario: I confirmed that `Do deploy the current version to production until the review is complete.` is accepted as a copy of `Do not deploy the current version to production until the review is complete.` The original message is never re-requested.
- Suggested fix: Require the full normalized block to appear in the relay’s text, allowing the documented quote and whitespace differences.

### [ ] ACCT-27: A later relay block can acknowledge an earlier skipped block
- Area: Accounts, limits, spend
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/identity.py:231`, `src/cli_subagents/follow.py:815`, `src/cli_subagents/follow.py:840`
- Problem: `written_after()` searches backward for the latest tool result containing the block as a substring. Pending entries retain only the body, so an earlier delivery can match a later one.
- Failure scenario: The relay skips `Running tests.` A later block begins with that same line and adds another update. Copying the later block makes verification conclude the earlier delivery was copied too.
- Suggested fix: Store a per-delivery identifier with each pending block and match the exact framed tool result for that delivery.

### [ ] ACCT-28: OpenCode identity ignores the worker’s database override
- Area: Accounts, limits, spend
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/identity.py:126`, `src/cli_subagents/runtimes/opencode.py:289`, `docs/research/opencode-runtime.md:116`
- Problem: The worker inherits `OPENCODE_DB`, while identity lookup always opens the default XDG database.
- Failure scenario: OpenCode writes the worker’s session and model to a database selected by `OPENCODE_DB`. The relay reports that OpenCode did not provide a model because it searched the default database.
- Suggested fix: Resolve the session database using the same environment and path precedence as the worker.

### [ ] ACCT-29: The identity line reports mismatches for correctly honored requests
- Area: Accounts, limits, spend
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/identity.py:369`, `src/cli_subagents/identity.py:375`, `src/cli_subagents/runtimes/codex.py:684`, `src/cli_subagents/runtimes/opencode.py:539`
- Problem: Identity compares the original spelling with the reported model and effort without applying the adapter’s translations.
- Failure scenario: An OpenCode request for `provider/model#max` runs `provider/model` at `max`, yet the relay says it asked for `provider/modelmax`. Codex likewise reports an effort mismatch when it correctly translates `max` to `xhigh`.
- Suggested fix: Compare the adapter-normalized model and effort, while preserving the user’s original spelling for display.

### [ ] ACCT-30: Claude plan detection can select a stale primary-account file
- Area: Accounts, limits, spend
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/plans.py:105`, `src/cli_subagents/runtimes/claude.py:160`, `src/cli_subagents/runtimes/claude.py:366`
- Problem: For the default primary account, detection checks `~/.claude/.claude.json` before `~/.claude.json`. The worker launches without `CLAUDE_CONFIG_DIR` and uses the sibling file.
- Failure scenario: The inner file retains a Max 20x tier while the active sibling file says Pro. `plan="auto"` applies the eight-job Max preset to the two-job Pro account.
- Suggested fix: Share the runtime’s state-file resolution and precedence with plan detection.

### [ ] ACCT-31: Starting a job makes stale Claude usage appear freshly observed
- Area: Accounts, limits, spend
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/accounts.py:48`, `src/cli_subagents/accounts.py:498`, `src/cli_subagents/usage_view.py:66`
- Problem: Claude usage age falls back to `updated`, which is refreshed by leases and cooldown edits as well as by actual observations.
- Failure scenario: A two-hour-old weekly figure initially displays its age. Leasing the account updates `last_used`. Even if the new worker fails before reporting usage, the same figure loses its stale-data label.
- Suggested fix: Record a dedicated usage observation time when window data arrives and use that time for display.

### [ ] ACCT-32: Distinct configured pool names can share execution locks on Windows
- Area: Accounts, limits, spend
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/accounts.py:358`, `src/cli_subagents/config.py:317`, `src/cli_subagents/quota.py:129`
- Problem: Pool names are case-sensitive in configuration and accounting but are used verbatim as directory names on a normally case-insensitive Windows filesystem.
- Failure scenario: Separate pools named `Fast` and `fast` each have `total=1` and match different models. Admission sees independent pools. An active job in either pool locks the other pool’s only execution slot.
- Suggested fix: Encode pool identities into filesystem-safe, case-distinct lock keys, or reject names that collide on the target filesystem.

### [ ] ACCT-33: Follow-up attempts extend a job’s rolling weekly charge
- Area: Accounts, limits, spend
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/quota.py:112`, `src/cli_subagents/quota.py:118`, `docs/configuration.md:319`
- Problem: Attempts are filtered to the seven-day window before they are deduplicated. A later follow-up can keep a job counted after its first start on that account and pool has expired.
- Failure scenario: A job started seven days and ten minutes ago and took a follow-up twenty minutes later. With `weekly_jobs=1`, a new job is still refused even though the original start is outside the window.
- Suggested fix: Determine the first actual start per job, account and pool, then apply the rolling cutoff to that timestamp.

### [ ] RT-32: Benign CLI warnings can make logged-in accounts appear logged out
- Area: Runtime adapters
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/claude.py:358`, `src/cli_subagents/runtimes/claude.py:375`, `src/cli_subagents/runtimes/codex.py:575`, `src/cli_subagents/runtimes/codex.py:586`
- Problem: Both status probes concatenate stdout and stderr. Claude parses the combined suffix as one JSON document. Codex requires the combined text to start with `Logged in`.
- Failure scenario: Claude emits valid login JSON on stdout and a startup warning on stderr. JSON parsing fails and setup reports the account logged out. A warning preceding Codex’s status line produces the same false result.
- Suggested fix: Keep the streams separate, parse Claude’s JSON from stdout, and recognize Codex’s complete status line in the appropriate stream.

### [ ] RT-33: Codex delegation corrupts paths containing non-BMP Unicode characters
- Area: Runtime adapters
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/codex.py:201`, `src/cli_subagents/runtimes/codex.py:311`, `src/cli_subagents/config.py:608`, `tests/test_config_files.py:51`
- Problem: Some `-c` overrides use JSON string escaping to generate TOML. Python encodes a non-BMP character as a UTF-16 surrogate pair by default. TOML rejects those escapes.
- Failure scenario: A delegating Codex worker has a CSA state path containing an emoji. Its MCP environment override does not parse as the intended TOML string, so the nested server cannot reliably receive the correct state path.
- Suggested fix: Use the repository’s TOML string encoder for all Codex override values.

### [ ] RT-34: Antigravity’s prompt check undercounts the Windows command line
- Area: Runtime adapters
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/antigravity.py:875`, `src/cli_subagents/runtimes/antigravity.py:898`
- Problem: The guard counts Python characters in the prompt. Windows limits the complete quoted command line in UTF-16 code units, including other arguments and the terminator.
- Failure scenario: A prompt containing 17,000 emoji passes the 24,000-character check but already exceeds 34,000 UTF-16 units before the remaining arguments. Windows refuses to start the worker.
- Suggested fix: On Windows, measure the final quoted argv in UTF-16 code units and reject an oversized command before process creation.

### [ ] RT-35: OpenCode’s default DeepSeek model misses its status-output handling
- Area: Runtime adapters
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/runtimes/opencode.py:522`, `src/cli_subagents/runtimes/opencode.py:535`, `src/cli_subagents/opencode_review/__init__.py:547`, `src/cli_subagents/follow.py:719`
- Problem: The worker prompt and relay choose DeepSeek-specific behavior from the requested model. The plugin can select the default DeepSeek model later, while both earlier checks still see `None`.
- Failure scenario: With no explicit model and no native OpenCode default, the worker runs the free DeepSeek model. It misses the status-only instruction, and its relay forwards intermediate text verbatim.
- Suggested fix: Apply the output policy using the model OpenCode actually resolves and expose that model to the relay.
