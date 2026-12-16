# OpenCode jobs: resume after connection errors, keep finished answers

Claim: connection and provider-server errors resume the job instead of ending it, and an answer that was already complete is no longer reported as an error.

| | |
|---|---|
| Machine | Windows 11, Python 3.12.10, 20 logical cores |
| Date | 2026-12-16 |
| Before | `9441a86` (0.2.87) |
| After | this branch's code commit (0.2.88) |
| Cost | none: recorded events and the fake CLI only |

## Recorded jobs, judged again

`replay.py` feeds the recorded events of this PC's OpenCode jobs (2026-12-10 to 12-16) to the parser of a source tree and prints counts. The events hold private task text, so they stay on the PC (`~/.cli-subagents/jobs`).

```text
before
  574  error -> error
 1021  success -> success
after
    7  error -> error
   89  error -> error, resumes (connection lost)
  478  error -> success
 1021  success -> success
```

The 478 all ended with a finished step (`reason: stop`) and a saved answer before OpenCode cancelled its web search form. Two more jobs with the same error were cut off before an answer and stay errors. 59 of the 89 connection losses were `ECONNREFUSED`: the local proxy they were told to use wasn't running.

"Resumes" means csa now tries again; whether a given job would have succeeded can't be known from its old events.

## One job that loses its connection

`measure.py` runs one fake OpenCode job that can't connect until the `on_limit` command has run, with `on_limit_for_errors = true`:

```text
before  {"outcome": "error", "attempts": 1, "hook_ran": false, "wall_seconds": 0.66}
after   {"outcome": "success", "attempts": 2, "hook_ran": true, "wall_seconds": 1.06}
```

## Tests

Full suite, 6 parallel parts: 1,908 tests, 6 failures, all `--version` checks in `test_startup_imports` because the version was raised while they ran; that module passes when run again. Antigravity adapter: 120 tests pass.

## Live run, 2026-12-16 20:23 (0.2.88)

A real free DeepSeek job started while the local proxy was down. After about 90 s of refused connections OpenCode gave up, the `on_limit` command restarted the proxy, and csa resumed the same conversation, which ended as `success` on the second attempt. The job's own warning:

```text
connection lost; on_limit succeeded, resuming (exit 0: already rotated after limit: active <exit>). The error was: opencode exited with status 1: ECONNREFUSED: Unable to connect. Is the computer able to access the url?
```

## Hidden errors (0.2.89)

Another live job at the same time didn't resume: it had cancelled a web search question earlier, and `opencode run` keeps only its first failure (`state.failure ??=` in `packages/cli/src/run/noninteractive.ts`, the same in v2.4.2 and v2.5.1). `replay.py` on the same days, two new successful jobs included:

```text
before (de9781a, 0.2.88)
    8  error -> error
   89  error -> error, resumes (connection lost)
  478  error -> success
 1023  success -> success
after (0.2.89)
    5  error -> error
   92  error -> error, resumes (connection lost)
  478  error -> success
 1023  success -> success
```

Tests for this step: `test_error_resume`, `test_opencode`, `test_capacity`, `test_on_limit_hooks` and `test_startup_imports`, 107 pass. The full suite wasn't repeated locally; GitHub's full run on 0.2.88 passed.

## Repeat

```bash
python docs/research/2026-12-16-error-resume/replay.py <src folder>
python docs/research/2026-12-16-error-resume/measure.py <src folder>
PYTHONPATH="src;tests" python -m unittest test_error_resume
```
