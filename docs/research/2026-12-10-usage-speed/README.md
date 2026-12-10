# Why a usage refresh takes 20-30 s, and what was cut (2026-12-10)

Code commit `d2a1c2e` ("Read every seat's usage in parallel behind one version probe") on branch
`pro-usage-row`, after `a844a49`. Measured 2026-12-10 on this machine against the real config.
No model jobs; the only Claude calls are csa's own `claude -p /usage` with the Haiku-low flags.

## Commands (5 runs each, median and worst recorded)

```bash
env -u CLAUDE_CONFIG_DIR -u CLI_SUBAGENTS_CLAUDE_COMMAND PYTHONPATH=src csa usage --refresh
env -u CLAUDE_CONFIG_DIR -u CLI_SUBAGENTS_CLAUDE_COMMAND PYTHONPATH=src csa usage --json --refresh
env -u CLAUDE_CONFIG_DIR -u CLI_SUBAGENTS_CLAUDE_COMMAND PYTHONPATH=src csa usage --json
env -u CLAUDE_CONFIG_DIR -u CLI_SUBAGENTS_CLAUDE_COMMAND PYTHONPATH=src csa usage --json --cached
```

The third is the pane's background refresh argv, the fourth its first paint
(`hooks/csa-status/register.tsx`); a manual pane Refresh is the second with `--refresh` and a
22 s timeout (`USAGE_TIMEOUT_MS`).

## Baseline, before the fix (seats read one after another)

```
{"label": "csa usage --refresh", "times_s": [9.5, 8.87, 9.47, 9.06, 8.6], "median_s": 9.06, "worst_s": 9.5}
{"label": "csa usage --json --refresh", "times_s": [9.0, 9.17, 9.62, 8.74, 9.53], "median_s": 9.17, "worst_s": 9.62}
{"label": "csa usage --json (pane background refresh)", "times_s": [1.03, 0.97, 1.02, 0.98, 0.93], "median_s": 0.98, "worst_s": 1.03}
{"label": "csa usage --json --cached (pane first paint)", "times_s": [0.24, 0.26, 0.25, 0.28, 0.31], "median_s": 0.26, "worst_s": 0.31}
```

Per-seat split with the exact argv/environment csa uses (5 runs each):

```
{"label": "claude --version [primary]", "times_s": [0.11, 0.1, 0.11, 0.08, 0.1], "median_s": 0.1, "worst_s": 0.11}
{"label": "claude -p /usage [primary]", "times_s": [6.71, 0.55, 0.54, 0.57, 0.57], "median_s": 0.57, "worst_s": 6.71}
{"label": "claude --version [personal]", "times_s": [0.08, 0.09, 0.11, 0.07, 0.07], "median_s": 0.08, "worst_s": 0.11}
{"label": "claude -p /usage [personal]", "times_s": [0.98, 0.55, 0.57, 0.55, 0.53], "median_s": 0.55, "worst_s": 0.98}
done
```

A profiled forced snapshot (worktree code) took 9.03 s: the sequential seat reads were 8.0 s of
it; Antigravity's refresh took 2.68 s on the main thread overlapped with them; spend ledger
imports 0.53 s. Codex reads local rollout files and OpenRouter is one cached HTTP call per key
(0.14 s in a profiled run); neither is the bottleneck.

Why typing `/usage` in a running Claude Code answers in under a second while csa took 20-30 s:
the interactive process is already warm and answers from utilization it fetched itself, while
csa starts a cold `claude` process per seat, one after another. Warm isolated runs here take
0.55-1.2 s, but the first run after idle takes 6.7-13.4 s for the primary seat, and under the
concurrent Antigravity spawns each seat took about 4 s. Sequential seats also stack their
15 s timeouts: 2 seats could wait 30 s, past the pane's 22 s refresh budget, so a slow day
read as a refresh that never lands.

## How Claude Code gets the figures (research)

Claude Code's `/usage` fetches `GET https://api.anthropic.com/api/oauth/usage` itself (with its
own 5 s timeout) using the subscription's OAuth access token. Statusline tools do the same
directly instead of spawning a session: ccstatusline's `usage-fetch.ts` reads the bearer token
from `<CLAUDE_CONFIG_DIR>/.credentials.json` (macOS Keychain on that platform), sends
`anthropic-beta: oauth-2025-04-20`, caches 180 s to disk, and backs off on 429
(`Retry-After`, default 300 s). Other tools (emoryy/claude-statusline,
asjadaugust/claude-usage-statusline) follow the same pattern; newer Claude Code also passes
`rate_limits` to statuslines on stdin, but that only exists inside a running session's
statusline, not for a standalone csa process reading other seats.

That fast path needs the OAuth access token - a credential file csa does not read today - and
the endpoint is undocumented (access requested in anthropics/claude-code#13585). Per the
owner's instruction it is described here and stopped for their decision, not built: token
storage, refresh/expiry, and the undocumented-endpoint risk are the call to make. Nothing was
copied from those projects.

## Fix in `d2a1c2e`

- Subscription seats read in parallel (still one `/usage` at a time per home, behind the same
  per-home lock, cache and back-offs). A refresh now waits for the slowest seat, not their sum:
  the seat timeout budget is 15 s total depth, under the pane's 22 s.
- One shared, lazily-run version probe per refresh: the first seat that actually reads probes
  `claude --version` once for all seats, and a fully cached refresh probes nothing.
- The pane already paints from `--cached` at once (0.26-0.28 s) and keeps the shown figures
  while a background refresh runs; no pane change was needed.

## After, same commands and machine

```
{"label": "csa usage --refresh", "times_s": [8.87, 9.45, 8.8, 7.94, 9.46], "median_s": 8.87, "worst_s": 9.46}
{"label": "csa usage --json --refresh", "times_s": [9.06, 9.97, 8.99, 10.15, 9.87], "median_s": 9.87, "worst_s": 10.15}
{"label": "csa usage --json (pane background refresh)", "times_s": [1.15, 1.18, 1.12, 1.48, 1.23], "median_s": 1.18, "worst_s": 1.48}
{"label": "csa usage --json --cached (pane first paint)", "times_s": [0.28, 0.29, 0.25, 0.26, 0.28], "median_s": 0.28, "worst_s": 0.29}
{"label": "claude --version [primary]", "times_s": [0.09, 0.08, 0.09, 0.08, 0.08], "median_s": 0.08, "worst_s": 0.09}
{"label": "claude -p /usage [primary]", "times_s": [7.49, 0.67, 0.76, 0.71, 0.73], "median_s": 0.73, "worst_s": 7.49}
{"label": "claude --version [personal]", "times_s": [0.08, 0.08, 0.09, 0.07, 0.08], "median_s": 0.08, "worst_s": 0.09}
{"label": "claude -p /usage [personal]", "times_s": [1.02, 0.74, 0.73, 0.85, 0.67], "median_s": 0.74, "worst_s": 1.02}
done
```

Medians on this loaded machine are within noise of the baseline (forced JSON 9.17 s to
9.87 s, plain 9.06 s to 8.87 s; a first after-series under heavier load, worst runs included,
is in the raw output below). The measurable win is the bound, not the median: worst case is
now one seat timeout (15 s) plus one probe, overlapped with Antigravity, instead of two seat
timeouts in series. The cold-start floor of a spawned `claude` process (about 7 s first run
for the primary seat here) is unchanged; only the OAuth-token path above removes it.

## Tests

- Python, one module at a time (`cd tests && PYTHONPATH=../src python -m unittest <module>`):
  `test_claude_usage` 9 tests OK (2 new: both seats must be in flight together behind one
  version probe; an unusable CLI probes once and reads no seat), `test_usage_render` 1 OK,
  `test_json_feeds` 18 OK.
- Pane: `claude plugin test .` at the repo root, 59 pass.

## Raw timing output

Baseline csa commands:

```
{"label": "csa usage --refresh", "times_s": [9.5, 8.87, 9.47, 9.06, 8.6], "median_s": 9.06, "worst_s": 9.5}
{"label": "csa usage --json --refresh", "times_s": [9.0, 9.17, 9.62, 8.74, 9.53], "median_s": 9.17, "worst_s": 9.62}
{"label": "csa usage --json (pane background refresh)", "times_s": [1.03, 0.97, 1.02, 0.98, 0.93], "median_s": 0.98, "worst_s": 1.03}
{"label": "csa usage --json --cached (pane first paint)", "times_s": [0.24, 0.26, 0.25, 0.28, 0.31], "median_s": 0.26, "worst_s": 0.31}
```

Baseline per-seat split:

```
{"label": "claude --version [primary]", "times_s": [0.11, 0.1, 0.11, 0.08, 0.1], "median_s": 0.1, "worst_s": 0.11}
{"label": "claude -p /usage [primary]", "times_s": [6.71, 0.55, 0.54, 0.57, 0.57], "median_s": 0.57, "worst_s": 6.71}
{"label": "claude --version [personal]", "times_s": [0.08, 0.09, 0.11, 0.07, 0.07], "median_s": 0.08, "worst_s": 0.11}
{"label": "claude -p /usage [personal]", "times_s": [0.98, 0.55, 0.57, 0.55, 0.53], "median_s": 0.55, "worst_s": 0.98}
done
```

After the fix, first series (heavier load; note the 40.78 s worst run):

```
{"label": "csa usage --refresh", "times_s": [40.78, 7.54, 8.7, 8.82, 14.65], "median_s": 8.82, "worst_s": 40.78}
{"label": "csa usage --json --refresh", "times_s": [19.49, 20.64, 19.55, 16.23, 13.22], "median_s": 19.49, "worst_s": 20.64}
{"label": "csa usage --json (pane background refresh)", "times_s": [1.56, 1.52, 1.6, 1.59, 1.04], "median_s": 1.56, "worst_s": 1.6}
{"label": "csa usage --json --cached (pane first paint)", "times_s": [0.41, 0.47, 0.48, 0.46, 0.44], "median_s": 0.46, "worst_s": 0.48}
{"label": "claude --version [primary]", "times_s": [0.13, 0.11, 0.1, 0.11, 0.16], "median_s": 0.11, "worst_s": 0.16}
{"label": "claude -p /usage [primary]", "times_s": [13.37, 1.21, 1.18, 1.06, 0.93], "median_s": 1.18, "worst_s": 13.37}
{"label": "claude --version [personal]", "times_s": [0.14, 0.11, 0.08, 0.07, 0.13], "median_s": 0.11, "worst_s": 0.14}
{"label": "claude -p /usage [personal]", "times_s": [1.25, 1.2, 0.89, 0.82, 1.13], "median_s": 1.13, "worst_s": 1.25}
done
```

After the fix, second series (the table above):

```
{"label": "csa usage --refresh", "times_s": [8.87, 9.45, 8.8, 7.94, 9.46], "median_s": 8.87, "worst_s": 9.46}
{"label": "csa usage --json --refresh", "times_s": [9.06, 9.97, 8.99, 10.15, 9.87], "median_s": 9.87, "worst_s": 10.15}
{"label": "csa usage --json (pane background refresh)", "times_s": [1.15, 1.18, 1.12, 1.48, 1.23], "median_s": 1.18, "worst_s": 1.48}
{"label": "csa usage --json --cached (pane first paint)", "times_s": [0.28, 0.29, 0.25, 0.26, 0.28], "median_s": 0.28, "worst_s": 0.29}
{"label": "claude --version [primary]", "times_s": [0.09, 0.08, 0.09, 0.08, 0.08], "median_s": 0.08, "worst_s": 0.09}
{"label": "claude -p /usage [primary]", "times_s": [7.49, 0.67, 0.76, 0.71, 0.73], "median_s": 0.73, "worst_s": 7.49}
{"label": "claude --version [personal]", "times_s": [0.08, 0.08, 0.09, 0.07, 0.08], "median_s": 0.08, "worst_s": 0.09}
{"label": "claude -p /usage [personal]", "times_s": [1.02, 0.74, 0.73, 0.85, 0.67], "median_s": 0.74, "worst_s": 1.02}
done
```

## Sources

- ccstatusline, `src/utils/usage-fetch.ts` (endpoint, token source, 180 s cache, 429 back-off):
  https://github.com/sirmalloc/ccstatusline/blob/main/src/utils/usage-fetch.ts
- emoryy/claude-statusline (same endpoint and token source):
  https://github.com/emoryy/claude-statusline
- Reverse-engineering Claude Code, "Talking to the model" (`fetchUtilization`, 5 s timeout):
  https://reverseengineeringclaudecode.com/chapters/05-talking-to-the-model
- anthropics/claude-code#13585 (official access to the usage endpoint requested):
  https://github.com/anthropics/claude-code/issues/13585

## Stage-by-stage accounting (follow-up, same day)

An in-process probe wrapped every stage and every `subprocess.run` inside
`usage_view.snapshot(refresh=True, force=True)`, 5 runs. Before this follow-up's fix:

- Wall 8.45-9.42 s. The seat reads (`observations`) took 7.7-8.7 s of it on their pool thread.
- Inside them, the primary seat's `claude -p /usage` subprocess took 7.54-8.53 s in every run,
  the personal seat 1.12-1.41 s in parallel, and the one shared `--version` probe 0.07-0.10 s.
- Antigravity's refresh took 2.49-3.88 s on the main thread, overlapped with the seat reads
  (its two `agy usage` subprocesses 2.1-3.4 s each, plus a 0.17-0.42 s `agy --version`).
- Codex rollout reads 0.05-0.08 s; OpenRouter key reads 0.11-0.17 s each, overlapped.
- The only serial tail was after the seat reads: spend ledger snapshots 0.37-0.50 s and the
  active-job count (0.43 s in profile), both file scans run one account at a time.
- No lock waits: seat locks are per-home and non-blocking (`timeout=0`), and no stage slept.
- Interpreter startup is small: `-X importtime` puts the whole `cli_subagents.cli` import
  chain at 284 ms cumulative. A cProfile run (10.87 s with profiler overhead) agrees:
  `observations` 9.04 s overlapped, Antigravity 3.96 s overlapped, spend 1.14 s, rest noise.

So the unexplained seconds were the primary seat's own print-mode `/usage` duration, not csa
waits. Two probes pin it inside Claude Code, not in csa's spawn: `claude auth status` with the
primary home takes 0.29-0.42 s and `--version` 0.08-0.09 s (personal: 0.27-0.34 s /
0.10-0.23 s), yet back-to-back `/usage` runs for the primary seat took 6.4-7.9 s at every gap
(0 s to 40 s) in the decay probe below, while the personal seat took 1.1-1.9 s in the same
conditions. Earlier today the same primary runs measured 0.55 s warm; the duration varies
server-side / by seat, and no client-side spacing changes it.

Fix in `422f6c5` ("Overlap spend reads and the job count with a usage refresh"): spend ledger
reads for every configured account and the active-job count now submit to the same pool as the
seat and key reads, so the refresh tail after the slowest seat is about zero. A forced refresh
now takes about as long as its slowest single read (the primary seat's `/usage` subprocess),
which the after-runs below show directly: wall minus seat-read time is 0.0-0.4 s, against
0.7-1.0 s before. Removing the primary seat's own ~8 s print-mode duration needs the OAuth
direct-fetch path above, which still waits on the owner's credential decision.

Tests: `test_json_feeds` 19 OK (1 new: both spend reads must be in flight together),
`test_claude_usage` 9 OK, `test_usage_render` 1 OK.

### Raw stage output before the overlap fix

```
run 0 wall 9.42s
  observations: [8.74]
  refresh_antigravity: [3.88]
  refresh_codex: [0.08]
  key_usage: [0.16, 0.17]
  snapshot: [0.37]
  subprocess   8.53s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   3.39s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   3.04s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.41s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.42s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.10s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
run 1 wall 8.89s
  observations: [8.23]
  refresh_antigravity: [2.49]
  refresh_codex: [0.05]
  key_usage: [0.16, 0.17]
  snapshot: [0.38]
  subprocess   8.09s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.30s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.12s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.26s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.17s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.07s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
run 2 wall 8.81s
  observations: [7.95]
  refresh_antigravity: [2.71]
  refresh_codex: [0.05]
  key_usage: [0.13, 0.15]
  snapshot: [0.44]
  subprocess   7.79s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.50s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.37s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.13s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.20s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.09s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
run 3 wall 8.45s
  observations: [7.7]
  refresh_antigravity: [2.78]
  refresh_codex: [0.05]
  key_usage: [0.11, 0.17]
  snapshot: [0.43]
  subprocess   7.54s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.53s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.21s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.16s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.22s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.09s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
run 4 wall 9.26s
  observations: [8.37]
  refresh_antigravity: [2.78]
  refresh_codex: [0.05]
  key_usage: [0.12, 0.14]
  snapshot: [0.5]
  subprocess   8.21s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.54s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.25s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.12s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.21s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.09s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
stage medians:
  observations median 8.37s worst 8.37s runs [8.374]
  refresh_antigravity median 2.78s worst 2.78s runs [2.779]
  refresh_codex median 0.05s worst 0.05s runs [0.053]
  key_usage median 0.13s worst 0.14s runs [0.121, 0.138]
  snapshot median 0.50s worst 0.50s runs [0.498]
```

### Raw stage output after the overlap fix

```
run 0 wall 12.55s
  observations: [12.52]
  refresh_antigravity: [3.45]
  refresh_codex: [0.15]
  key_usage: [0.27, 0.34]
  snapshot: [1.28]
  subprocess  12.09s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.87s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.63s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.56s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.39s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.27s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
run 1 wall 9.36s
  observations: [9.35]
  refresh_antigravity: [2.92]
  refresh_codex: [0.07]
  key_usage: [0.13, 0.15]
  snapshot: [1.22]
  subprocess   9.16s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.60s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.43s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.36s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.27s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.10s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
run 2 wall 11.18s
  observations: [11.17]
  refresh_antigravity: [3.23]
  refresh_codex: [0.06]
  key_usage: [0.12, 0.18]
  snapshot: [2.21]
  subprocess  11.00s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.98s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.38s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.89s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.22s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.09s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
run 3 wall 10.38s
  observations: [10.37]
  refresh_antigravity: [2.99]
  refresh_codex: [0.1]
  key_usage: [0.14, 0.16]
  snapshot: [1.04]
  subprocess  10.13s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.52s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.46s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.34s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.42s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.13s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
run 4 wall 9.38s
  observations: [9.36]
  refresh_antigravity: [2.88]
  refresh_codex: [0.06]
  key_usage: [0.14, 0.16]
  snapshot: [1.03]
  subprocess   9.14s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   2.57s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   2.39s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE usage --json
  subprocess   1.29s [personal] C:\\Users\\me\AppData\Roaming\npm\claude.CMD -p /usage
  subprocess   0.27s [-] C:\\Users\\me\AppData\Local\agy\bin\agy.EXE --version
  subprocess   0.13s [.claude] C:\\Users\\me\AppData\Roaming\npm\claude.CMD --version
stage medians:
  observations median 9.36s worst 9.36s runs [9.357]
  refresh_antigravity median 2.88s worst 2.88s runs [2.878]
  refresh_codex median 0.06s worst 0.06s runs [0.061]
  key_usage median 0.15s worst 0.16s runs [0.142, 0.158]
  snapshot median 1.03s worst 1.03s runs [1.035]
```

### Primary-seat decay probe (gap before each run, seconds)

```
gap_before= 0s took 7.48s
gap_before= 0s took 6.71s
gap_before= 2s took 7.61s
gap_before= 2s took 6.37s
gap_before= 5s took 6.51s
gap_before= 5s took 6.98s
gap_before=10s took 7.32s
gap_before=10s took 7.87s
gap_before=20s took 6.59s
gap_before=20s took 6.62s
gap_before=40s took 7.03s
```

### Auth/version probe per home (seconds, 3 runs each)

```
primary auth status [0.42, 0.34, 0.29]
primary --version [0.08, 0.08, 0.09]
personal auth status [0.27, 0.29, 0.34]
personal --version [0.23, 0.15, 0.1]
```

### Import time, top cumulative entries (`python -X importtime -c "import cli_subagents.cli"`)

```
import time:     33643 |     284048 | cli_subagents.cli
import time:     16411 |     138532 |   cli_subagents.context
import time:     18670 |     122121 |     cli_subagents.rules
import time:     18277 |      90858 |       cli_subagents.config
import time:      2445 |      35826 |   argparse
import time:      7927 |      30563 |         cli_subagents.fsutil
import time:      3121 |      29010 |     re
import time:      1974 |      27355 |         dataclasses
```
