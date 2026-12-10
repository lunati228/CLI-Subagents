# Perf: csa speed, CPU and RAM (2026-12-10)

Goal (owner, 2026-12-10): benchmark how long every csa action that can take time
takes, then make it faster and lighter on CPU and RAM. Budget rule: no job, test
or benchmark spends the owner's Claude/Codex/Google quota — fakes, local timing,
and at most a few live jobs on the free Ember account (`--account ember --model
meta/muse-ember-1.1:free`).

Branch `perf-cli`, base commit `b5cd0f95d10a` (2026-12-10). Machine: owner's
Windows 11 PC (Win11 10.0.26300, 20 logical CPUs, 34.2 GB RAM), Python 3.12.10.
Other loops own: relay code (cli.py relay options, relay modules), usage refresh
(`claude_usage.py`, `usage_view.py`), desktop pane (`hooks/`) — untouched here.

## How to re-run

```sh
python docs/research/2026-12-10-perf-cli/bench_perf.py --reps 5 --watch-seconds 20
```

Fake runtimes only (`tests/fake_claude.py`), isolated temp CSA home, no network,
no real model calls. CPU/RSS via Win32 `GetProcessTimes`/`GetProcessMemoryInfo`
(psutil not installed). Raw baseline output: `bench-baseline-raw.txt`.

## Baseline (2026-12-10, commit b5cd0f9, n=5, median/worst)

| Action (how timed) | Median | Worst |
|---|---|---|
| `csa --version` wall (subprocess) | 0.316s | 0.357s |
| `-X importtime` cumulative `cli_subagents.cli` | 103–163ms over 3 runs | — |
| └ `context` / `rules` / `config` nested under it | ~97–104ms / ~94–102ms / ~72–81ms | — |
| `csa jobs --json` wall | 0.315s | 0.416s |
| `csa peek` / `peek --json` / `status` wall | 0.404s / 0.551s / 0.421s | 0.574s / 0.638s / 0.511s |
| `csa start` → command exit | 0.512s | 0.594s |
| `csa start` → state=running | 1.061s | 1.174s |
| `csa start` → first event in `events.jsonl` | 1.193s | 1.327s |
| `csa run` sync to completion (fake, no delay) | 1.605s | 1.877s |
| `csa message` → running job (CLI wall, queued) | 0.494s | 0.626s |
| `csa watch` idle 20s: CPU | 0.47% of one core (4.7ms/s) | — |
| `csa watch` idle 20s: RSS | peak sample 24.6MB, peak WS 29.9MB | — |
| Runner while fake job sleeps 20s | CPU 0.00%, RSS peak 29.0MB | — |
| MCP spawn → `initialize` response (subprocess) | 0.409s | 0.535s |
| MCP `tools/list` warm | 0.137s | 0.213s |
| MCP in-process `subagent_status` (finished) | 2.1ms | 2.5ms |
| `subagent_start` in-process (create+spawn) | 82ms | 0.241s |
| MCP `subagent_wait` (1s-delay job) | 2.030s | 5.014s |
| Gate `rules.decide` in-process (no model) | 3.3ms | 6.0ms |
| Gate `hook.evaluate` in-process (no model) | 3.4ms | 6.7ms |
| Gate hook cold subprocess per command (no model) | 0.186s | 0.200s |

State files opened (audit hook): `jobs --json` = 23 opens (config + one
`status.json` per job ×22 seeded); `peek` = 6 opens/5 files; `status` = 3.
Watch extrapolation (linear, inferred): 10 watchers ≈ 299MB peak WS, ~4.7% of
one core. Caveat: another loop's worker shared the machine during baseline —
medians are ±load (one quieter run: start→exit 0.253s). Re-measure after fixes
with the machine as quiet as possible, same script.

## Slow spots found (code map, file:line)

1. **Eager imports on every command.** `__main__.py:9` imports `cli.main`;
   `cli.py:17,20,22-23` pull `context, rules, config, runtimes.base` before
   argparse, so `--version` (`cli.py:859`, itself spawn-free) pays ~248ms
   cumulative (investigator A) / 103–163ms (bench runs). `tools.py:11` →
   307ms cumulative for MCP start (`mcp_server.py:16`).
2. **MCP startup does a full jobs scan synchronously** (`mcp_server.py:296` →
   `tools.startup()` → `jobs.clean_old_jobs`, `tools.py:311`) before `serve()`;
   `serve()` spawns an unbounded thread per request (`mcp_server.py:243-286`).
3. **Full jobs-directory scans per read command.** `jobs.list_jobs`
   (`jobs.py:1015-1048`) reads every `status.json` for continued_by, then
   re-reads status+spec+resume_point for listed jobs — O(N) even at limit 20.
   `limits.count_active` (`limits.py:96-150`) iterdirs all + reads
   status/spec/pid per job on every admission. `peek.job_feed`
   (`peek.py:324,274-313`) iterdirs all, streams full `events.jsonl` per row;
   `peek.snapshot` (`peek.py:474`) re-reads full events file every peek.
4. **Polling loops.** `follow.py:50,1585` 0.5s tick with several `read_status`
   per tick; `watch.py:36,232-249` 2.0s tick with repairing `read_status`;
   `jobs.wait_for` (`jobs.py:846-854`) 1.0s poll (subagent_wait quantization:
   median 2.03s on a 1s job); `messages.wait_for_reply` 1.0s under file lock.
5. **Live feed cost recount.** `live._cost` (`live.py:267-291`) re-reads the
   whole `events.jsonl` (event_rows) whenever cost_changed, plus full
   outbox/question reads on every pane poll.
6. **Uncached runtime version probes.** `runtimes/claude.py:379,399,411`,
   `codex.py:820,833`, `antigravity.py:738,747,752,783`, `opencode.py:677`
   spawn `--version`-style probes with no cache; called from
   `tools.account_report` (`tools.py:793`) and doctor (`cli.py:350ff`).
7. **Review gate cold hook.** In-process decide/evaluate is ~3.4ms, but the
   cold subprocess per command is 186ms (imports + interpreter start) — paid
   per shell command on OpenCode/agy jobs when no model is asked.
8. Runner idle is fine measured (0.00% CPU over 20s); its cost is import+spawn
   per job (`runner.py:19-36` heavy top-level imports).

## Prior art (approaches used elsewhere)

- **Lazy/deferred imports for CLI cold start**: defer heavy module imports to
  the command that needs them (function-level imports, lazy loader via module
  `__getattr__` per PEP 562). Standard practice in import-heavy Python CLIs;
  measured here with `-X importtime` before/after.
- **Limit-first scans**: collect the top-N rows before reading per-row state;
  never read all rows to return few. Same pattern as SQL `LIMIT` push-down.
- **Polling backoff / wait quantization**: exponential or capped-increase sleep
  between polls when nothing changed; shorter first sleep after a state change
  (the change is likely imminent). File-watching libraries (watchdog) replace
  polling on Linux/macOS; on Windows polling with backoff is the pragmatic
  equivalent and avoids a new dependency.
- **TTL cache for subprocess probes**: cache `--version` results per process
  (and optionally briefly on disk) instead of spawning per call.

## Fixes (commits on `perf-cli`, in order)

| Unit | Commit | Change | Controlled before→after |
|---|---|---|---|
| Baseline | `1fbfd9f` | bench script + this note | — |
| U1 | `4bf8356` (+ test fixes `29490ba`, `3aeb0d8`) | `--version`/`--help` no longer import context/rules/config/runtimes; heavy imports deferred to dispatch (argparse abbreviation behaviour preserved in `_prescan`) | `--version` warm wall (reviewer A/B): 0.230s→0.133s median; importtime cli cumulative ~117–129ms→45.6–98.6ms over 3 runs, context/config absent |
| U5a | `60e08c5` | gate hook no-model path no longer imports the model reviewer/install helpers (lazy PEP 562 package) | interleaved A/B n=7: cold hook median 0.210s→0.157s, worst 0.294s→0.214s |
| U2 | `072b12e` | `list_jobs` reads each status once (specs only for listed jobs); peek snapshot reuses loaded status; cost-less runtimes skip log streaming | in-process, 22 jobs, n=5 median: limit20 27.9ms→11.0ms (status reads 83→22, spec 39→20); limit5 35.7ms→4.7ms (status reads 53→22); snapshot status opens 2→1 |
| U4 | `78d65fe` | adaptive backoff: follow 0.5→2s cap, watch 2→5s cap, `jobs.wait_for` 1→2s cap; reset on change; never overshoot deadlines | fake-clock idle 20s: sleeps follow 40→12, watch 10→5, wait_for 20→11; flip@20s seen at 21.5/21.0/21.0s |
| U3 | `dac533a` (+ test fix `549d69e`) | MCP: lazy tools imports, cleanup on background thread, fixed pool of 8 workers (ping/initialize inline) | spawn→initialize n=5 (`python -m cli_subagents mcp`): 0.388s→0.266s median, worst 0.395s→0.312s; importtime tools 185.5ms→~19ms, mcp_server entry 259.5ms→~115ms |
| U6 | `2575f28` | live-feed cursor v2 carries cost snapshot; polls advance cost from new events only (v1 cursors recount once, then upgrade) | seeded 20,021-event (3,333,397-byte) log n=5: median 22.64ms→5.39ms, worst 30.76ms→10.96ms; bytes/poll 3,333,965→348; costs identical |
| U7 | `001b8b1` | backoff for `tools.wait_any` + `messages.wait_for_reply` (1→2s cap); per-process probe cache TTL 60s in `runtimes/base.py` (per-key single-flight; failures uncached; agy usage probe keeps 2s timeout) | counting fake: 3 rounds spawns 6→2, wall 0.517s→0.171s median; wakeups 1.0/s→0.5/s steady (fake-clock traces: idle sleeps in 7s 7→4) |

Combined targeted tests after all units (one module at a time, owner rule — no
full suite): test_startup_imports, test_exit_codes, test_core (51), test_agy_review
(187), test_perf_readpath, test_live_feed, test_damaged_records, test_follow,
test_watch_peek, test_follow_window, test_poll_backoff, test_mcp_startup,
test_mcp_translate, test_continue_access, test_perf_livefeed, test_perf_poll_probes,
test_messages, test_codex, test_antigravity, test_antigravity_usage, test_spend —
all pass. One pre-existing failure remains, proven identical on the base commit
with this branch's changes stashed: `test_json_feeds.test_usage_feed_shape_and_cached_spend`
expects no `pool_cooldowns` key (`usage_view.py` output changed in another loop's
area; untouched here).

## After (same bench script, HEAD `3aeb0d8`+, 2026-12-10 evening)

Raw: `bench-after-raw.txt` (run 1) and `bench-after-raw2.txt` (run 2). Caveat:
three other loops' workers shared the machine during both runs; wall medians
move ±2× with load (run 2's `--version` median is worse than baseline purely
from contention). The controlled per-unit A/B numbers above are the reliable
deltas; this table is directional. Run 1 (less loaded):

| Action | Baseline median | After median (run 1) |
|---|---|---|
| `csa --version` wall | 0.316s | 0.154s |
| `csa jobs --json` wall | 0.315s | 0.874s (load; in-process list path 27.9→11.0ms per U2) |
| `csa peek` / `peek --json` / `status` | 0.404s / 0.551s / 0.421s | 0.464s / 0.245s / 0.189s |
| `csa start` → exit / running / first event | 0.512s / 1.061s / 1.193s | 0.269s / 0.585s / 0.636s |
| `csa run` sync (fake) | 1.605s | 1.417s |
| `csa message` wall | 0.494s | 0.181s |
| MCP spawn → initialize | 0.409s | 0.515s here, 0.134s in run 2 (load swings; U3 A/B: 0.388→0.266s) |
| MCP `subagent_wait` (1s job) median/worst | 2.030s / 5.014s | 2.037s / 2.063s (worst case halved) |
| Gate cold hook (no model) | 0.186s | 0.201s here (load); interleaved A/B 0.210→0.157s |
| `csa watch` idle CPU/RSS | 0.47% core, 24.6MB | wakeups per 20s: follow 40→12, watch 10→5 (fake-clock); RSS unchanged ~25MB (interpreter floor) |

Live sanity (2 real Ember jobs, `--account ember --model meta/muse-ember-1.1:free
--effort low`, isolated CSA home, 2026-12-10): sync `csa run` wall 15.4s/15.7s,
worker elapsed 11.7s/11.2s — csa-side overhead ≈3.7–4.5s under heavy contention
(18 Ember jobs running from parallel loops); model latency dominates.

## Needs the owner

- **Pane poll frequency**: `live.feed` cost per poll dropped ~4×, but how often
  the desktop pane polls is in the app (`hooks/`, another loop). To measure
  end-to-end pane cost: open the pane on a long-running job and compare CPU in
  Task Manager before/after this branch — no instrumentation added (the feed
  change is unconditional).
- **10-watcher RAM**: still ~300MB extrapolated (interpreter + imports per
  watcher process; wakeup CPU is what dropped). If RAM per watcher matters,
  the next lever is a shared watcher process — a design decision, not done here.
- **Pre-existing test failure** above (`pool_cooldowns`) belongs to the usage
  loop's area; left failing deliberately rather than editing their expectation.
- Leftover tagged stash entries from reviewer red-checks sit on the shared
  stash stack (drops were classifier-denied in worker sessions): tags
  `u5a-rev-check-20261210`, `u1rev-cli-only-20261210a`,
  `u1rev2-prescan-probe-20261210x`, `rev3-probe-u1-home-dd-20261210`,
  `u2rev-probe-equiv-b8e1`, `u2rev-redcheck-a7f3`, `u3rev-redcheck-20261210`,
  `u3-rev2-review-stash-20261210`, `u4rev-backoff-redcheck`,
  `u6-rev-redcheck-20261210`, `u6rev2-redcheck-probe1`,
  `u7rev-redcheck-20261210-1849`, `u7rev2-redcheck-9f3a`,
  `u7rev2-headcheck-7c1d`. Each was applied/restored by its reviewer (working
  trees verified intact); safe to drop by tag.
