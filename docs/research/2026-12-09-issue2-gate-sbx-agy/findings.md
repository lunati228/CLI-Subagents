# Open issue-2 findings for GATE, SBX, AGY (48)

From the seven-reviewer Codex review of CLI Subagents 0.2.49 (commit 9f3b3b6, 2026-11-28), static review, tests not run. Critical and high findings were fixed in 0.2.52 and 0.2.54; these medium and low ones were never checked. The code has changed a lot since 0.2.49 (now 0.2.72).

### [ ] SBX-14: A command that never started can quarantine later host changes
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/launcher.py:248`, `src/cli_subagents/sandbox/launcher.py:250`, `src/cli_subagents/sandbox/launcher.py:263`
- Problem: The recovery record is written before backend preparation and policy-file writing. An exception in either step leaves the record behind before the post-command cleanup block is entered.
- Failure scenario: Backend preparation fails, then the user initializes Git before the next command. Recovery sees the new `.git` against the abandoned baseline and quarantines it. A mocked preparation failure confirmed that no child started and the record survived.
- Suggested fix: Complete backend preparation before writing the recovery record. Remove the record on failures known to precede child creation.

### [ ] SBX-15: Concurrent installers can remove each other's verified releases
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/install.py:385`, `src/cli_subagents/sandbox/install.py:505`, `src/cli_subagents/sandbox/install.py:522`
- Problem: The already-installed branch performs destructive version cleanup without taking the installation lock. Each package version considers the other package's release removable.
- Failure scenario: An older csa process verifies its existing release while a newer process installs the next release. Once the new directory is published, the older process can remove it while the newer process removes the old directory. Both executors can disappear before probing.
- Suggested fix: Hold the same lock across verification, publication and cleanup. Prevent an older process from deleting a newer published release.

### [ ] SBX-16: Failing PowerShell commands can report success
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/integrations/command.py:40`, `src/cli_subagents/sandbox/integrations/command.py:42`
- Problem: The wrapper reads `$?` after invoking a script block. That value can describe successful invocation of the block even when its final cmdlet failed. `$LASTEXITCODE` can also retain an earlier, handled native failure.
- Failure scenario: On Windows PowerShell 5.1, `Write-Error 'fixture' -ErrorAction SilentlyContinue` returned exit code 1 directly and 0 with the wrapper's status logic.
- Suggested fix: Capture the final statement's success inside the execution scope and use the native exit code only when it corresponds to the final failed operation.

### [ ] SBX-17: Claude hook input corrupts non-ASCII commands on Windows
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/integrations/claude.py:148`, `src/cli_subagents/cli.py:792`
- Problem: The hook reads UTF-8 JSON through `sys.stdin` using the Windows pipe's locale encoding. The CLI entry point configures UTF-8 for stdout and stderr only.
- Failure scenario: With a CP1252 pipe, the UTF-8 command `Write-Output café` reached the hook as `Write-Output cafÃ©`. The same decoding error can make an existing project cwd appear missing.
- Suggested fix: Read bounded bytes from `sys.stdin.buffer` and decode them explicitly as UTF-8 before parsing JSON.

### [ ] SBX-18: Signature verification rejects valid files under non-ASCII paths
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/mxc.py:192`, `src/cli_subagents/sandbox/mxc.py:220`, `src/cli_subagents/sandbox/mxc.py:233`
- Problem: Windows PowerShell emits the signature-result JSON using its console output code page. Python decodes it as UTF-8, then looks up results by the original full pathname.
- Failure scenario: On the local CP437 PowerShell, `é` was emitted as byte `82`. A correctly signed file under a profile such as `José` consequently has a mismatched result key and is reported as `Unknown`.
- Suggested fix: Set PowerShell's console output encoding explicitly to UTF-8 or return ASCII-safe identifiers and match results by index.

### [ ] SBX-20: Enclosing Git discovery selects the wrong repositories
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/policy.py:170`, `src/cli_subagents/sandbox/policy.py:329`
- Problem: Git discovery starts at the workspace's parent and runs only for `roots[0]`.
- Failure scenario: An independent checkout nested inside another repository receives an unnecessary read grant on the outer repository's `.git`. Conversely, an additional workspace rooted at `other-repo/src` receives no grant on its own enclosing `.git`, so Git operations there can fail.
- Suggested fix: Find the nearest applicable Git marker for each workspace, starting at the workspace itself and stopping at the first match.

### [ ] SBX-21: Resumed Claude sessions retain obsolete MXC executables
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/integrations/claude.py:80`, `src/cli_subagents/sandbox/integrations/claude.py:85`, `src/cli_subagents/sandbox/integrations/claude.py:137`
- Problem: SessionStart persists the backend executable alongside the roots. Resume validates the stored policy and runs recovery, but never refreshes the executable.
- Failure scenario: A sandbox update removes the previous MXC release. Doctor verifies the new release, yet every PowerShell call in a resumed session still targets the removed executable.
- Suggested fix: Revalidate and refresh the backend on resume while preserving the session's original workspace roots.

### [ ] SBX-22: Commands can lose read access to their configured SDKs and caches
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/integrations/claude.py:127`, `src/cli_subagents/sandbox/integrations/claude.py:131`, `src/cli_subagents/sandbox/policy.py:203`, `src/cli_subagents/sandbox/integrations/command.py:16`
- Problem: Claude rebuilds filesystem grants from its filtered child environment, which omits the AppData variables used for host tool discovery. Both integrations forward `NUGET_PACKAGES` without granting its directory.
- Failure scenario: A per-user SDK has `bin` on PATH and libraries in a sibling directory under `%LOCALAPPDATA%\Programs`. Claude drops the installation-wide grant at command time. A build using a custom NuGet cache under the user profile can similarly receive its configured path but no read access.
- Suggested fix: Discover tool locations from trusted host settings before filtering the child environment. Include the effective NuGet package cache in read grants.

### [ ] SBX-23: Setup accepts an install record for the wrong architecture
- Area: Windows sandbox
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/install.py:162`, `src/cli_subagents/sandbox/install.py:501`, `src/cli_subagents/sandbox/install.py:543`
- Problem: Installation records include `arch`, but `check_install()` never compares it with the selected architecture.
- Failure scenario: A complete signed ARM64 installation and its marker are restored into the x64 install directory on an Intel machine. The check reports `verified`, setup skips replacement, and the probe fails on every retry.
- Suggested fix: Include the expected architecture in install verification and replace the installation on mismatch.

### [ ] GATE-20: Instruction-file review misses override files and linked instructions
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/paths.py:50`, `src/cli_subagents/agy_review/rules.py:209`, `src/cli_subagents/hosts.py:68`
- Problem: The host recognizes `AGENTS.override.md` as instructions, but the review-name list omits it. The soft write-protection check also examines only the resolved filename.
- Failure scenario: A native edit to `AGENTS.override.md` receives routine approval. The same happens when `AGENTS.md` links to an ordinarily named document inside the workspace.
- Suggested fix: Include supported override filenames and apply instruction-file checks to both the requested and resolved paths.

### [ ] GATE-21: Review logs and live output can retain literal credentials
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/rules.py:313`, `src/cli_subagents/agy_review/hook.py:68`, `src/cli_subagents/follow.py:643`
- Problem: The gate copies raw command or URL text into the audit summary before deciding the action. The live view prints that summary, including for denials.
- Failure scenario: A request contains a signed URL with its credential near the beginning. The credential is persisted in `review.jsonl` and can appear in `csa follow` even when the request is denied.
- Suggested fix: Redact URL credentials, signed query parameters, and sensitive argument values before constructing the shared log and display summary.

### [ ] GATE-22: Contradictory reviewer JSON passes the strict parser
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/reviewer.py:104`, `tests/test_agy_review.py:627`
- Problem: `json.loads` silently collapses duplicate object keys before the exact-field and risk checks run.
- Failure scenario: A reviewer emits conflicting values for `risk` in one answer. The last value controls the verdict, so an ambiguous answer can approve an action and terminate the chain.
- Suggested fix: Reject duplicate keys during decoding and treat the answer as an unusable verdict.

### [ ] GATE-23: Attached build options skip the risky-option check
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/opencode_review/build.py:136`, `src/cli_subagents/opencode_review/build.py:143`, `tests/test_opencode_reviewer.py:515`
- Problem: The matcher compares the entire option name against `RISKY_OPTIONS`. It does not split a short option from an immediately attached value.
- Failure scenario: A sandboxed pytest invocation selects an extra plugin using the attached-value spelling. It receives fixed-rule approval, although the equivalent separated option requires review. The OS sandbox still limits the command.
- Suggested fix: Parse supported options per build tool and send unknown or attached option forms to review unless their semantics are established.

### [ ] GATE-24: Reviewer cleanup can exceed its deadline or leave descendants running
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/reviewer.py:125`, `src/cli_subagents/agy_review/reviewer.py:132`, `src/cli_subagents/agy_review/reviewer.py:153`, `src/cli_subagents/opencode_review/__init__.py:442`
- Problem: Windows cleanup ignores a failed tree termination and then waits without a timeout. On POSIX, the reviewer starts a new session outside the process group the OpenCode plugin kills.
- Failure scenario: A Windows reviewer exits while a descendant keeps its output pipe open. Cleanup can wait past the whole chain budget. On POSIX, cancellation of the outer check can leave the reviewer running and consuming quota.
- Suggested fix: Give the outer check ownership of reviewer descendants, bound cleanup waits, and convert cleanup failures into reviewer failures.

### [ ] GATE-25: Production can write a review context that every hook rejects
- Area: Review gates
- Also reported as: SBX-19 (merged)
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/context.py:93`, `src/cli_subagents/agy_review/context.py:105`, `src/cli_subagents/runtimes/opencode.py:378`, `src/cli_subagents/sandbox/policy.py:327`
- Problem: The reader enforces a 256 KiB cap that the writer never checks. OpenCode embeds the command sandbox’s per-file deny list in this context.
- Failure scenario: A repository with many certificate fixtures produces a 300 KiB context. Setup accepts it, but every guarded tool call fails when loading it. An in-memory check confirmed that producer validation accepts an oversized context.
- Suggested fix: Enforce one serialized-size contract at launch. Move large sandbox policy data into a separate protected file so valid projects can still run.

### [ ] GATE-26: Concurrent identical calls can receive independent reviewer decisions
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/hook.py:92`, `src/cli_subagents/agy_review/hook.py:111`, `src/cli_subagents/agy_review/store.py:82`
- Problem: The lock protects the cache update. Two processes can both observe a miss and start reviewers before either update occurs.
- Failure scenario: Two simultaneous identical web reads on an empty job cache produced two reviewer calls in an in-memory check. If the verdicts differ, each caller acts on its own result and the last writer determines future reuse.
- Suggested fix: Coordinate in-flight reviews per action key and recheck the cache after acquiring that key’s lock.

### [ ] GATE-27: OpenCode omits fixed denials from the audit log
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/opencode_review/__init__.py:332`, `src/cli_subagents/opencode_review/__init__.py:347`, `src/cli_subagents/opencode_review/__init__.py:357`, `docs/opencode.md:66`
- Problem: Translation denials and write-preflight denials return before the record callback and log append. The documented audit trail promises every decision.
- Failure scenario: An in-memory read job denied a shell request and an unknown tool. Both produced zero audit records, while an ordinary approved read produced one.
- Suggested fix: Route terminal decisions through one recording path, including translation errors and preflight denials when a valid job context is available.

### [ ] GATE-28: Recursive wildcard checks can exhaust the hook timeout before review
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/commands.py:344`, `src/cli_subagents/agy_review/rules.py:244`, `src/cli_subagents/agy_review/rules.py:265`
- Problem: The wildcard cap limits returned matches. It places no bound on directories visited while finding those matches, and expansion occurs before the broad-read decision.
- Failure scenario: A recursive wildcard has no matches in a large dependency tree. The host can traverse the entire tree and time out before returning the review decision the broad-read rule already requires.
- Suggested fix: Classify broad reads before expansion. Bound visited entries and elapsed time for any remaining wildcard inspection.

### [ ] GATE-29: Ordinary Git ancestry revisions are denied as DOS short filenames
- Area: Review gates
- Severity: medium
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/rules.py:240`, `src/cli_subagents/agy_review/commands.py:461`, `src/cli_subagents/agy_review/paths.py:147`
- Problem: The generic path scan rejects the revision before the Git parser reaches its explicit ancestry exception.
- Failure scenario: In an isolated check, the command parser accepted `git diff HEAD~1`, while the full gate denied it as a possible credential filename. `git diff HEAD` passed.
- Suggested fix: Distinguish Git revision operands during the initial scan while preserving filename checks for literal path arguments.

### [ ] AGY-14: Runtime identity is shared across server processes and restarts
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/launch_mcp.py:12`, `adapters/antigravity/broker_security.py:225`, `adapters/antigravity/broker_security.py:305`
- Problem: Every server started from one installation loads the same persistent runtime secret. The runtime-hash check therefore cannot distinguish those servers.
- Failure scenario: After an unclean shutdown leaves a request and unexpired approval on disk, a broker belonging to a restarted server passes the previous server’s runtime check. The wrong-runtime test at `adapters/antigravity/tests/test_broker_security.py:97` manually supplies a difference that normal launches never create.
- Suggested fix: Generate a fresh per-launch identity and bind approvals to it separately from the installation signing key.

### [ ] AGY-15: Consuming one approval can delete a newer approval
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/broker_security.py:270`, `adapters/antigravity/broker_security.py:282`, `adapters/antigravity/broker_security.py:319`
- Problem: Issuance replaces a reusable slot file. Consumption reads and validates that file, then separately unlinks whatever currently occupies its pathname.
- Failure scenario: Two requests overlap on one lease. A consumer reads approval A, the issuer publishes B, and A’s consumer deletes B. The second approved request then fails. The existing one-use test covers sequential consumption only.
- Suggested fix: Serialize issuance and consumption per slot, or use immutable per-request records with an atomic claim operation.

### [ ] AGY-16: Request-file validation checks a different object from the one it reads
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/review_gate.py:267`, `adapters/antigravity/broker_security.py:170`, `adapters/antigravity/approved_exec.py:104`
- Problem: Both callers resolve the filename before checking `is_symlink()`. The size check also precedes a separate, unbounded `read_bytes()`.
- Failure scenario: A request filename linked to a sibling staging file passes the non-symlink check, and the executor deletes the staging file. A concurrent rewrite can also make the reader allocate more than the advertised 64 KiB limit.
- Suggested fix: Open the original entry without following links, inspect that handle, and read at most `MAX_REQUEST_BYTES + 1`.

### [ ] AGY-17: A documented PATH-based `AGY_CMD` disables every gate decision
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/capabilities.py:20`, `adapters/antigravity/executor_workspace.py:58`, `adapters/antigravity/review_gate.py:345`
- Problem: Launchers accept a command name found on `PATH`. The hook treats that same name as a filesystem path relative to its own working directory.
- Failure scenario: With `AGY_CMD=agy` and AGY installed on `PATH`, the capability probes and worker can start. The hook then fails its strict path resolution and denies even an ordinary workspace read.
- Suggested fix: Resolve the executable once in the server and pass the verified absolute path to the worker and hook.

### [ ] AGY-18: The Windows broker executes a different shell language from AGY
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/approved_exec.py:63`, `adapters/antigravity/review_gate.py:276`, `adapters/antigravity/tests/test_broker_security.py:40`
- Problem: The reviewer receives an AGY `run_command` action, whose Windows shell is PowerShell. Python’s Windows `shell=True` executes the approved text through `cmd.exe`.
- Failure scenario: The repository’s own sample request, `Write-Output OK`, can pass review and signature verification but fails when the broker tries to execute it.
- Suggested fix: Pin the intended shell explicitly and identify that shell in both the execution contract and the reviewer input.

### [ ] AGY-19: A PTY capture failure can run a delegation twice
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/agy_pty.py:59`, `adapters/antigravity/agy_pty.py:104`, `adapters/antigravity/agy_pty.py:129`
- Problem: The fallback catches exceptions from the entire PTY session, including errors retrieving status after AGY has already run.
- Failure scenario: The worker completes a project edit, but reading its exit status raises an OS error. The adapter starts the same prompt again through pipes, repeating the paid call and potentially the edit.
- Suggested fix: Permit fallback only when process creation definitely failed. Report post-launch capture failures without restarting the job.

### [ ] AGY-20: The ConPTY wall timeout can wait indefinitely
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/agy_pty.py:69`, `adapters/antigravity/agy_pty.py:85`, `adapters/antigravity/agy_pty.py:95`
- Problem: The deadline governs the reader thread. Once the reader exits or termination fails, the wrapper calls `proc.wait()` without a deadline.
- Failure scenario: A PTY read error stops the reader while AGY remains alive. The wrapper immediately enters an unbounded wait, holding the broker token and temporary workspace past the requested timeout.
- Suggested fix: Apply one deadline to reading, process termination, and reaping. Bound every cleanup wait.

### [ ] AGY-21: Subprocess failures can become successful answers or model IDs
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/agy_pty.py:120`, `adapters/antigravity/capabilities.py:37`, `adapters/antigravity/mcp_server.py:425`, `adapters/antigravity/model_catalog.py:92`
- Problem: Launch errors and pipe timeouts return `None` plus diagnostic text, which downstream code accepts as success. The timeout handlers also concatenate captured bytes with an empty string when only one stream produced output.
- Failure scenario: A simulated missing executable produced `ok=True` with a `FileNotFoundError` message as a model ID. A timeout containing only `stdout=b'partial'` raised `TypeError` in both subprocess helpers. A silent pipe timeout can be returned as a successful delegation.
- Suggested fix: Return explicit failure statuses, decode each stream independently, and require successful completion before interpreting output as an answer or model catalog.

### [ ] AGY-22: Terminal title updates can erase the answer between them
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/agy_pty.py:23`, `adapters/antigravity/tests/test_agy_pty.py:36`
- Problem: The OSC regular expression greedily consumes across successive string-terminated control sequences.
- Failure scenario: Two terminal title updates surrounding the text `RESULT` clean to an empty string. This was reproduced in memory. The existing test supplies only one title update.
- Suggested fix: Stop each OSC match at its first valid terminator and cover multiple title updates surrounding ordinary text.

### [ ] AGY-23: Ordinary source edits are denied based on the text being written
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/review_gate.py:116`, `adapters/antigravity/review_gate.py:134`, `adapters/antigravity/tests/test_review_gate.py:55`
- Problem: Secret-path checks scan the serialized contents of every argument before identifying the file target.
- Failure scenario: Changing an ordinary Python source file from `sorted(config)` to `sorted(config.keys())` changes the gate decision from `allow` to `deny` because `.keys()` contains `.key`. This was reproduced without writing a file.
- Suggested fix: Apply file-path rules to the actual target fields. Evaluate command semantics separately from source text and tool descriptions.

### [ ] AGY-24: Successful answers are marked failed when they discuss an error
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/mcp_server.py:263`, `adapters/antigravity/mcp_server.py:425`, `adapters/antigravity/mcp_server.py:629`
- Problem: Failure detection searches the entire model answer for phrases such as `authentication required` and `resource exhausted`.
- Failure scenario: A successful review answering “The test correctly displays Authentication required” is classified as an authentication failure. An async job carrying that answer is marked `failed`.
- Suggested fix: Recognize diagnostics from their source and expected format. Preserve ordinary answer text independently of transport status.

### [ ] AGY-25: Rejected delegations still change global AGY permissions
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/mcp_server.py:336`, `adapters/antigravity/mcp_server.py:339`, `adapters/antigravity/mcp_server.py:350`
- Problem: The server persists workspace trust, write permission, and credit settings before validating `add_dirs`, mode, return mode, or prompt length.
- Failure scenario: A delegation names a trusted project and accidentally includes a sibling in `add_dirs`. The request fails, but the new global AGY write grant remains.
- Suggested fix: Complete all request validation before calling `enforce_bridge_settings`.

### [ ] AGY-26: Concurrent bootstrap runs lose settings updates
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/scripts/bootstrap_local.py:96`, `adapters/antigravity/scripts/bootstrap_local.py:155`, `adapters/antigravity/settings_guard.py:47`
- Problem: Bootstrap reads settings early and later atomically replaces the file with that stale snapshot. It does not participate in the settings guard’s lock.
- Failure scenario: Two bootstrap processes configure different projects against an initialized installation. Both read the same settings, both report success, and the last writer removes the first project’s new grants.
- Suggested fix: Re-read, merge, and replace settings under the same interprocess lock used by the runtime.

### [ ] AGY-27: Replacing settings can broaden access to the file
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/settings_guard.py:116`, `adapters/antigravity/settings_guard.py:124`
- Problem: The settings guard creates its replacement with default permissions and does not preserve the original file’s access controls.
- Failure scenario: On a filesystem with POSIX permissions and umask `022`, a private `0600` settings file becomes `0644` when the guard adds a workspace. A Windows replacement can likewise inherit broader directory permissions than the original file had.
- Suggested fix: Create the replacement privately and preserve the destination’s mode or Windows DACL during replacement.

### [ ] AGY-28: Run retention can delete an active job’s records
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/mcp_server.py:284`, `adapters/antigravity/mcp_server.py:383`, `adapters/antigravity/mcp_server.py:463`
- Problem: Pruning ranks all run directories by modification time, including unfinished runs. Concurrent pruners can also remove a directory between enumeration and `stat()`.
- Failure scenario: While one long job runs, 50 newer jobs or rejected oversized prompts accumulate. Pruning removes the long job’s prompt and audits. Its final writes recreate only part of the record.
- Suggested fix: Prune completed runs only and coordinate pruning per runs directory. Tolerate directories disappearing during enumeration.

### [ ] AGY-29: A transient lock-file error permanently shrinks the broker pool
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/broker_security.py:42`, `adapters/antigravity/broker_security.py:138`
- Problem: The lease removes a token from the in-memory pool before opening its lock file. An exception during directory creation or opening exits without returning the token.
- Failure scenario: In a one-token installation, a single transient `PermissionError` leaves the pool empty. An in-memory check confirmed that the next lease times out without attempting the lock again.
- Suggested fix: Remove a token only after acquiring its lock, or restore it on every exceptional path.

### [ ] AGY-30: Valid Windows installation paths can break the hook command
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/hook_command.py:28`, `adapters/antigravity/scripts/bootstrap_local.py:59`, `adapters/antigravity/agy_adapter.py:33`
- Problem: Bootstrap accepts shell metacharacters that the hook command builder and broker execution contract emit unquoted.
- Failure scenario: An installation under `C:\R&D\CLI-Subagents` passes bootstrap validation. The emitted hook command contains a bare `&`, which the Windows command interpreter treats as syntax.
- Suggested fix: Use a launcher representation that preserves literal arguments, or reject unsupported shell characters during bootstrap before writing configuration.

### [ ] AGY-31: File-summary mode can return the full answer and misplace section boundaries
- Area: Standalone Antigravity adapter
- Severity: medium
- Confidence: confirmed
- Location: `adapters/antigravity/mcp_server.py:244`, `adapters/antigravity/mcp_server.py:470`
- Problem: The fallback limits lines but places no character bound on the returned summary. Marker positions are also calculated in uppercased text and applied to the original string.
- Failure scenario: A 15,000-character single-line answer was returned in full with `output_truncated=True`. A summary containing `Straße` included the first character of the following `DETAILS:` heading because uppercasing changed the string length.
- Suggested fix: Parse heading lines against the original text, cap the fallback by characters, and derive `output_truncated` from the actual result.

## Low (34)

### [ ] SBX-24: A setup dry run can change MXC state
- Area: Windows sandbox
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/install.py:470`, `src/cli_subagents/sandbox/install.py:496`, `src/cli_subagents/sandbox/install.py:506`, `docs/research/sandbox-choice.md:61`
- Problem: Both the configured-executor and verified-install branches run the native probe during a dry run. The repository's pinned-release research records that `--probe` reaps orphaned DACL state.
- Failure scenario: After an interrupted MXC operation leaves such state behind, `csa setup --dry-run` can clean it up while reporting that nothing changed.
- Suggested fix: Report the probe as a planned operation during dry runs, or use a capability query verified to have no side effects.

### [ ] SBX-25: The POSIX test launcher watches its own PID
- Area: Windows sandbox
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/integrations/opencode.py:85`, `src/cli_subagents/sandbox/launcher.py:257`
- Problem: The POSIX wrapper passes `$$` as the parent PID and uses `exec` to replace that same shell with the launcher.
- Failure scenario: With the documented POSIX test executor, the host exits during a command with no timeout. The launcher keeps observing its own live PID and misses the parent's death.
- Suggested fix: Pass the actual supervising process identity, or retain a shell parent whose PID the launcher can monitor.

### [ ] SBX-26: The `taskkill` shim reports success for incomplete requests
- Area: Windows sandbox
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/taskkill.py:115`, `src/cli_subagents/sandbox/taskkill.py:135`
- Problem: An unmatched `/IM` leaves the target list empty and returns zero. A failed descendant termination under `/T` is also ignored if terminating the root succeeds.
- Failure scenario: A mocked empty process table made `/IM fixture-app.exe` return success. A cleanup script therefore cannot distinguish an absent image from a completed termination.
- Suggested fix: Return `NOT_FOUND` for unmatched image requests and propagate termination failures for requested descendants.

### [ ] SBX-27: Failed quarantine attempts accumulate empty directories
- Area: Windows sandbox
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/launcher.py:162`, `src/cli_subagents/sandbox/launcher.py:168`, `src/cli_subagents/sandbox/launcher.py:306`
- Problem: Quarantine reserves a directory before attempting the rename and leaves the reservation behind if the rename fails.
- Failure scenario: A protected file remains locked on Windows. Each authorization retries recovery and creates another empty `.csa-quarantine-*` directory alongside it.
- Suggested fix: Remove the newly reserved directory if it is still empty after a failed rename, while retaining the recovery record.

### [ ] SBX-28: Relative executable paths use the launcher's cwd
- Area: Windows sandbox
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/sandbox/policy.py:275`, `src/cli_subagents/sandbox/backends/mxc.py:93`, `src/cli_subagents/fsutil.py:430`
- Problem: The shared launcher API accepts a command cwd, but `resolve_program()` does not receive it. A program with a relative directory component is looked up from the Python process's current directory.
- Failure scenario: An API caller in `C:\controller` submits `.\tools\check.exe` with cwd `C:\project`. Preparation fails even though `C:\project\tools\check.exe` exists. The built-in PowerShell integrations avoid this case by supplying an absolute executable.
- Suggested fix: Resolve relative program paths containing a directory component against `command.cwd` and pass the resulting absolute path to MXC.

### [ ] GATE-30: A harmless search term can trigger a hard command denial
- Area: Review gates
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/commands.py:128`, `src/cli_subagents/agy_review/commands.py:219`, `src/cli_subagents/agy_review/rules.py:225`
- Problem: Hard-denial expressions scan unquoted argument text without identifying which word is the executable.
- Failure scenario: An isolated check denied `rg shutdown README.md` because it “can destroy disks or stop the machine.” Changing the search term to `status` produced a read-only approval.
- Suggested fix: Match prohibited programs in command position and inspect nested command text only for tools that interpret it.

### [ ] GATE-31: Windows hook installation accepts paths the command shell splits
- Area: Review gates
- Severity: low
- Confidence: confirmed
- Location: `src/cli_subagents/agy_review/install.py:27`, `src/cli_subagents/agy_review/install.py:45`, `src/cli_subagents/runtimes/antigravity.py:644`
- Problem: Hook construction checks whitespace and double quotes. `subprocess.list2cmdline` leaves shell metacharacters in otherwise unquoted paths.
- Failure scenario: An editable install under a Windows folder named `R&D` passes validation. The generated hook command is split at the ampersand, so the gate fails to start when Antigravity invokes it.
- Suggested fix: Generate a shell-safe launcher path or reject shell-significant characters at setup with a precise diagnostic.

### [ ] AGY-32: Generated Codex configuration is invalid for non-BMP paths
- Area: Standalone Antigravity adapter
- Severity: low
- Confidence: confirmed
- Location: `adapters/antigravity/scripts/bootstrap_local.py:149`
- Problem: The TOML generator uses JSON string escaping. For characters outside the Basic Multilingual Plane, it emits surrogate-pair escapes that TOML rejects.
- Failure scenario: A valid workspace path containing an emoji produces a `codex-mcp.toml` that Python’s `tomllib` rejects with “Escaped character is not a Unicode scalar value.”
- Suggested fix: Emit UTF-8 scalar characters using TOML-compatible quoting and validate the generated document with `tomllib.loads()`.

### [ ] AGY-33: The final worker prompt exceeds the reported prompt limit
- Area: Standalone Antigravity adapter
- Severity: low
- Confidence: confirmed
- Location: `adapters/antigravity/mcp_server.py:348`, `adapters/antigravity/agy_adapter.py:103`
- Problem: The server validates and records prompt length before the adapter appends the mandatory execution contract.
- Failure scenario: A prompt accepted and recorded at 12,000 characters became 13,106 characters with the contract in a read-only check. The extra length varies with local paths.
- Suggested fix: Validate and record the fully assembled prompt immediately before launching AGY.

### [ ] AGY-34: The smoke test accepts an incorrect response
- Area: Standalone Antigravity adapter
- Severity: low
- Confidence: confirmed
- Location: `adapters/antigravity/mcp_server.py:765`, `adapters/antigravity/mcp_server.py:773`, `adapters/antigravity/mcp_server.py:425`
- Problem: The smoke test requests exactly `MCP_OK`, then adds the conflicting file-summary format and applies the generic nonempty-output success check.
- Failure scenario: A worker replying `I could not complete that request` with exit status zero passes the smoke test.
- Suggested fix: Request full output and require a successful exit with the exact cleaned sentinel.

### [ ] AGY-35: The executor-workspace test writes to the user’s real bridge state
- Area: Standalone Antigravity adapter
- Severity: low
- Confidence: confirmed
- Location: `adapters/antigravity/tests/test_executor_workspace.py:14`, `adapters/antigravity/broker_security.py:33`
- Problem: The test patches the token list but leaves the lease directory pointed at the real `LOCALAPPDATA`.
- Failure scenario: Running the documented adapter tests on Windows creates a persistent lock file under the user’s `Codex\antigravity-bridge\token-leases` directory, even on a machine without an adapter installation.
- Suggested fix: Redirect `LOCALAPPDATA` and the project workspace to temporary test directories before acquiring the lease.
