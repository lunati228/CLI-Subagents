# Cross-platform CI repair

## Before

GitHub Actions tested release 0.2.67 at `1188e0f71abd675611578b934d66f9366043966e` on 2026-12-08. [Run 48092412583](https://github.com/lunati228/CLI-Subagents/actions/runs/48092412583)

The first failing push was `d38e345d60bafc4584c256150fb945d6f6db5339`, following the last passing push at `171f0b8824c65307a73706524e9026e85ac0527a`. The repair branch starts from release 0.2.68 at `eeea9f8879e51f38eebc6f7b019e1b79e9ef37d8`. [First failing run](https://github.com/lunati228/CLI-Subagents/actions/runs/46196686479), [last passing run](https://github.com/lunati228/CLI-Subagents/actions/runs/46184478371)

The failed-job log came from `gh run view 48092412583 --log-failed`. The supplied capture has SHA-256 `16e012c04b4e0540c8307db9978c857beec0fd102ed34b1654b2fb8c3ce56233`. The matrix ran `python -m unittest discover -s tests -t tests -v`. These are its `Ran` and `FAILED` lines with the step and timestamp fields removed. `unittest` counts failed subtests separately in `errors` and `failures`.

```text
core (windows-latest, 3.13) Ran 1371 tests in 840.261s
core (windows-latest, 3.13) FAILED (errors=1)
core (windows-latest, 3.11) Ran 1371 tests in 820.188s
core (windows-latest, 3.11) FAILED (errors=1)
core (ubuntu-latest, 3.13) Ran 1371 tests in 752.577s
core (ubuntu-latest, 3.13) FAILED (failures=32, errors=25, skipped=30)
core (ubuntu-latest, 3.11) Ran 1371 tests in 752.334s
core (ubuntu-latest, 3.11) FAILED (failures=32, errors=25, skipped=30)
core (macos-latest, 3.13) Ran 1371 tests in 788.591s
core (macos-latest, 3.13) FAILED (failures=32, errors=25, skipped=30)
core (macos-latest, 3.11) Ran 1371 tests in 833.957s
core (macos-latest, 3.11) FAILED (failures=32, errors=25, skipped=30)
```

The Windows adapter job reported `Ran 58 tests in 0.690s` and `OK`. [Adapter job log](https://github.com/lunati228/CLI-Subagents/actions/runs/48092412583/job/147569299545)

## Causes and fixes

| Failure in the Ubuntu 3.13 log | Cause and fix |
| --- | --- |
| 49 setup, update, and host-install reports | `SetupBase` used `<temp>/csa` for both the fake launcher and `CLI_SUBAGENTS_HOME` on POSIX. Some stack traces surfaced `NotADirectoryError` directly. Others showed the fake plugin commands succeeding before setup failed to update settings, context, or MCP registration. The launcher now lives in `<temp>/bin`, and the config home keeps its original path. |
| 2 sandbox config errors | A `C:/…` fixture counted as a relative path on POSIX. Both round trips now use an absolute temporary path and keep the path and validation assertions. |
| 1 quarantine error test | Windows uses `Path.rename`, which calls `os.rename`. POSIX calls `os.rename` with names relative to a pinned directory descriptor. The test injects the failure at `os.rename` for both forms and still checks that recovery moves the blocked item and that the second item was quarantined. |
| 2 Windows path checks | The reparse-point test enabled the Windows flag while still using the POSIX `os.path` implementation. The worktree test treated a POSIX `//` path as Windows UNC. Only the reparse-point and UNC cases now skip outside Windows. The unverified local worktree cases still run on all platforms. |
| 2 reviewer argv mismatches | Reviewer setup canonicalizes the executable. CI's `python` symlink resolved to `python3.13` in the Ubuntu 3.13 log. The tests now compare the exact resolved executable and retain exact argument checks. |
| 1 OpenCode admission error on every OS | The test mocked an adapter instance that job admission replaced with a fresh one. Setting the command override to `tests/fake_opencode.py` supplies the fake to every instance. Removing OpenCode from PATH reproduced the original `ValueError` on Windows. The fixed test passed with all four agent CLIs absent from PATH. |

The added Windows-only skips are `PathsTests.test_windows_reparse_point_to_network_share_rejected_before_realpath` and `PolicyTests.test_network_worktree_git_targets_are_never_resolved`. The second was split out of the existing worktree test so its portable assertions still run on POSIX.

## Local Windows verification

A Windows 11 PC, Python 3.12.10, 2026-12-08. Revision `799c7750dd6eca47ca5a36fba60c782bbeaf231a`.

The restricted tool shell blocked Windows link creation in the fake-worker fixtures. `AntigravityJobTests.test_job_runs_on_the_signed_in_account` reproduced the failure there and passed in the same worktree with normal filesystem permissions. The verification runs below used normal filesystem permissions.

Core command, from the worktree root. PATH entries containing `claude`, `codex`, `agy`, or `opencode` were removed for this process. `Get-Command` confirmed that none of the four resolved before the suite started. Git and Node remained available.

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -t tests
```

```text
Ran 1375 tests in 992.199s
OK (skipped=6)
```

Adapter command, from `adapters/antigravity`.

```powershell
$env:PYTHONPATH = '../../src;.'
python -m unittest discover -s tests
```

```text
Ran 58 tests in 1.580s
OK (skipped=1)
```

The adapter suite skipped `ReviewGateTests.test_denies_resolved_symlink_alias_to_agent_configuration` because the local test process lacked permission to create a directory symlink (`WinError 1314`).

## CI after push

GitHub Actions run 48105601677 on `19ff19f` (merge of `ci-green`), 2026-12-08. Raw lines from `gh run view 48105601677 --log`:

```
antigravity: Ran 58 tests in 0.638s / OK
core (macos-latest, 3.11): Ran 1375 tests in 844.578s / OK (skipped=32)
core (macos-latest, 3.13): Ran 1375 tests in 783.736s / OK (skipped=32)
core (ubuntu-latest, 3.11): Ran 1375 tests in 751.241s / OK (skipped=32)
core (ubuntu-latest, 3.13): Ran 1375 tests in 759.189s / OK (skipped=32)
core (windows-latest, 3.11): Ran 1375 tests in 794.320s / OK
core (windows-latest, 3.13): Ran 1375 tests in 835.083s / FAILED (errors=1)
```

Linux and macOS went from 57 failures each to 0. The one Windows 3.13 error was a timing flake, not one of the
original failures: `test_messages.test_worker_server_lists_only_worker_tools_and_pings_progress` raised `StopIteration`
because `mcp_server.serve()` waits only 5 s at end of input for calls still running, and the test's job takes 3 s plus
start-up. On a slow runner the reply to `subagent_wait` came after `serve()` returned. Fix: the wait is now
`mcp_server.SHUTDOWN_JOIN_SECONDS` (still 5 s in production) and the test raises it to 60 s. `test_messages` passes
locally (7 tests OK). The next CI run's result is in the commit after this one, or in `gh run list --branch main`.
