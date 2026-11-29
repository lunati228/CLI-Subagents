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
C:\\Users\\me\AppData\Local\Programs\Python\Python312\Lib\subprocess.py:1127: ResourceWarning: subprocess 23584 is still running
```

Run the adapter suite from `adapters/antigravity`.

```powershell
python -m unittest discover -s tests
```

```text
Ran 58 tests in 0.816s

OK (skipped=1)
```

## Further fixes from the job records (2026-12-01)

All 39 jobs in `~/.cli-subagents/jobs` since 0.2.54 was installed (2026-11-29 14:00) were read: `status.json` outcomes and the deny decisions in each `review.jsonl`. Only the job records were read. No real job was run.

| Finding | Evidence | Change |
| --- | --- | --- |
| Codex reviewers failed with "Code Mode is unavailable because code-mode host is disabled" | every `codex/gpt-6-luna@codex-2` call since 20261129-150142-0a96af, and `@primary` in 20261129-154239-93f171 and 20261129-165357-75ab67; with Haiku failing too, the gate denied `git status --short`, `Write-Output "hello"` and a `git commit` | `57e732c`: one more run with only `features.code_mode_host` allowed; any item other than a message, reasoning or an error still fails it |
| The Haiku reviewer exited 1 in every call since 2026-11-29 15:01 (`input_tokens` 0, cost 0). The log cut its JSON at 200 characters, before the reason | 20261129-150142-0a96af to 20261130-000947-fa6b8a | `c9e9e29`: the log now shows the result message. The cause itself is outside csa, most likely a usage limit on the login it uses |
| `update_steps` (agy's own task list) went to a reviewer 66 times, all approved, and was denied once when no reviewer answered | 20261129-165357-75ab67 | `f30c34b`: a safe tool |
| `git commit` in agy workers failed with "Author identity unknown", since HOME is the worker's folder | 20261128-030315-b5ff30, 20261128-031849-13ca70, 20261129-143510-d3fcec, 20261129-154239-93f171, 20261129-225217-54a739, 20261129-231905-4bc85a, 20261130-000947-fa6b8a, 20261130-124019-23bedd | `3e8347e`: the temporary home gets a `.gitconfig` that includes the user's git config files |

The Code Mode retry is checked with recorded Codex output only. A live reviewer call was not made.

Denials judged correct, unchanged: `schedule` creating a scheduled task (20261129-154239-93f171, persistence); `git -c include.path=~/.gitconfig commit` (20261129-143510-d3fcec, rule: git config can hold credentials); a commit overriding the author with a personal email address in a personal repo (same job). One reviewer denial in 20261129-143510-d3fcec of a commit with an inline identity override, and one in 20261129-225217-54a739 of a lock folder in another project's main checkout outside the job's workspaces, are reviewer judgment on the job's scope. The first came from the missing git identity, fixed above. The second needs the main checkout passed as an extra workspace when the job starts.

Not caused by csa, by the records: three Claude jobs at 16:26 lost before any attempt, started from an agy session and restarted successfully a minute later; Codex 20261130-122301-db0942 ended with Windows status 0x40010004 (process terminated from outside) and 20261130-122325-8d52e4 lost at the same time; 20261130-124019-23bedd hit its 1800 s timeout while waiting on its own `dotnet test`.

Regression tests added: `test_agy_review.CodexCodeModeTests`, `test_agy_review.ClaudeReviewerErrorTests`, `test_agy_review.RulesTests.test_agy_task_list_updates_need_no_reviewer`, `test_antigravity.AntigravityJobTests.test_git_in_a_worker_home_uses_your_git_identity`. Each failed against `c585bf8`. Blobs: `tests/test_agy_review.py` `48b5ba43d62d5943ac3df680cc0b85709f09fd1f`, `tests/test_antigravity.py` `69187570851ba1d0f4468b86c5b1f5bbf3734c9a`.

Full suite at `3e8347e`, 2026-12-01, same machine:

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -t tests
```

```text
Ran 1229 tests in 969.247s

OK (skipped=6)
C:\\Users\\me\AppData\Local\Programs\Python\Python312\Lib\subprocess.py:1127: ResourceWarning: subprocess 10512 is still running
```

```powershell
cd adapters/antigravity
python -m unittest discover -s tests
```

```text
Ran 58 tests in 1.772s

OK (skipped=1)
```
