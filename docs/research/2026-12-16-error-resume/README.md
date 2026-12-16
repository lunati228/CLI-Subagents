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

No live OpenCode job was run through a real proxy for this.

## Repeat

```bash
python docs/research/2026-12-16-error-resume/replay.py <src folder>
python docs/research/2026-12-16-error-resume/measure.py <src folder>
PYTHONPATH="src;tests" python -m unittest test_error_resume
```
