# Antigravity setup lock regression

2026-11-29 · Windows (build 26300), Python 3.12.10. All tests used fake CLIs and temporary homes.

In 0.2.54, a second Antigravity job on `primary` could fail before launch with `TimeoutError: timed out waiting for lock antigravity-home-<hash>.lock`. Commit `71bde95` held the physical account home's setup lock until the runner finished the worker attempt. It closed RT-4 by preventing an override or `accounts sync` from replacing the account-wide MCP file while a worker could still load it. This also serialized jobs that had separate account slots.

Each managed attempt now has a temporary home with its own MCP config and hooks. The lock covers persistent account setup and is released before launch. Directory links keep the login and conversation state in the account's existing folder. A setup lock timeout records `no_account` before launch. With failover enabled, the runner excludes that account and can transfer a resumed conversation to the next available account.

Antigravity loads global MCP servers from `~/.gemini/config/mcp_config.json`. [Antigravity MCP documentation](https://antigravity.google/docs/mcp?app=antigravity)

The tests cover a two-slot account, a one-slot override with an overlapping account sync, and a lock timeout that moves a resume to a second account. The first fake worker reads its MCP config after the second worker and sync complete. The assertion checks both workers' job IDs and translated MCP server lists.

The regression inputs are in this commit. Git blob IDs from `git hash-object` are below.

| File | Blob |
| --- | --- |
| `tests/fake_agy.py` | `925a268147a7fba52992541d8d9f6c99830611bd` |
| `tests/test_agy_gate.py` | `7e5f685c65c70885951a9cedaa17949c6f7186e3` |
| `tests/test_antigravity.py` | `496ff0319c4e62ee6b93c964aa0ea11b2e8a9bfa` |
| `tests/test_antigravity_transfer.py` | `961f8345a06b259d7089559c4130e2359dc1e0e2` |

## Test output

The three regression tests were first run against the implementation at `64463f8`, with a zero-second wait on the held lock. The second worker in each overlap case and the resume failed before launch on the held account lock.

```powershell
$env:PYTHONPATH = 'src;tests'
python -m unittest `
  test_antigravity.AntigravityJobTests.test_two_workers_run_concurrently_with_two_account_slots `
  test_antigravity.AntigravityJobTests.test_override_and_account_sync_cannot_change_a_workers_mcp_config `
  test_antigravity_transfer.CrossAccountResumeTests.test_setup_lock_timeout_resumes_on_the_other_account
```

```text
Ran 3 tests in 5.603s

FAILED (failures=3)
```

```powershell
$env:PYTHONPATH = 'src;tests'
python -m unittest test_antigravity test_antigravity_transfer test_agy_gate test_runner_robustness test_opencode_reviewer
```

```text
Ran 156 tests in 118.793s

OK
```

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -t tests
```

```text
Ran 1222 tests in 660.938s

OK (skipped=6)
C:\Users\JOBS\AppData\Local\Programs\Python\Python312\Lib\subprocess.py:1127: ResourceWarning: subprocess 23584 is still running
```

Run the adapter suite from `adapters/antigravity`.

```powershell
python -m unittest discover -s tests
```

```text
Ran 58 tests in 0.816s

OK (skipped=1)
```
