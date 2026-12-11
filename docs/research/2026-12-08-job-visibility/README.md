# Worker job visibility

## Root cause and fix

The worker's job ID was already available as `CLI_SUBAGENTS_JOB_ID`. Antigravity's per-job [MCP entry](../../../src/cli_subagents/runtimes/base.py) supplies it explicitly. The [Codex adapter](../../../src/cli_subagents/runtimes/codex.py) forwards it to the worker's MCP server, and the [Claude adapter](../../../src/cli_subagents/runtimes/claude.py) sets it in the worker environment. The [MCP server](../../../src/cli_subagents/mcp_server.py) used to dispatch those requests without the caller's job ID.

[Job creation](../../../src/cli_subagents/jobs.py) already stores the caller's ID in the helper's `parent_job` field. The [desktop session feed](../../../src/cli_subagents/peek.py) already uses that relationship to find nested helpers. The MCP server now passes its caller's ID to the job tools, which check the same relationship before reading or changing a job. Listing applies the check before the limit, and wait validates the whole batch before reading job statuses. The CLI and main-session MCP entry points keep their existing behavior.

The existing job records and session feed provided the pattern for this fix.

## Decisions to confirm

- If a manager continues a helper outside the worker's subtree, that worker gets an error when it tries to follow the continuation. Its list and peek omit the outside continuation link.
- A missing or unreadable intermediate job record prevents the server from verifying ancestry, so it denies access.

## Verification

December 8, 2026 on the test PC, Windows NT 10.0.26300, Python 3.12.10. Base commit `68bf5b0`, fix commit `ee2500e149e22fbeeb6da9e25dff35d18a54d052`. The inputs were temporary job records and the repository's fake CLIs. No live jobs were started.

The regression fixture is [test_job_visibility.py](../../../tests/test_job_visibility.py), SHA-256 `fa3ba7e9423f0bbe1900bec599fc44208fb8c164890e163a8177620ebf92f3f3`. To verify the failure, I archived the base commit's `src` into a temporary directory, pointed `PYTHONPATH` to that directory's `src`, and ran the same fixture from this checkout. The baseline erroneously returned the two newest jobs, including a sibling and its helper.

```text
AssertionError: Lists differ: ['z-siblings-helper', 'z-sibling'] != ['helper', 'grandhelper']
----------------------------------------------------------------------
Ran 6 tests in 1.832s

FAILED (failures=61)
```

For the fixed code I ran the targeted tests from the repository root with this command for each pattern in the results below.
The successful link setup required running the fake-CLI suites outside the Windows command sandbox. The nine modules ran 134 tests, with 131 passes, two skips, and one error reproduced on the base commit. The manager is running the full suite.

```powershell
$env:PYTHONPATH = 'src'
python -m unittest discover -s tests -t tests -p '<pattern>'
```

```text
test_job_visibility.py
......
----------------------------------------------------------------------
Ran 6 tests in 1.332s

OK
test_json_feeds.py
...............
----------------------------------------------------------------------
Ran 15 tests in 28.226s

OK
test_watch_peek.py
......................
----------------------------------------------------------------------
Ran 22 tests in 45.180s

OK
test_messages.py
----------------------------------------------------------------------
Ran 7 tests in 59.963s

FAILED (errors=1)
test_agy_helpers.py
..........
----------------------------------------------------------------------
Ran 10 tests in 176.284s

OK
test_core.py
.............................
----------------------------------------------------------------------
Ran 29 tests in 35.861s

OK
test_codex.py
s..............
----------------------------------------------------------------------
Ran 15 tests in 49.173s

OK (skipped=1)
test_audit_fixes.py
..................s.........
----------------------------------------------------------------------
Ran 28 tests in 16.534s

OK (skipped=1)
test_resume_alive.py
..
----------------------------------------------------------------------
Ran 2 tests in 4.276s

OK
```

`test_worker_server_lists_only_worker_tools_and_pings_progress` raised `StopIteration` when it looked for the final MCP reply. The test hit the same error when I ran just that case on the base commit by adding `-k pings_progress` to the discovery command for `test_messages.py`.

```text
    final = next(line for line in lines if line.get("id") == 2)
StopIteration

----------------------------------------------------------------------
Ran 1 test in 8.273s

FAILED (errors=1)
```
