# OpenCode jobs that never got a slot, and starts after the free quota was used up

Date: 2026-12-18 (UTC). Machine: the maintainer's Windows 11 PC, Python 3.12.10, csa 0.2.89 at
`93db689` for the records, the `slot-queue` branch for the change.

## What happened

On 2026-12-17 and 12-18, loop orchestrators ran free DeepSeek (`opencode/deepseek-v4.1-flash-free`)
workers through csa with the ip-rotator `on_limit` hook. The job records show:

- Quota stops resumed on their own: 17 times an attempt ended at the free limit, the hook switched
  the exit, and the same conversation continued within seconds (plus 1 resume after a connection
  error). Agents did not have to resume them.
- 26 OpenCode jobs never started. OpenCode has one job slot (`max_jobs_per_account = 1`), each job
  waited the fixed 15 minutes for it, then ended as `no_account` with "no opencode account was free
  within 15 minutes. Continue on another account", although there is no other account.
- At 10:10:46 UTC the hook reported every exit used up until 00:00 UTC. Two "resume" messages after
  that each started a job that hit the same limit and failed 6 seconds later.

## Change

- `queue_minutes` per runtime (default 15) sets how long a new job waits for a slot. With one
  account, the message now says the slot stayed taken by other jobs.
- A free-tier limit the hook could not fix cools down until the exact reset, with no early probe.
  With a pool for the free models (`[[opencode.pools]] models = ["opencode/*-free"]`), csa then
  refuses free-model starts and continuations at once. Tests: `tests/test_free_quota_queue.py`
  (`test_without_a_pool_nothing_blocks_the_next_start` shows the old behaviour).

## Replay

`python replay.py [jobs folder] [date prefix ...]` reads the job records (`spec.json`,
`status.json`) and simulates the jobs that never started, in creation order, with N slots and a
wait limit. Each simulated start holds a slot for the median run length of the jobs that did run
(14.3 min). The job records hold prompts and paths, so they stay on the PC; their hash:

- input: 1,116 `spec.json`/`status.json` files of jobs `20261217-*` and `20261218-*`, SHA-256 of
  their bytes in sorted path order `05ea7e5c6f60ff7d86e4af08acb2a6749c9907cc52a7838ee0c35bb609660454`
  (computed 2026-12-18 12:59 UTC; later jobs that day change it)
- raw output: `replay-output.txt`

| Slots | Wait limit | Would have started | Median wait |
|---|---|---|---|
| 1 | 15 min (before) | 3 of 26 | 11 min |
| 1 | 60 min | 11 of 26 | 44 min |
| 1 | 120 min | 19 of 26 | 86 min |
| 2 | 60 min | 24 of 26 | 20 min |
| 3 | 30 min | 26 of 26 | 2 min |
| 3 | 60 min | 26 of 26 | 2 min |

The simulation is optimistic by a little: with one slot and 15 minutes it starts 3 jobs that in
reality did not start (0 of 26). A longer wait alone helps little while jobs arrive faster than one
slot serves them; more slots help most. More parallel jobs don't add free quota: the daily limit is
per IP address, so they use the same exits sooner.
