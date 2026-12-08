# Windows test flake reproductions

Measured on 2026-12-08 on `the test PC`, Windows 11 build 26300,
Python 3.12.10, 20 logical CPUs. Baseline `627d740` (0.2.66).
Fixes tested through `a9b7cd2` on `flaky-tests`:

| Commit | Change |
|---|---|
| `4d391f4` | Synchronize the streaming assertions with the runner |
| `668da3b` | Shorten long fixture paths and reap detached test runners |
| `ec2c021` | Consolidate rename coverage and retry transient quarantine locks |
| `a9b7cd2` | Contain relay shell processes and allow measured cold-start time |

## What failed

- **Live events.** The eight-second wait included a cold detached runner and
  fake Codex launch. Under contention the wait expired before the first event.
  The test now drives the runner directly and independently reads the event file
  when the runner handles the first line. The fake waits for that read before
  exiting. The late-output test now releases its last line when the pump polls
  the exited process. An earlier load failure was recorded in the
  [nested-worktree test run](../2026-12-01-nested-worktree-roots/README.md).
- **Protected-name renames.** A full run of the old rename loop hit
  `TimeoutExpired` on `.windsurf`. Killing the wrapper left its running request,
  policy and recovery record behind, which later subtests found in the shared
  requests directory. Combining the names into one CLI invocation still failed
  6/50 at the 20-second wrapper deadline. The final test uses one direct launcher
  transaction with the fake backend and checks every name, payload and diagnostic.
  The other launcher tests cover the CLI wrapper and exit code 125.
- **Quarantine locking.** Independently, holding a normal read handle on the
  staged payload blocked the directory rename with `WinError 5`. The real lock
  regression closes the handle after the first failed rename. The launcher
  retries the Windows rename for up to four 50 ms intervals while keeping the
  parent directories pinned. A persistent failure retains the recovery record.
  Windows delete sharing governs rename access. [Microsoft CreateFileW documentation](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew#parameters)
- **Relay shells.** With 50 two-test invocations sharing one CPU, 44 hit the
  20-second shell deadline. One successful repeat measured a PowerShell call
  at 35.12 s. The instrumented repeat below measured 34.67 s across 50 calls,
  so the test allows 60 s per shell. It captures output through files and
  reuses `worker_process` to kill the entire process tree on a timeout.
  CPython's Windows `subprocess.run` timeout kills the immediate child and
  calls `communicate` again, which can wait for a surviving child that inherited
  the pipes. [CPython subprocess implementation](https://github.com/python/cpython/blob/v3.12.10/Lib/subprocess.py#L548-L568), [Microsoft Job Objects documentation](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
- **Watch/peek and cleanup.** With `LongPathsEnabled=0`, the long managed
  `TEMP` path occurred twice in the fake Claude transcript path and exceeded
  MAX_PATH. The fake raised `FileNotFoundError` on transcript creation. The
  fixture chooses the shorter checkout path when the default Windows temp
  parent is long. A terminal job status also preceded teardown of the detached
  runner's `Popen`. CPython warns before polling a `Popen` with an unset
  return code. Fixture cleanup now waits on the processes it started before
  deleting their log directory. [Microsoft path limits](https://learn.microsoft.com/en-us/windows/win32/fileio/maximum-file-path-limitation), [CPython Popen destructor](https://github.com/python/cpython/blob/v3.12.10/Lib/subprocess.py#L1118-L1133)

The fixes reuse the repository's process-tree owner and Windows rename retry
pattern in `fsutil`. The docs and CPython source confirmed the behavior of
those APIs.

## Stress runs

The [stress script](stress.py) takes the case, repetition count and number of
parallel test processes. The measured Windows copy has SHA-256
`cd58bf3c5040d4d3ea61977d5ab3b07780587141ff63be58872ea1bf29c60ff4`.
Git stores LF line endings with SHA-256
`05936624586ce9531d5fb62ece42df4633de318a6ca09bbe932bb34ad0e72e0a`.
A failure is one nonzero unittest invocation.

| Case | Load | Before | After |
|---|---|---:|---:|
| Live events | 6 parallel, 4 logical CPUs | 5/12 failed, 12 warnings | 0/50 failed, 0 warnings |
| Rename request | 6 parallel, 4 logical CPUs | 0/12 in the isolated repeat. One targeted run under additional load timed out and then failed later subtests. The single-wrapper intermediate version failed 6/50 under load. | 0/50 failed, 0 warnings |
| Quarantine open-file regression | 4 parallel, default affinity | 50/50 failed | 0/50 failed, 0 warnings |
| Historical Bash and PowerShell relay cases | 50 parallel, 1 logical CPU | 44/50 failed | 0/50 failed, 0 warnings |
| Watch/peek command-line cases | 4 parallel, long managed `TEMP` | 50/50 failed, 50 warnings | 0/50 failed, 0 warnings |

Run from the root of the worktree. The lock baseline includes the new test
without the launcher fix. The affinity masks were the same before and after.
Other concurrent load varied between runs.

```powershell
$stress = 'docs/research/2026-12-08-flaky-tests/stress.py'
$env:CSA_STRESS_CORES = '4'
python $stress live 12 6
python $stress live 50 6
python $stress rename 12 6
python $stress rename 50 6
$env:CSA_STRESS_CORES = '1'
python $stress relay-pair 50 50
Remove-Item Env:CSA_STRESS_CORES
python $stress lock 50 4
python $stress watch 50 4
```

The relay runs used the native Windows session. In the Codex sandbox, even
`bash --noprofile --norc -c 'printf hello'` returned `0xC0000142` with empty
output. All 12 relay tests passed in the native session before saturation.
This DLL initialization failure is independent of the reproduced deadline.
[Microsoft NTSTATUS reference](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-erref/596a1078-e883-4972-9bbc-49e60bebca55), [Codex Windows sandbox issue](https://github.com/openai/codex/issues/46412)

### Output excerpts

```text
live: 5/12 failed; 12 resource warnings
AssertionError: condition did not become true before timeout
ResourceWarning: subprocess 1856 is still running
live: 0/50 failed; 0 resource warnings

rename: 6/50 failed; 0 resource warnings
subprocess.TimeoutExpired: Command [...] timed out after 20 seconds
rename: 0/50 failed; 0 resource warnings

lock: 50/50 failed; 0 resource warnings
AssertionError: True is not false : ... could not quarantine ... [WinError 5] Access is denied
lock: 0/50 failed; 0 resource warnings

relay-pair: 44/50 failed; 0 resource warnings
subprocess.TimeoutExpired: Command [...] timed out after 20 seconds
relay-pair: 0/50 failed; 0 resource warnings
bash: 150 calls, max 6.03s
powershell: 50 calls, max 34.67s

watch: 50/50 failed; 50 resource warnings
watch: 0/50 failed; 0 resource warnings
```

## Targeted test files

```powershell
$env:PYTHONPATH = 'src'
python -Wd -m unittest discover -s tests -t tests -p test_runner_robustness.py
python -Wd -m unittest discover -s tests -t tests -p test_command_sandbox.py
python -Wd -m unittest discover -s tests -t tests -p test_relay_shells.py
python -Wd -m unittest discover -s tests -t tests -p test_watch_peek.py
python -Wd -m unittest discover -s tests -t tests -p test_relay_input.py
python -Wd -m unittest discover -s tests -t tests -p test_lifecycle.py
python -Wd -m unittest discover -s tests -t tests -p test_review_round4.py
python -Wd -m unittest discover -s tests -t tests -p test_core.py
```

| File | Final result | Time |
|---|---:|---:|
| `test_runner_robustness.py` | 29 OK | 43.210 s |
| `test_command_sandbox.py` | 57 OK | 21.449 s |
| `test_relay_shells.py` | 12 OK | 78.549 s |
| `test_watch_peek.py` | 22 OK | 35.761 s |
| `test_relay_input.py` | 28 run, 1 skipped | 43.371 s |
| `test_lifecycle.py` | 39 OK | 67.546 s |
| `test_review_round4.py` | 11 OK | 16.881 s |
| `test_core.py` | 29 OK | 21.994 s |

The full suite is reserved for the manager. A separate, unchanged command
sandbox PowerShell integration test timed out at its ten-second deadline
when the targeted file ran alongside the one-CPU stress. The standalone
targeted run passed all 57 tests.

## OpenCode identity cleanup follow-up

Measured on the same Windows machine and Python version on 2026-12-08.
Before `ec89016`, the identity test closed its setup connection, but
`opencode_settings()` left the read-only SQLite connection open. SQLite's
connection context manager handles transactions. Closing the connection takes
an explicit `close()` or `contextlib.closing()`. The old `TempHome` used
`ignore_cleanup_errors=True`, so the open handle went unnoticed until
`668da3b` enabled strict cleanup. The lookup now closes the connection as
soon as it reads the rows. [Python sqlite3 connection context managers](https://docs.python.org/3.12/library/sqlite3.html#how-to-use-the-connection-context-manager)

At `f84f317`, the complete identity file failed once and the individual
OpenCode case failed in three out of three fresh Python processes. Each
failure came from `tempfile` calling `shutil.rmtree` during cleanup.

```text
ERROR: test_opencode_model_and_variant_from_its_session_store (test_identity.IdentityFollowTests.test_opencode_model_and_variant_from_its_session_store)
PermissionError: [WinError 32] The process cannot access the file because it is being used by another process: '...\\user\\.local\\share\\opencode\\opencode.db'
Ran 11 tests in 17.454s
FAILED (errors=1)
```

```powershell
$env:PYTHONPATH = 'src'
1..10 | ForEach-Object {
    python -m unittest discover -s tests -t tests -p "test_identity.py"
}
```

All ten identity runs passed, for 110 passing test executions. The final
run reported:

```text
Ran 11 tests in 16.767s
OK
Identity failures: 0 of 10 runs
```

The eight targeted files above also passed on `ec89016` in the native Windows
session with `-Wd`. Across those files, 226 tests passed and one was skipped.

| File | Tests run | Time |
|---|---:|---:|
| `test_runner_robustness.py` | 29 | 41.882 s |
| `test_command_sandbox.py` | 57 | 25.017 s |
| `test_relay_shells.py` | 12 | 8.004 s |
| `test_watch_peek.py` | 22 | 25.512 s |
| `test_relay_input.py` | 28, including 1 skip | 5.315 s |
| `test_lifecycle.py` | 39 | 70.249 s |
| `test_review_round4.py` | 11 | 17.324 s |
| `test_core.py` | 29 | 23.526 s |
