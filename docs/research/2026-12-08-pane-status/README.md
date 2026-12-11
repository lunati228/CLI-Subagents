# Agents pane empties, status colours, faster loading (2026-12-08)

Branch `pane-status`, from `main` at 43ec166. Machine: a Windows 11 PC. Date: 2026-12-08.
Claude Code 2.1.332. Raw output: `before.txt` (the failing tests and spawn counts before the fixes) and
`checks.txt` (the final test and validate run, at 40e8516).

## 1. The pane said "No agents or jobs"

Root cause, confirmed with a test. `readSessionJobs` in `hooks/csa-status/register.tsx` ran
`csa jobs --json --all --session <id>` with a 5 s timeout. A timeout makes `$.process.run` reject,
`payload` turned that into null, and the code took null to mean "this csa has no `--session`". It then
read plain `csa jobs --json`, which lists running jobs only (`job_feed(include_finished=False)` in
`src/cli_subagents/peek.py`), and set `hasSessionFilter = false` for the rest of the session. Every
finished job vanished from that read on. With nothing running, the pane said "No agents or jobs".

The test `a session read that times out keeps the finished jobs and the session filter` makes one
session read throw (a timeout). At 43ec166 it fails: the pane shows `Running 1` and no `Finished 1`
(`before.txt`). It passes from 0eedcd4.

Fix (0eedcd4). Only a real refusal turns the filter off: exit code 2 with "unrecognized
arguments" on stderr, as argparse answers. The fallback then reads `csa jobs --json --all`, which
keeps finished jobs, and filters it here. A failed or timed-out read keeps the last good list,
marked `failed`, and the pane shows its existing "Updating…" note until a read lands. The same rule
now covers every read: the All list (`readAllJobs`), job details (a failed peek keeps what it showed,
with "Couldn't refresh · showing the last details read"), and the git line in Usage (a git that
never answered keeps the branch). The usage reads already kept their figures.

## 2. Finished statuses in colour (8ca565f, 9d34e2c, 40e8516)

Only the status word on the right of a finished card is coloured, plus the matching counts on the
Finished line. The words stay, so colour is never the only signal.

| Result | Word | Theme token |
|---|---|---|
| success | done | `success` (green) |
| usage limit | hit usage limit | `error` (red), as the owner asked |
| any other failure | failed | `error` (red) |
| cancelled job, stopped native agent | cancelled / stopped | `suggestion` (blue) |
| running | age, as before | default, dimmed |

Why blue for cancelled. A cancel is neither an error nor a success. Grey was the other candidate,
but every meta line on a card (runtime, account, age) is already dimmed grey, so a grey "cancelled"
reads as metadata and the owner would not spot it at a glance, which is what he asked for. Blue keeps
the neutral, informational meaning, stays apart from both red and green for red-green colour
blindness, and is a theme token, so the app draws it for the light and dark themes. It is one line
to switch: `const CANCELLED` in `views.tsx`; set it to `undefined` for grey. The live check in the app
is still to do (see below).

Failure reasons. The feed has no reason to show. `_job_row` in `peek.py` passes `success`,
`cancelled` and `usage_limit` through and turns every other outcome (`timeout`, `auth`, `max_turns`,
`budget`, `no_account`, `lost`, `error`) into `failed`. A first version mapped those reasons to words;
9d34e2c removed it because the feed never sends them. `csa peek` still has the detail.

## 3. Speed

### a) The band was blank for seconds when a chat opened (1f8b036)

The band draws its three rows from atoms, with "…" where a figure is missing, so the drawing itself
never waits on csa. The wait was in our session hooks. `session.attach` and `session.start` awaited
`refresh()` and `startPanelPolling()`. The first tick in there runs `csa jobs --json --all --session`
and `csa usage --json --cached`, 1.1 to 2.8 s each measured today on this PC under load, and up to
5 s + 5 s when the session read timed out and fell back. The host's docs say the desktop app attaches
"by its first ask to draw", so the band's first draw waited behind those reads.

The test `attaching waits on no csa process, and the band draws its rows before any csa figure` runs
with a csa that never answers. Before: the attach was still held after 2 s (`before.txt`). After: the
attach returns at once with no csa call made, the band's three rows draw, and the reads start on the
next clock tick. The band's render also asks for the plugins beneath (`next(e)`) in the same batch as
its atom reads, not after them.

What stays the host's: loading the mod and the `$.session.usage()` estimate. The old standalone
desktop-statusline plugin ran no csa at all and awaited only that estimate on attach, and the owner
says it was also slow to appear. So part of the wait is likely the host's. We can't measure that
without the app.

### b) Job details on a press (0f1ca8a)

Peeks are kept for the session (100 at most). A finished job's peek never changes, so a press on a
finished job draws its details at once and starts no read. Refresh still reads. Unfolding Finished
reads the first three finished rows' peeks in the background, one at a time, so the first press is
instant too. Running jobs read on every press, as before, and show the last peek while they do. The
host has no hover event (`hover` is pure styling, "no hook runs"), so prefetch on hover isn't possible.

### c) csa processes started (0f1ca8a)

Measured by the test `csa process spawns per 10 minutes ...` with the fake clock and the fake csa in
`tests/csa-band.test.ts`. The "before" numbers come from the same test run against 43ec166's
`hooks/csa-status/*` and `types/index.d.ts`.

| Situation | Before (43ec166) | After (40e8516) |
|---|---|---|
| Idle, no pane, per 10 min | 12 | 12 |
| Agents pane open on This session, per 10 min | 62 | 62 |
| Agents pane open on All, per 10 min | 121 | 71 |
| Unfolding Finished (two finished rows here) | 0 | 2, once |
| First press on a finished job | 1 | 0 (prefetched) |
| Second press on the same job | 1 | 0 (kept) |

Idle is 10 session reads (the band's count, once a minute) plus 2 usage refreshes (every 5 min).
On This session one read serves both the band and the pane, so there was nothing to merge. On All
the session's own list is off screen and only the band needs it, so it drops to the band's
once-a-minute pace. An `--all` read can't replace the session read: it holds the 20 newest jobs of
every session and can cut off this session's older ones.

## Follow-ups from the owner, same day

- Panes behind Background tasks (fef1263). `$.ui.open` now passes `focus: true` for the three
  band buttons. That is the only lever the API has: its docs say the surface "focuses (and raises)"
  the pane, but only while the prompt has the keys over an empty composer; text in the composer, a
  dialog or a held band element refuse it. There is no API to close or sit above the app's own
  Background tasks panel. Whether `focus` raises our pane over that panel can only be checked in
  the app.
- Relay row showed Haiku (fe1da9f). The card "Haiku 5.5 xhigh · ... · cli-subagents:cli-subagents-codex"
  is `nativeRow` drawing a relay that `matchRelays` could not fold. The spawn hook did record it
  (`view=20261208-170518-df36f0` matches `relayJobId`), but the job was started from another session,
  and `csa jobs --session <this session>` lists only this session's jobs and their helpers. So the
  job wasn't in the list to match. Now a relay's job is also looked up in every session's list when
  that has been read, and an unmatched relay shows the model and effort its description names
  ("Sol 6.2 xhigh · Codex"), never its own model. The band counts such a relay too. Tests: the data
  test with the owner's exact description, and the band test with a relay of another session's job.
- Snappier switching (963b269). A pane draw now reads everything it needs in one batch (it was
  three sequential rounds: the clock, the detail, then the rest). The read a press starts waits
  50 ms, so the redraw the press asked for goes out first. Staggered rows are not possible: Box, Text
  and Button have no animation props, and a stagger would need timed redraws, which is polling.
- Motion (no commit). Read the `apple-design` skill. Of what it asks for, the host API supports
  none: no transitions on Box, Text or Button, no list-insert motion, no enter or exit for a pane's
  content, and press feedback is the host's own (its Button inverts under the pointer). Only an
  `Svg` can animate inside itself, and a shader can play in a `Backdrop`. Neither fits a list.
  The skill's first rule, kill latency, is what this branch applied instead (3a, 3b and the switching
  change). A pulsing live dot was left out: the skill warns against slow looping oscillations.
- The band's count dropped while subagents waited (cfe8152). The band counted `pending`,
  `running` and `waiting`. The pane also counted `idle`, which the host's `AgentStatus` doc defines
  as "between turns, until a message wakes it": a subagent waiting for its background command or
  timer to report back. Both now use one list, `activeAgent` in `data.ts`. An idle teammate (a
  member of an agent team waiting for its next task) is still left out of the band, as before.
  `completed`, `failed` and `killed` never count (test). On the csa side, `activeJob` already counts
  what the feed writes for a live job: `queued`, `running` (a worker inside a long command stays
  `running`; `starting` is written as `running`) and `waiting` (an open question).

## Checks

From the worktree, with `CLAUDE_CONFIG_DIR` set to a fresh temp folder:

- `claude plugin test .`: 55 pass, 0 fail, 2 files (`checks.txt`). 12 of those tests are new in this
  branch (43 at 43ec166).
- `claude plugin validate .`: passed. One warning, unchanged: no plugin icon.
- Type check (`typecheck.ps1` from the brief, TypeScript 5.9.3): `tsc exit 0`.
- Python tests: not run, no Python changed.

Test files at 40e8516, sha256: `csa-band.test.ts` `0303e0903f0fac813c1617c03324457c51b026a6cbf7249098aedc378a56d9c7`,
`csa-panel-data.test.ts` `24ba81f060d8ad365d17616c05388d027f04c5cb02676f35516003151b77d3bc`,
`csa-panel-fixtures.ts` `8d7489abc6b5295bf4722cdf6dfa529b58e1bf8ef6820116935d0c6a941caeb5`.

## Not measured here (needs the app)

- How long the band now takes to appear when a chat opens, and how much of the old wait was the host's.
- The time from a press on a finished card to its details in the app.
- How `success`, `error` and `suggestion` look in the app's light and dark themes.
- Whether `focus: true` brings a pane up over the open Background tasks panel.
- Whether the 50 ms wait before a press's read makes the switch feel faster.
