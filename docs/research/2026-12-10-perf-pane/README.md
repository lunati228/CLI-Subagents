# Perf pane — proof note (2026-12-10)

Machine: owner's Windows 11 PC, 32 GB, hostname `the test PC` (from `hostname` this run).
Branch `perf-pane`, commits `4385201..f786c81`; this proof commit follows `f786c81`.
Baseline below is the Investigator's 2026-12-10 run, quoted as baseline with its commands.
Reruns below are this builder's, 2026-12-10, same methods, raw output in `raw/`.

## How to rerun

```bash
# 1. Plugin tests (fake host, no live quota jobs)
claude plugin test .                                        # -> raw/plugin-test.txt

# 2. Startup bench, seeded fake home, 30 jobs, 10 runs (Git Bash syntax)
env -u CLI_SUBAGENTS_DEPTH -u CLI_SUBAGENTS_JOB_ID PYTHONPATH=src python scripts/bench_startup.py --runs 10 --jobs 30   # -> raw/bench.txt

# 3. Data-function timing (9 reps, warm-up + median/worst/min; script saved verbatim)
node docs/research/2026-12-10-perf-pane/raw/timing.mjs      # -> raw/timing.txt
```

`raw/timing.mjs` is the Investigator's `%TEMP%/csa-perf-scratch/timing.mjs`. It resolves
its imports relative to itself (`import.meta.url`, four levels up to the repo root:
`hooks/csa-status/data.ts`, `tests/csa-panel-fixtures.ts`) — no absolute worktree path,
so it always measures the tree it lives in. Same functions, fixtures and synthetic
30/200-job sets as baseline.

Exact command lines are the first line of each raw file.

## Baseline (Investigator, 2026-12-10 — not this builder's reruns)

Bench: `scripts/bench_startup.py --runs 7`, seeded fake home, 30 jobs, medians:

| command | median |
|---|---|
| `--all` (`jobs --json --all`) | 394 ms |
| `--session` (`jobs --json --all --session`) | 350 ms |
| `peek` | 268 ms |
| `usage --cached` | 231 ms |
| python floor (`python -c pass`) | 51 ms |

Single-spawn sampling (wall / CPU / peak WS): `--all` 350 ms / 312 ms / 29.3 MB;
`usage --cached` 234 / 203 ms / 24.9 MB. `git status` 46 ms, `git rev-parse` 38 ms (7 reps).
Prior bench: `docs/research/2026-12-08-csa-startup/README.md:35-46`.

Data functions (node, 9 reps, fixtures + synthetic 200 jobs), median / worst:

| fn | median | worst |
|---|---|---|
| `agentRows` | 0.28 ms | 0.56 ms |
| `usageView` | 0.024 ms | 0.13 ms |
| `costSummary` | 0.13 ms | 0.29 ms |
| `parseJobs` | 0.08 ms | 1.10 ms |
| `sessionJobs` | 0.07 ms | 0.11 ms |

Poll inventory at baseline (spawns/min): idle band ≈1.2 (own jobs 1/min @60 s + usage ≤0.2/min);
Agents session pane 6/min; Agents All 7/min (own 1 + all 6); live detail 24/min;
Usage-pane git 4/min; press → full data ≈1 spawn ≈350 ms;
press → first draw host-bound, unmeasured.

## Fixes (`4385201..f786c81`)

Derived CPU = spawns saved × 350 ms (baseline `--all` wall), labelled **derived** —
not measured wall time on the press path. Fake-host counts are from `tests/csa-band.test.ts`
(`claude plugin test .`, see Checks).

| commit | behaviour | fake-host counts before → after | derived CPU (350 ms/spawn) |
|---|---|---|---|
| `e60e649` bug fix (tests 66→69) | Band press: `$.ui.view({})` back-to-main in the same press, then `$.ui.open({focus:true})`; a denied/failed return still opens the pane below | `view` calls per press 0 → 1; pane opens on deny and on throw (both tested) | +1 host `view` call, 0 python spawns added → 0 ms derived |
| `816bbbc` draw first (69→71) | Press draw no longer waits for the data tick (`$.clock.after`); identical jobs polls skip the redraw via `keptJobs` atom identity | press-blocking spawns 1 → 0; identical-poll redraws 2 → 0 (changed poll still redraws) | press waits ~350 ms less for full data (1 spawn deferred past draw) — derived; steady-state redraw spawns unchanged |
| `0a34fdc` backoffs (71→73) | Live feed backs off while nothing new arrives (resets on new items; gap doubles to a 10 s cap, `register.tsx:316,369`); repeated *jobs-list* failures back off separately (doubling to a 300 s cap, `:185-186,197,200`) and stop redrawing (`keptJobs` `:217-224`) | live detail (idle *and* failing) 24 → 6/min steady; jobs-list failures (pane open) 6/min → 0.2/min steady, 1 redraw per failure stretch. Live failures still redraw per retry: each failed live read writes a fresh `{...live, failed:true}` (`:373`) | live: 18 spawns/min saved ≈ 6,300 ms CPU/min derived (at 350 ms/spawn; `peek --since` cost itself unmeasured). Jobs failures: 5.8/min saved at the 300 s cap ≈ 2,030 ms/min derived, less during the ramp-up |
| `f786c81` git cache (73→74) | `git rev-parse` cached per cwd; `git status` still repeats | Usage-pane git 4 → 2/min | 2 git spawns/min saved. At measured rev-parse 38 ms ≈ 76 ms/min derived; at the 350 ms python-spawn rate it would be 700 ms/min derived (overstates git, shown only for the brief's rate) |

## Reruns (this builder, 2026-12-10)

Bench (`--runs 10 --jobs 30`, `raw/bench.txt`): python floor median 35 ms;
`--version` 237 ms; `jobs --json` 688 ms; `jobs --json --all` 448 ms;
`jobs --json --all --session` 428 ms; `peek <finished>` 282 ms;
`usage --json --cached` 308 ms; `status` 275 ms; `result` 268 ms (p90s in raw file).
No python files changed in this branch (see Checks), so these track baseline within noise:
baseline medians were `--all` 394 / `--session` 350 / peek 268 / usage-cached 231 / floor 51 ms
(7 reps, Investigator). Higher `--all`/session here is run-to-run load, not a regression signal —
the fixes change *when/how often* the pane spawns, not `csa` startup cost itself.

Data functions (`raw/timing.txt`, 9 reps), median / worst:
`parseJobs` 1 job 0.002/0.041 ms, 200 jobs 0.077/0.487 ms; `sessionJobs` 200 jobs 0.056/0.114 ms;
`agentRows` 30 jobs 0.071/0.301 ms, 200 jobs 0.300/0.621 ms; `parseUsage` fullUsage 0.003/0.023 ms;
`usageView` fullUsage 0.023/0.171 ms, small 0.009/0.029 ms; `costSummary` 200 jobs 0.124/0.277 ms.
Same order as baseline (all sub-ms) — data shaping was never the bottleneck; spawns are.

## After (poll inventory, from fake-host counts + intervals)

| surface | spawns/min | redraws |
|---|---|---|
| Idle band | ≈1.2/min — unchanged (own jobs 1/min @60 s + usage ≤0.2/min), except the failed-poll backoff kicks in when reads fail | — |
| Agents, session scope | 6/min spawns | ~0 redraws/min when unchanged (`keptJobs`); redraw only on change / stale-gap / failed-mark change |
| Agents, All scope | 7/min — unchanged (own 1 + all 6); dedup rejected, see below | as above |
| Live job detail, idle | 6/min (was 24/min) | backs off; resets at once on new items |
| Live detail, failing | 6/min steady (was 24/min; gap doubles to the 10 s cap, `register.tsx:316,369`) | redraw per retry remains: each failed read writes a fresh `{...live, failed:true}` (`:373`), so ~6 redraws/min while failing |
| Jobs list, failing (pane open) | 6/min → 0.2/min steady (was 6/min; retry delay doubles to the 300 s cap, `:185-186,197,200`) | 1 redraw per failure stretch: first failure marks `failed:true`, later retries keep the atom (`keptJobs` `:217-224`) |
| Usage pane git | 2/min (was 4/min; rev-parse cached per cwd) | — |
| Press → first draw | 0 blocking spawns (draw scheduled before the tick) | host-bound, still unmeasured in ms |
| Press → full data | ≈1 spawn ≈350 ms (baseline rate), now off the draw path | — |

## Rejected: deduping the All read into the session read

Builder + Reviewer agreed to reject; saving forgone ≈1 spawn/min (≈350 ms/min derived).

- Unscoped `--all` is capped, scoped is not: `src/cli_subagents/cli.py:780-782` —
  `default_history = args.all and args.session is None and args.limit is None`;
  `limit = 20 if default_history else args.limit`. So `--all` returns the 20 newest jobs
  of every session and can cut off this session's older ones; `--session` is unlimited.
- Scoping differs too: `src/cli_subagents/peek.py:297` seeds membership only on
  `spec.get("host_session_id") == session_id`, while
  `hooks/csa-status/data.ts:223-224` (`sessionJobs`) also admits null-session jobs whose
  cwd matches (`job.session_id === null ? comparablePath(job.cwd) === dir : ...`).
  Pinned by `tests/csa-panel-data.test.ts:20-22` (null-session seed job matches its cwd).
- The fake host has no 20-row limit, so a passing fake-host test could not prove equivalence.

## Bug: panes hidden behind Background tasks

Investigator evidence from the host types (`claude-code.d.ts`; prior note
`docs/research/2026-12-08-pane-status/README.md:107-112`):

- `PaneOpenArgs.focus` (:9841-9846) is a request, not a grant: the surface raises the pane
  only over an empty composer.
- `ui.open` (:3203-3230) returns `{isPlaced}` only — no "already visible" signal.
- `ui.close` (:3245) closes only our own panes, not the app's Background tasks.
- `ui.focus` (:3301) needs keys held by us.
- `ui.view({})` (:3344) back-to-main is the only lever that clears Background tasks.

Fix (`e60e649`, `hooks/csa-status/register.tsx` `openPanel` :643): in the same press,
`await $.ui.view({}).catch(() => undefined)` at :648, immediately before
`$.ui.open` at :651, with `focus: true`. Deny/throw on `view` still opens.
Tests cover grant, deny and throw (see plugin-test raw file).

**TODO (owner click, live app):** verify in the installed app that a band press with
Background tasks showing actually raises the pane (i.e. `view({})` clears Background
tasks in this seat). Fake-host tests prove the call sequence only. UNVERIFIED live.

## Instrumentation: none shipped — how the owner can measure

No `$.log`/`console`/env channel exists in the mod types, and `Register` options expose
only `desktop_status` / `cache_ttl` from plugin `userConfig`
(`.claude-plugin/plugin.json:12-25`; read at `register.tsx:795-799`). So nothing shipped.

Concrete follow-up, if wanted:

1. Add a boolean `perf_marks` (default false) beside `desktop_status`/`cache_ttl` in
   `.claude-plugin/plugin.json` `userConfig`, and read `options.perf_marks` in `register`.
2. Mark with `Date.now()` at the current seams (line numbers grepped this run):
   - `openPanel` entry — `register.tsx:643`; after `$.ui.open` resolves — :651.
   - `renderAgents` entry — :694.
   - `keptJobs` identity-skip return — :217 (definition; call sites :413, :447, :470).
3. Compare press→draw (press mark → first `renderAgents` shell) vs press→full
   (press mark → first non-loading draw), with the marks off in normal use.
   Until then press→first-draw stays host-bound and unmeasured; do not quote a ms figure.

## Checks

Ran (this builder, raw in `raw/`):

- `claude plugin test .` — **74 pass, 0 fail** (`raw/plugin-test.txt`), matching the
  expected count. Per-unit counts along the branch: 66→69 (`e60e649`), 69→71 (`816bbbc`),
  71→73 (`0a34fdc`), 73→74 (`f786c81`).
- Bench rerun ×1 (`raw/bench.txt`) and timing rerun ×1 (`raw/timing.mjs` + `raw/timing.txt`).
  RAM limit honoured: one run each, no live quota jobs (bench uses a seeded fake home).

Not ran:

- Full python suite — no python files changed in this branch (one-module-at-a-time rule).
  Evidence: at `f786c81`, `git diff 4385201..f786c81 --stat` = 3 files
  (`CHANGELOG.md`, `hooks/csa-status/register.tsx`, `tests/csa-band.test.ts`;
  346 insertions, 20 deletions), no `src/` files. Later proof commits touch
  `docs/research/2026-12-10-perf-pane/` plus one comment-only `register.tsx` change
  (`a893096`) — `git diff f786c81..HEAD --stat` at time of writing listed exactly:
  those docs files (`README.md`, `raw/bench.txt`, `raw/plugin-test.txt`,
  `raw/timing.mjs`, `raw/timing.txt`) and `hooks/csa-status/register.tsx`. Still no
  `src/` files.

## Unknowns

- Press → first-draw in ms (host-bound; needs the instrumentation above or a live stopwatch).
- Whether the real host redraws on an unchanged poll result anyway (fake host proves our
  `update` is skipped; host behaviour on identical atoms is unverified live).
- `peek --since` server cost per live poll (only spawn counts measured).
- `$.ui.view({})` live effect on Background tasks (owner click TODO above).
- Installed-`csa` vs tree skew: bench ran the tree (`PYTHONPATH=src`); the installed
  binary the pane spawns in the app may differ.
- Git-cache tradeoff (disclosed): a null `rev-parse` result is cached per cwd for the
  session lifetime, so a repo created later in the same cwd can show stale `isWorktree`
  until replug (branch/counts still come from live `git status`).
