# csa read commands: start-up time

Date 2026-12-08. Machine: a Windows 11 PC, Python 3.12.10. Base commit 43ec166 (branch `csa-startup`).

## Cause

Every `csa` call is a new Python process, so each module imported at start-up is paid on every call. `cli.py`
imported `setup`, `tools`, `accounts`, `jobs`, `usage_view` and `sync` at the top, and those pulled in
`openrouter` (urllib.request, http.client, ssl, email: ~50-70 ms), the runtime adapters (`runtimes.antigravity`,
`codex`, `claude`, with `sync`, `mcp_translate`, `agy_review`) and `importlib.resources` (~40 ms). `peek` and
`job_cost` imported the Antigravity and Codex adapters for one regex and one helper. `csa --version` paid for all of it.
`python -c pass` is 25-50 ms, so nearly the whole cost was imports. The pip `csa.exe` launcher adds about 7 ms
(installed 0.2.68, `--version`: `csa.exe` median 327 ms, `python -m cli_subagents` median 320 ms, n=10).

## Fix (commit "perf(cli): import setup, OpenRouter and runtimes only where used")

- `cli.py` imports `accounts`, `jobs`, `setup`, `spend`, `sync`, `tools`, `usage_view` inside the commands that use
  them. `ToolError` moved to `errors.py` and the two parser defaults to `constants.py` (both re-exported by their old
  modules), so the parser needs neither `tools` nor `follow`.
- `openrouter`, `claude_usage` and `AntigravityRuntime` are imported inside the functions in `limits`, `usage_view`
  and `tools` that use them. `importlib.resources` is imported inside `rules` and `context`'s template readers.
- `EFFORT_SUFFIX_RE` moved to `runtimes/base.py`; `job_cost` imports `find_rollout` only for Codex jobs.
- Behaviour is unchanged. One test patch target moved (`usage_view.AntigravityRuntime` to
  `runtimes.antigravity.AntigravityRuntime`, the same class).

## Measuring

`scripts/bench_startup.py --src before=<tree> --src after=<tree> --importtime` builds a temp `CLI_SUBAGENTS_HOME`
(30 fake jobs made with `jobs.create_job(start=False)`: 25 finished with 300-line `events.jsonl`, 5 active with
3000-line ones and this process as their runner; half carry the session id used by `--session`), then runs each
command 10 times, alternating the trees so background load hits both. `before` is `git archive 43ec166 src`. It never
reads `~/.cli-subagents`. Raw output: `raw-ab-run2.txt` (quiet PC) and `raw-ab-run1.txt` (about 56 Python processes
running from other agents, medians 2-5x higher, kept for honesty).

Run 2, median / p90 in ms, n=10:

| command | before | after |
|---|---|---|
| `--version` | 736 / 1152 | 257 / 384 |
| `jobs --json` | 801 / 1287 | 392 / 784 |
| `jobs --json --all` | 742 / 1017 | 397 / 453 |
| `jobs --json --all --session` | 592 / 743 | 262 / 618 |
| `peek <job> --json` | 497 / 533 | 213 / 265 |
| `usage --json --cached` | 504 / 594 | 210 / 421 |
| `status <job>` | 489 / 759 | 265 / 329 |
| `result <job>` | 479 / 586 | 242 / 313 |

Both targets (`jobs --json --all`, `peek --json` under 500 ms) are met; `jobs --json --all` median 397 ms is closest
to the line. What is left is `config`, `fsutil`, `follow`, `jobs`, `limits`, `accounts` plus stdlib
(`dataclasses`, `tomllib`, `subprocess`, `json`, `argparse`).

## Active-only `jobs --json` slower than `--all`

On the seeded data the gap is not stable (run 2: 392 vs 397 ms after, 801 vs 742 before). The cost that exists only for
active jobs is real: `_job_row` reads each active job's whole `events.jsonl` and decodes every event (heartbeat and
cost need the stream), while finished jobs only decode the few lines holding token counts. Liveness checks are cheap
(ctypes `OpenProcess`, no subprocess, no lock). The owner's 1.8-2.8 s was most likely long event files of live jobs
on a loaded PC. Not changed: it needs a tail-read or an incremental cache of the heartbeat, which alters cost accounting.

## Tests

`tests/test_startup_imports.py` runs each read command in a subprocess and fails if `setup`, `openrouter`, `sync`,
`mcp_translate`, `agy_review`, the runtime adapters, `urllib.request` or `http.client` got loaded (it also checks the
probe does see them for `csa usage --json`). Passing, one module at a time, `PYTHONPATH=src python -m unittest discover
-s tests -t tests -p "<module>.py"`: test_startup_imports 2, test_antigravity_usage 4, test_json_feeds 18,
test_watch_peek 22, test_openrouter_cap 15, test_job_visibility 6, test_follow_view 1, test_limits 23,
test_exit_codes 20, test_core 29, test_always_resume 15.

Prior art: none needed (standard lazy-import practice; `python -X importtime` finds the offenders).
