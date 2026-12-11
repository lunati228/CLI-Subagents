# Open issue-2 findings for CORE, CLI (54)

From the seven-reviewer Codex review of CLI Subagents 0.2.49 (commit 9f3b3b6, 2026-11-28), static review, tests not run. Critical and high findings were fixed in 0.2.52 and 0.2.54; these medium and low ones were never checked. The code has changed a lot since 0.2.49 (now 0.2.72).

### [ ] CORE-8: The runner can select an account that admission excluded for high usage
- Area: Job runner, follow, messages
- Also reported as: ACCT-4 (merged)
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/jobs.py:212`, `src/cli_subagents/runner.py:370`, `src/cli_subagents/limits.py:232`, `src/cli_subagents/accounts.py:424`
- Problem: Admission excludes accounts at the usage ceiling. Lease acquisition independently ranks them, placing regular accounts ahead of fallback accounts even when the regular account exceeds the ceiling.
- Failure scenario: With `when_full="refuse"`, a ceiling of 95%, a regular account at 98%, and a free fallback account, admission selects the fallback. The runner leases the regular account. An in-memory check confirmed both selections.
- Suggested fix: Apply the admission ceiling, override and cooldown-probe rules when choosing the actual lease in refusal mode.

### [ ] CORE-9: A Windows volume mount can pass the drive-root rejection
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/jobs.py:113`, `src/cli_subagents/jobs.py:183`, `src/cli_subagents/tools.py:350`
- Problem: The root check compares the resolved working directory with the anchor of the original path. Those anchors can refer to different drives. The MCP entry point passes the original path through.
- Failure scenario: A project-directory path on `C:` is a junction to the root of `D:`. The comparison checks `D:\` against `C:\`, accepts the job, and stores `D:\` as the worker’s workspace.
- Suggested fix: Resolve the working directory once and compare it with the anchor of that resolved path.

### [ ] CORE-10: A failed explicit resume can start a fresh conversation containing only the follow-up
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:230`, `src/cli_subagents/runner.py:443`, `src/cli_subagents/tools.py:405`
- Problem: On the first attempt of an explicit continuation, the fallback prompt is only the new message. If transcript transfer fails, the runner clears the session ID and announces that it is starting with a summary, although it supplies no summary.
- Failure scenario: The original account is cooling down and its transcript cannot be copied. The replacement worker receives only “apply the second fix we discussed” and has no preceding discussion.
- Suggested fix: Preserve the resume point and report the transfer failure, or construct a recovery prompt from the original job and its saved output before starting a fresh session.

### [ ] CORE-11: Crash recovery can reopen a superseded attempt’s session
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/jobs.py:263`, `src/cli_subagents/jobs.py:270`, `src/cli_subagents/runner.py:664`, `src/cli_subagents/runner.py:677`
- Problem: `resume_point` returns any earlier attempt’s stored session before examining the event log. The current worker’s session announcement reaches that log before the next status heartbeat.
- Failure scenario: Codex fails over from account A to B. B announces its new thread, then the runner dies before persisting B’s session ID. Recovery returns A’s older thread even though B’s newer announcement is on disk.
- Suggested fix: Persist session changes immediately and record each attempt’s starting event offset. Prefer evidence from the latest attempt before falling back to older attempts.

### [ ] CORE-12: A Claude worker that never launched can be advertised as resumable
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:493`, `src/cli_subagents/runner.py:529`, `src/cli_subagents/jobs.py:265`, `src/cli_subagents/runtimes/claude.py:582`
- Problem: Claude allocates a session ID before process creation. A `Popen` failure leaves that ID in an attempt marked `before_start=True`, and recovery accepts it.
- Failure scenario: Worker process creation fails. `csa jobs --resumable` offers the job, but the proposed conversation was never created. Fixing the launch issue and following the resume hint still targets a nonexistent session.
- Suggested fix: Exclude newly allocated IDs from attempts that never started. Preserve a genuine inherited `spec.resume_session` separately.

### [ ] CORE-13: Legacy job records can produce unsafe advice that no work ran
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/jobs.py:142`, `src/cli_subagents/jobs.py:305`, `src/cli_subagents/spend.py:156`
- Problem: `_never_ran` treats a missing `before_start` field as `True`, including on older attempts that have a recorded process exit.
- Failure scenario: A legacy worker changed files and exited with code 1 before reporting a session. A resume request says “nothing ran, so nothing is redone” and directs the user to repeat the task.
- Suggested fix: Use explicit pre-start markers and process-exit evidence. Give neutral recovery guidance when a legacy record cannot establish whether work ran.

### [ ] CORE-14: A launcher crash can leave a job queued indefinitely
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/jobs.py:221`, `src/cli_subagents/jobs.py:235`, `src/cli_subagents/jobs.py:323`, `src/cli_subagents/jobs.py:530`
- Problem: The queued record is written before the runner is spawned. Stale-job recovery requires a recorded PID, and retention cleanup skips active records.
- Failure scenario: The launcher dies after writing `status.json` and before spawning the runner. The job continues to report `queued`, accepts follow-ups that nobody drains, and survives retention cleanup until manually cancelled.
- Suggested fix: Record the launching process identity or a recoverable launch state. After a grace period, mark an abandoned production launch as lost.

### [ ] CORE-15: A job cancelled while queued can still launch a worker
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:386`, `src/cli_subagents/runner.py:394`, `src/cli_subagents/runner.py:508`
- Problem: The acquisition loop checks cancellation on the busy path. When the next iteration obtains a lease, it returns immediately, and launch proceeds without another cancellation check.
- Failure scenario: A user cancels during the three-second queue sleep. The competing worker releases its slot before the next poll. The cancelled job starts a new worker, which can consume quota or act before the output loop observes cancellation.
- Suggested fix: Check cancellation on every acquisition iteration and immediately before launch. Release any lease acquired after cancellation.

### [ ] CORE-16: Closing stdout disables normal timeout supervision
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:661`, `src/cli_subagents/runner.py:523`
- Problem: EOF makes `_pump` return while the process can still be alive. The caller then waits a fixed 30 seconds without checking the job deadline or cancellation marker.
- Failure scenario: A worker emits a success result, closes stdout at second 29 of a 30-second limit, and exits normally at second 40. The runner can report success after the configured timeout.
- Suggested fix: Track stdout EOF and process exit separately. Continue polling the process, deadline and cancellation marker after EOF.

### [ ] CORE-17: A logging descendant can turn a completed worker into a timeout
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:664`, `src/cli_subagents/runner.py:667`, `src/cli_subagents/runner.py:702`
- Problem: The runner polls for process exit only when no stdout line arrived. Its final drain also uses the deadline solely as a queue-wait timeout, so an existing backlog defeats the drain bound.
- Failure scenario: A worker reports success and exits while a child that inherited stdout writes a line every 100 ms. The queue stays active, the runner overlooks the worker’s exit, and the job eventually reports `timeout`.
- Suggested fix: Poll process exit independently of stdout traffic. Enforce an explicit elapsed-time or byte limit while draining buffered output.

### [ ] CORE-18: POSIX cleanup leaves descendants that have their own process group
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/fsutil.py:490`, `src/cli_subagents/fsutil.py:512`, `src/cli_subagents/fsutil.py:659`
- Problem: POSIX cleanup signals only the worker’s original process group, although the worker lifecycle promises to stop the whole tree before releasing the lease.
- Failure scenario: A build starts a background service in its own process group with redirected output. Cancelling or finishing the job releases the account slot while that service continues running and can keep modifying build files.
- Suggested fix: Use process-tree containment or descendant tracking that survives process-group changes, with identity checks before terminating recorded descendants.

### [ ] CORE-19: The account lease is released before its cooldown is published
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:232`, `src/cli_subagents/runner.py:274`, `src/cli_subagents/accounts.py:417`, `src/cli_subagents/accounts.py:486`
- Problem: After a usage-limit result, another process can acquire the released slot while the account’s usage record still says it is eligible.
- Failure scenario: A queued job obtains the newly freed slot between `lease.release()` and `set_cooldown()`. It launches another worker on the account that just reported a hard limit.
- Suggested fix: Publish the applicable account or pool cooldown before releasing the slot, and revalidate cooldown eligibility when committing the lease.

### [ ] CORE-20: Unicode line separators make valid messages disappear
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/messages.py:44`, `src/cli_subagents/messages.py:52`, `src/cli_subagents/messages.py:142`, `src/cli_subagents/follow.py:629`
- Problem: Writers preserve Unicode characters in JSONL. Readers use `str.splitlines()`, which splits inside JSON strings containing `U+2028`, `U+2029` or `U+0085`. The resulting fragments are silently discarded.
- Failure scenario: An answer containing `line 1\u2028line 2` is acknowledged, but the worker times out waiting for it. An in-memory check confirmed that reading this record returns zero messages. Review-log entries have the same parsing defect.
- Suggested fix: Iterate physical JSONL lines or split only on `\n`, including when reading existing files.

### [ ] CORE-21: Live follow-ups silently lose whitespace and text beyond 20,000 characters
- Area: Job runner, follow, messages
- Also reported as: CLI-18 (merged)
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/messages.py:82`, `src/cli_subagents/messages.py:85`, `src/cli_subagents/relay_input.py:19`, `src/cli_subagents/tools.py:398`
- Problem: The relay accepts payloads up to 16 MiB, but live-message storage strips surrounding whitespace and truncates the text without notifying the sender. The same message sent after job completion is passed through as a continuation prompt.
- Failure scenario: A 20,001-character answer places an instruction in its last character. The sender receives a successful acknowledgement, but the live worker receives only the first 20,000 characters. An indented first line also loses its indentation.
- Suggested fix: Use `strip()` only to test for emptiness. Preserve the accepted payload or reject an oversized message before acknowledging it.

### [ ] CORE-22: A late answer makes the relay follow the wrong job
- Area: Job runner, follow, messages
- Also reported as: CLI-19 (merged)
- Severity: medium
- Confidence: confirmed
- Location: `agents/cli-subagents-claude.md:50` and the same lines in the Codex, Antigravity and OpenCode relays, `src/cli_subagents/cli.py:519`, `src/cli_subagents/tools.py:404`
- Problem: The question-answer instructions send `csa message --reply-to` without `--follow`, then follow the saved job. Answering a finished job can create a new continuation.
- Failure scenario: `ask_parent` times out and the worker finishes before the user replies. The reply starts a new job, but the relay follows the original job and hands back its old result. The answer’s actual worker runs unseen.
- Suggested fix: Send replies with `--follow`, the saved offset and window, and adopt the returned job ID exactly as the ordinary follow-up path does.

### [ ] CORE-23: A rejected follow-up replaces the relay’s saved job ID with a nonexistent one
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/follow.py:1211`, `src/cli_subagents/cli.py:492`, `agents/cli-subagents-claude.md:68` and the other three relay definitions
- Problem: `failed_start` generates a fresh job ID even when rejecting a message about an existing job. The relay is instructed to adopt a changed header ID and retain it after `FAILED`.
- Failure scenario: A cooldown refuses a continuation before any job is created. After the cooldown clears, the next message targets the generated ID and fails with “unknown job.” The original conversation remains resumable.
- Suggested fix: Frame a rejected continuation with the validated original job ID, or explicitly signal that no new job was created and retain the previous ID.

### [ ] CORE-24: The documented replay procedure fails for single-use relay files
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `agents/cli-subagents-claude.md:44` and the other three relay definitions, `src/cli_subagents/relay_input.py:135`, `src/cli_subagents/cli.py:63`, `src/cli_subagents/cli.py:506`
- Problem: Relays are told to repeat a backgrounded `csa` command. Start and message commands delete their payload before following the job, so those commands cannot be replayed from the same input.
- Failure scenario: A backgrounded `csa run --follow` consumes the file and starts the worker. Repeating the command produces a missing-file failure while the original job is running.
- Suggested fix: Recover the original call’s output or keep a receipt mapping the payload identifier to the accepted job. Retry by following that job.

### [ ] CORE-25: A disconnected follower can suppress an undelivered result or question
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/follow.py:1105`, `src/cli_subagents/follow.py:1150`, `src/cli_subagents/follow.py:1025`, `src/cli_subagents/hooks.py:155`
- Problem: The follower claims final delivery before emitting the result frame and marks a question as followed before emitting its question frame. Both markers survive an output failure.
- Failure scenario: A pipe closes before the final frame is written. The wake-up hook sees a claimed result and stays silent. If the disconnect happens while presenting a question, a retry skips the still-unanswered question.
- Suggested fix: Commit delivery after the complete frame is flushed, or use a recoverable in-progress claim with acknowledgement.

### [ ] CORE-26: Synchronous `csa run` stops waiting before a continuation’s queue deadline
- Area: Job runner, follow, messages
- Also reported as: CLI-21 (merged)
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:39`, `src/cli_subagents/runner.py:85`, `src/cli_subagents/cli.py:460`
- Problem: A continuation can queue for 45 minutes, but synchronous `csa run` waits only `timeout + 960` seconds and treats a still-active job as unsuccessful.
- Failure scenario: With `--timeout 30`, the command exits with status 1 after 16 minutes 30 seconds. The slot becomes free at minute 20 and the detached continuation succeeds after its caller has already received failure.
- Suggested fix: Derive the synchronous wait from the runner’s effective deadline or wait for a terminal state.

### [ ] CORE-27: Following from an offset rereads and allocates the entire event log
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/follow.py:674`, `src/cli_subagents/follow.py:683`, `src/cli_subagents/follow.py:924`, `src/cli_subagents/follow.py:1177`
- Problem: Every nonzero-offset follow reads the whole log into memory, copies its individual lines, and replays from byte zero. The requested follow window starts after this work.
- Failure scenario: A relay following the final few bytes of a 512 MiB log can allocate roughly a gigabyte for the read and line copies. Each subsequent poll repeats the work and can exhaust memory or exceed the host’s call timeout.
- Suggested fix: Stream replay only through the requested offset and checkpoint parser state for subsequent calls. Start the call deadline before replay.

### [ ] CORE-28: Size-limited stderr and result reads load the whole file
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:552`, `src/cli_subagents/jobs.py:432`
- Problem: The runner decodes the entire stderr file before taking its last 4,000 characters. `read_result` likewise loads the complete result before applying `max_chars`.
- Failure scenario: A verbose worker finishes successfully after writing hundreds of megabytes of diagnostics. Finalization can exhaust memory merely to obtain its stderr tail. A caller requesting a 500-character result preview incurs the same risk on a large result file.
- Suggested fix: Seek to a bounded stderr suffix and decode it. Read at most `max_chars + 1` characters for a result preview.

### [ ] CORE-29: A pre-existing workspace relay inbox can expose prompts to other local users
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/relay_input.py:41`, `src/cli_subagents/relay_input.py:95`, `src/cli_subagents/fsutil.py:48`
- Problem: Existing inbox directories retain their permissions. Validation rejects group/other write access but accepts an owner-controlled directory that other users can list and traverse.
- Failure scenario: A shared POSIX checkout contains an existing `0755` `.csa-relay-inbox`. A native file tool creates a payload under umask `022`. Other local users can read the `0644` prompt before consumption, or longer if the relay is interrupted.
- Suggested fix: Require the managed POSIX inbox to be owner-only before issuing a path. Securely tighten its permissions or reject the directory.

### [ ] CORE-30: A relay can exhaust its turn budget while a healthy job is still running
- Area: Job runner, follow, messages
- Severity: medium
- Confidence: confirmed
- Location: `agents/cli-subagents-claude.md:8` and the other three relay definitions, `src/cli_subagents/follow.py:713`, `src/cli_subagents/follow.py:1202`
- Problem: Every relay has a 200-turn limit, every expired window requires another relay turn, and supported windows can be as short as one second.
- Failure scenario: A long, quiet job with `window=1` remains active through 200 polls. The relay exhausts its turns and stops forwarding the job before its terminal result, even though the worker is within its timeout.
- Suggested fix: Make idle monitoring independent of model turns, or persist and automatically hand off the job and offset before the relay exhausts its budget.

### [ ] CLI-11: Windows interactive launches skip the batch-argument protection used for workers
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/cli.py:609`, `src/cli_subagents/runtimes/claude.py:316`, `src/cli_subagents/fsutil.py:610`
- Problem: `csa launch` passes arguments directly to `subprocess.call`. When the selected program is a `.cmd` or `.bat` shim, `cmd.exe` can reinterpret them. Background worker launches already guard this case.
- Failure scenario: A Claude installation resolves to `claude.cmd`, and the user passes a directory named `C:\R&D`. The shim can receive a truncated path and the shell can interpret the remainder separately.
- Suggested fix: Resolve the underlying executable where possible and apply the existing batch-argument check to the complete interactive argv.

### [ ] CLI-12: Claude setup can enable a plugin from a different marketplace source
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/setup.py:372`, `src/cli_subagents/setup.py:386`, `src/cli_subagents/setup.py:388`
- Problem: The settings route treats the marketplace name as proof of identity. `setdefault` preserves a different source already registered under that name, and setup enables the plugin ID there.
- Failure scenario: A user has a fork registered as `cli-subagents`. Installing the upstream project through the settings route enables the fork’s plugin and reports the requested marketplace as installed.
- Suggested fix: Verify the existing marketplace source against the requested repository and report a conflict before enabling anything from a different source.

### [ ] CLI-13: Installing delegation rules can expose a private file through its backup
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/rules.py:145`, `src/cli_subagents/rules.py:154`, `src/cli_subagents/fsutil.py:111`
- Problem: The backup uses the process umask and the replacement always uses mode `0600`. Neither operation preserves the original file’s access policy.
- Failure scenario: On POSIX, installing rules into a `0600` instruction file in a traversable directory under umask `022` creates a `0644` backup containing the full original. Installing into a group-readable project file also removes group access from the live file.
- Suggested fix: Create backups exclusively with owner-only permissions and preserve the existing target’s mode when replacing it.

### [ ] CLI-14: A failed directory refresh destroys the last usable copy
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sync.py:236`, `src/cli_subagents/sync.py:238`, `src/cli_subagents/sync.py:147`
- Problem: When directory links are unavailable, sync deletes the existing copied directory before copying its replacement. A partial failure leaves the old manifest signature attached to the partial tree.
- Failure scenario: A shared skill gains an unreadable file. Refresh removes the working account copy and fails partway through `copytree`. After permissions are fixed, the next sync treats its own partial output as a local edit and refuses to repair it.
- Suggested fix: Stage the complete replacement beside the destination, then swap it into place with rollback before updating the manifest.

### [ ] CLI-16: A transient cleanup failure permanently loses the manifest entry
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sync.py:130`, `src/cli_subagents/sync.py:136`, `src/cli_subagents/sync.py:150`
- Problem: Sync pops the ownership record before attempting removal and saves the manifest even when removal raises `OSError`.
- Failure scenario: Windows temporarily locks a managed file removed from the primary account. Sync warns once and drops its record. Later syncs never retry, so the obsolete file remains in the account after the lock clears.
- Suggested fix: Remove the manifest entry only after successful cleanup. Retain it on retryable filesystem errors.

### [ ] CLI-17: Two runtimes can register the same folder and remove each other’s skills
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/setup.py:585`, `src/cli_subagents/sync.py:96`, `src/cli_subagents/sync.py:130`, `src/cli_subagents/runtimes/codex.py:606`, `src/cli_subagents/runtimes/claude.py:428`
- Problem: Registration checks duplicate folders only within one runtime. Claude and Codex then use separate locks but the same manifest and `skills` destination.
- Failure scenario: The same extra-account directory is registered for Claude and Codex. Claude links a Claude-only skill. Codex reads that ownership record on its next sync and removes the skill because it is absent from the Codex primary.
- Suggested fix: Reject overlapping Claude and Codex account homes at registration and configuration load, or isolate their managed destinations, manifests and locks.

### [ ] CLI-20: A cancelled MCP wait can consume a result the client never receives
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/mcp_server.py:46`, `src/cli_subagents/tools.py:313`, `src/cli_subagents/tools.py:464`, `src/cli_subagents/hooks.py:154`
- Problem: The server ignores cancellation notifications. The request thread continues waiting and can mark messages read or claim final delivery after the client has abandoned the request.
- Failure scenario: A client cancels `subagent_wait`, then the worker finishes. The cancelled wait claims the result first. The client discards its response and the Claude wake-up hook sees the claim and stays silent.
- Suggested fix: Track cancellation by request ID, wake cancelled waits, and check cancellation before consuming messages or claiming delivery.

### [ ] CLI-22: A relative CSA home changes meaning when the worker changes directory
- Area: CLI, config, setup, sync, MCP
- Also reported as: RT-30 (merged)
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/config.py:43`, `src/cli_subagents/cli.py:802`, `src/cli_subagents/runtimes/claude.py:552`, `src/cli_subagents/runtimes/base.py:57`, `src/cli_subagents/runner.py:509`
- Problem: The launcher retains a relative `--home` or `CLI_SUBAGENTS_HOME` value in generated paths and child environments.
- Failure scenario: A caller launches from directory A with `--home state` and selects directory B as the worker cwd. CSA writes settings and MCP files under `A/state`; Claude resolves its arguments under `B/state`. The parent messaging process can also look in the wrong job store.
- Suggested fix: Resolve the selected home once against the invoking directory and propagate its absolute path to all children and configuration files.

### [ ] CLI-23: Reviewer account and model identifiers are lowercased
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/config.py:278`, `src/cli_subagents/config.py:424`, `src/cli_subagents/config.py:230`, `src/cli_subagents/runtimes/reviewers.py:48`
- Problem: Reviewer-table parsing applies enum-style normalization to account names and opaque model IDs. Account lookup is case-sensitive.
- Failure scenario: A configured account named `Work` is referenced as `account = "Work"` in the reviewer table. The resolver searches for `work`, skips the intended reviewer, and can leave the gate without an available reviewer.
- Suggested fix: Trim account and model strings while preserving case. Lowercase only fields whose values are defined as case-insensitive enums.

### [ ] CLI-24: Saving an accepted reviewer configuration can make it unloadable
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/config.py:30`, `src/cli_subagents/config.py:132`, `src/cli_subagents/config.py:419`, `src/cli_subagents/config.py:638`
- Problem: The parser accepts the `agy` alias with `effort` because the validation checks only `antigravity`. The serializer writes the canonical provider name alongside the same effort.
- Failure scenario: A config with `provider = "agy"` and `effort = "medium"` loads. An unrelated account change saves it. The next command rejects the newly written `provider = "antigravity"` entry and cannot load the config.
- Suggested fix: Canonicalize the provider before validating its options and verify that every accepted reviewer entry survives serialization and reloading.

### [ ] CLI-25: Automatic update creates Claude settings on a Codex-only machine
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/setup.py:918`, `src/cli_subagents/setup.py:922`, `src/cli_subagents/setup.py:539`, `src/cli_subagents/setup.py:143`
- Problem: Update synchronizes Claude settings whenever Claude was considered as a candidate, even when discovery found no Claude installation or plugin.
- Failure scenario: With only Codex installed and the default CSA home, `csa update --no-package` creates `~/.claude/settings.json` containing a persistent Edit permission. Future setup now treats that newly created directory as evidence Claude is installed.
- Suggested fix: Synchronize Claude settings only for an identified Claude installation or an existing managed configuration that needs cleanup.

### [ ] CLI-26: Windows package updates leave native relay definitions at the old version
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/setup.py:846`, `src/cli_subagents/setup.py:905`, `src/cli_subagents/setup.py:916`
- Problem: Windows defers package replacement until after `csa update` exits, but the running process installs Codex and Antigravity relay definitions immediately from the old package.
- Failure scenario: A release changes the relay protocol. The user runs update, performs the printed reinstall, and restarts the host. The new executable is now paired with the old personal relay definitions.
- Suggested fix: Run native relay synchronization from the replacement package, or make `csa update --no-package` an explicit post-reinstall step.

### [ ] CLI-27: The Windows manual update command can target the wrong Python installation
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/setup.py:797`, `src/cli_subagents/setup.py:842`, `src/cli_subagents/setup.py:847`
- Problem: Install detection selects the exact interpreter, but the command displayed to the user reduces that executable to its filename stem.
- Failure scenario: CSA is invoked from a virtual environment by absolute path while `python` on `PATH` belongs to another installation. Following the printed command updates that other installation and leaves the active CSA version unchanged.
- Suggested fix: Render the full detected executable path with quoting appropriate to the Windows shell.

### [ ] CLI-28: Live doctor aborts when its own probes fill the job cap
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/cli.py:392`, `src/cli_subagents/cli.py:405`, `src/cli_subagents/limits.py:382`
- Problem: Doctor starts every account probe before waiting for any result. A refusal during the start loop aborts the entire diagnostic.
- Failure scenario: Two accounts are enabled with global `max_jobs = 1` and the default refusal policy. The first probe starts, the second is refused, and doctor exits without collecting even the first account’s result.
- Suggested fix: Run probes sequentially or within the configured capacity, and record individual admission failures in the diagnostic report.

### [ ] CLI-29: Native Antigravity relays lose the parent host identity
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/hosts.py:21`, `src/cli_subagents/cli.py:81`, `src/cli_subagents/jobs.py:194`, `src/cli_subagents/templates/antigravity-plugin/agents/cli-subagents-codex.md:27`
- Problem: Antigravity is recognized through an MCP client name. The recommended native relays call the CLI directly, supply no host identity, and have no Antigravity branch in environment-based detection.
- Failure scenario: A native Antigravity relay starts a Codex worker outside a Claude or Codex process. The job records `unknown` as its parent and omits the promised `GEMINI.md` and skill context. A full OpenCode worker also misses parent MCP sharing.
- Suggested fix: Pass an explicit parent host from installed native relays through job creation and continuation.

### [ ] CLI-30: Workers started in a subdirectory lose ancestor instructions
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/hosts.py:51`, `src/cli_subagents/hosts.py:60`, `src/cli_subagents/jobs.py:194`, `src/cli_subagents/runtimes/codex.py:708`
- Problem: Cross-host context discovery checks the exact worker cwd and user configuration but omits project ancestors that the parent host reads.
- Failure scenario: A Claude session in `repo/src` follows `repo/CLAUDE.md`. A Codex worker launched for the same `repo/src` receives no reference to that file and misses repository-wide instructions.
- Suggested fix: Discover applicable ancestor instructions and skills using each host’s directory boundaries and precedence rules.

### [ ] CLI-31: OpenCode misses Antigravity’s workspace MCP servers
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/mcp_translate.py:257`, `src/cli_subagents/runtimes/opencode.py:420`, `skills/cli-subagents/hosts/antigravity.md:77`
- Problem: The Antigravity collector reads only the global MCP file and ignores its `cwd` argument. The host supports a workspace MCP file as well.
- Failure scenario: A recognized Antigravity MCP client starts a full OpenCode worker in a project whose only server is declared in `.agents/mcp_config.json`. The parent has the server, but the worker receives none.
- Suggested fix: Include the applicable trusted workspace MCP configuration using Antigravity’s precedence rules.

### [ ] CLI-32: An unrelated Antigravity plugin can satisfy setup’s installation check
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/setup.py:116`, `src/cli_subagents/setup.py:122`, `src/cli_subagents/setup.py:174`
- Problem: Antigravity discovery accepts a substring match in the name, ID, source or path. Only one specific companion name is excluded.
- Failure scenario: `cli-subagents-notes` is installed and enabled, but the main plugin is absent. Setup reports the main plugin already installed, skips its installation, and leaves its MCP tools unavailable.
- Suggested fix: Match an exact plugin identity or canonical repository source and verify that identity after installation.

### [ ] CLI-33: Failed plugin discovery is reported as a successful update
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/setup.py:158`, `src/cli_subagents/setup.py:888`, `src/cli_subagents/setup.py:923`
- Problem: `_plugin_state` distinguishes an unknown installation state from a confirmed absence. `update_plugin` collapses both into the same result.
- Failure scenario: An installed Codex plugin’s list command times out or emits unreadable JSON. `csa update --host codex --no-package` skips the update, says no host has the plugin, and exits successfully.
- Suggested fix: Preserve the three discovery states through reporting and return a failure when the requested host could not be inspected.

### [ ] CLI-34: The declared build-backend minimum cannot build the project metadata
- Area: CLI, config, setup, sync, MCP
- Severity: medium
- Confidence: confirmed
- Location: `pyproject.toml:2`, `pyproject.toml:11`, `pyproject.toml:12`, `.github/workflows/tests.yml:21`
- Problem: `setuptools>=68` admits versions that do not support the SPDX string form of `project.license` and `project.license-files`. CI imports directly from `src`, so its test invocation does not exercise the build.
- Failure scenario: A constrained build environment supplies setuptools 75.x, satisfying the declared requirement. Metadata validation fails before a wheel can be produced.
- Suggested fix: Require a PEP 639-capable backend such as `setuptools>=77.0.3` and build a wheel in CI.

### [ ] CORE-31: A final answer can also appear as a misleading `STILL RUNNING` update
- Area: Job runner, follow, messages
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/follow.py:852`, `src/cli_subagents/follow.py:1092`, `src/cli_subagents/follow.py:1098`
- Problem: Final-answer suppression compares the last formatted progress message with the full display text. Quiet-mode shortening changes that text, and a later outbox note can displace it from the last position.
- Failure scenario: A quiet-mode worker finishes with a 1,000-character answer. The relay first emits the shortened answer under `STILL RUNNING`, then emits the full answer under `DONE` on the next call.
- Suggested fix: Identify the terminal assistant event before formatting progress or appending outbox notes.

### [ ] CORE-32: Jobs created in the same second can be listed in the wrong order
- Area: Job runner, follow, messages
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/jobs.py:60`, `src/cli_subagents/jobs.py:482`, `src/cli_subagents/jobs.py:487`
- Problem: Listing sorts job IDs. Their timestamp has one-second precision, followed by a random suffix. The same ordering determines which continuation is called the newest.
- Failure scenario: An earlier job receives suffix `ffffff` and a later job in the same second receives `000000`. `list_jobs(1)` returns the earlier job. Sibling continuations can likewise yield the wrong `continued_by`.
- Suggested fix: Sort by the stored numeric `created_at`, using the ID only as a tie-breaker.

### [ ] CORE-33: `--max-turns 0` silently removes the worker’s turn cap
- Area: Job runner, follow, messages
- Also reported as: CLI-35 (merged)
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/jobs.py:189`, `src/cli_subagents/cli.py:49`, `src/cli_subagents/runtimes/claude.py:546`
- Problem: The CLI accepts zero, job creation converts it to `None`, and the Claude launcher omits `--max-turns`. The MCP schema specifies a minimum of one.
- Failure scenario: A caller supplies `--max-turns 0` and gets a running worker with no turn cap or validation error.
- Suggested fix: Validate a supplied `max_turns` as a positive integer in shared job creation. Reserve `None` for an omitted value.

### [ ] CORE-34: A known zero cost is reported as unknown
- Area: Job runner, follow, messages
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/runner.py:145`, `src/cli_subagents/runtimes/opencode.py:221`, `src/cli_subagents/tools.py:210`
- Problem: `sum(...) or None` discards a valid total of zero, and the public summary omits the resulting field.
- Failure scenario: A free OpenCode run completes a turn and reports `cost_usd=0.0`. The attempt retains that value, but the job result gives the caller no cost figure.
- Suggested fix: Track whether any attempt reported a cost and preserve `0.0` when it is the known total.

### [ ] CLI-36: Antigravity silently loses authentication supplied by a headers helper
- Area: CLI, config, setup, sync, MCP
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/mcp_translate.py:470`, `src/cli_subagents/runtimes/antigravity.py:720`, `tests/test_mcp_translate.py:103`
- Problem: The Antigravity translator copies the URL and static headers while silently discarding Claude’s `headersHelper`.
- Failure scenario: An HTTP MCP server requires a short-lived authorization header produced by the helper. The Antigravity worker advertises the server as shared, then its requests fail authentication.
- Suggested fix: Skip helper-dependent servers with a warning unless equivalent authentication can be provided.

### [ ] CLI-37: Windows environment references become case-sensitive during MCP translation
- Area: CLI, config, setup, sync, MCP
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/mcp_translate.py:75`, `src/cli_subagents/mcp_translate.py:191`, `src/cli_subagents/mcp_translate.py:241`
- Problem: Copying Windows `os.environ` to a plain dictionary loses case-insensitive lookup. The translator then treats differently capitalized references as missing.
- Failure scenario: A server references `${ProgramFiles}`. Windows resolves the variable, but the copied dictionary contains `PROGRAMFILES`. CSA skips the server and warns that its variable is unset.
- Suggested fix: Use platform-aware environment lookup for substitutions, `env_vars` and header-variable references.

### [ ] CLI-38: Doctor recommends a login command that rejects the primary account
- Area: CLI, config, setup, sync, MCP
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/cli.py:203`, `src/cli_subagents/cli.py:379`, `src/cli_subagents/setup.py:686`
- Problem: Doctor formats the extra-account login command for primary Claude and Codex accounts. The account command explicitly rejects the reserved name `primary`.
- Failure scenario: A signed-out primary Codex profile is told to run `csa accounts login primary --runtime codex`. That command exits with an account-name error without starting login.
- Suggested fix: Reuse setup’s host-specific primary-login instructions and reserve `csa accounts login` for registered extra accounts.

### [ ] CLI-39: A global `--home` breaks interactive argument passthrough
- Area: CLI, config, setup, sync, MCP
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/cli.py:628`, `src/cli_subagents/cli.py:797`
- Problem: Passthrough arguments are split at `--` only when `launch` is the first argument, before global options are parsed.
- Failure scenario: `csa --home state launch -- --model fixture` exits with argparse status 2. The same passthrough works when `launch` is first.
- Suggested fix: Identify the parsed subcommand before splitting its passthrough arguments, or give the launch parser an explicit remainder.

### [ ] CLI-40: One invalid UTF-8 frame terminates the MCP server
- Area: CLI, config, setup, sync, MCP
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/mcp_server.py:122`, `src/cli_subagents/mcp_server.py:128`
- Problem: The transport passes bytes to `json.loads` and catches only `JSONDecodeError`. Invalid UTF-8 raises `UnicodeDecodeError` outside that handler.
- Failure scenario: A malformed frame followed by a valid ping terminates `serve` at the first frame. The client receives neither the normal parse error nor the ping response.
- Suggested fix: Handle decoding errors through the existing JSON-RPC parse-error path and continue reading subsequent frames.

### [ ] CLI-41: A malformed sync manifest aborts the entire account preparation
- Area: CLI, config, setup, sync, MCP
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/sync.py:101`, `src/cli_subagents/sync.py:104`, `src/cli_subagents/runner.py:479`
- Problem: Sync assumes every nonempty `items` value supports `.items()`. The diagnostic reader for the same manifest already checks that it is a dictionary.
- Failure scenario: A damaged or manually migrated manifest contains a nonempty array in `items`. Manual sync raises `AttributeError`. During a job, the runner catches it and proceeds with an empty preparation result.
- Suggested fix: Validate the manifest shape before iteration, report the damaged record, and preserve existing account files whose ownership cannot be established.

### [ ] CLI-42: Foreground runs silently truncate large successful results
- Area: CLI, config, setup, sync, MCP
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/cli.py:461`, `src/cli_subagents/cli.py:466`, `src/cli_subagents/jobs.py:433`, `src/cli_subagents/tools.py:206`
- Problem: `csa run` reads at most one million characters, claims delivery, and prints a summary that omits the truncation flag and full-result path.
- Failure scenario: A completed job produces a 1,000,100-character report. A caller redirecting stdout receives a file missing the final 100 characters and an exit status of zero, with no indication that the report is incomplete.
- Suggested fix: Stream the complete result to stdout or report truncation and the full-result path before claiming delivery.
