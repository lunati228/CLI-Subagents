# Property tests: accounts, limits and spend

These properties cover the fixes where a wrong figure costs money or a refused start: limits, cooldowns, spend and the
figures in the Usage and Cost panes. Older fixes for wording, layout, timing and speed were left out on purpose and keep
their example tests.

`tests/test_props_limits.py`, `tests/test_props_spend.py` and `tests/csa-panel-data-props.test.ts`. "Red on the base" means
the property failed on the code as it was; the others went red when the named old bug was put back.

| Property | Past fixes it covers | Seen red |
|---|---|---|
| A cooldown lasts as long as the message says; a time csa can't read falls back; a clock time is its next occurrence | 5b53546, ACCT-25, X-2, L1, L2 | red on the base; only the first duration part counted; a past clock time kept as today |
| Another limit answer never opens an account earlier | ACCT-18 | red on the base |
| The newest figure of each window stays; an event without a figure leaves a full account full | ACCT-17, ACCT-20, ACCT-31, X-1, L5, 27e0960 | red on the base; partial events replaced all windows; the stale guard off; the clock fix below undone |
| Admission and the lease find a free account and never a full one, named or not, queued or continued | ACCT-10, ACCT-24, CORE-8, 5b53546 | ranking by expired figures; the lease ignoring the ceiling; queue mode skipping the ceiling; a due probe ignored |
| Admission knows every seat's own `/usage` reading | X-1, aa9ecb2 | red on the base |
| Every dollar counts once and the cap holds; the last whole dollar still starts a job; a job counts in the period it finished in | ACCT-2, ACCT-3, ACCT-14, ACCT-15, 54e27c8 | matching by name after a rename; no import of jobs without attempts; settling at read time; unrounded remainder; a crash freeing its grant |
| A job costs the same however often its log is read and however its model id is spelled | 38f88f6, 127427c, c0fc6e1 | the pending Codex turn or agy's running totals left out of the cursor; dated ids not matched |
| Panel: every account shows its own current figures, and the closest limit is the fullest one shown | 22d8a2e, aa9ecb2, 98377ac, 71d4843 | extra seats filed as other accounts; the first limit kept as the closest |
| Panel: the cost total is the session plus every priced job, and the models add up to it | 84c12fd, af520f0 | helpers costing more than the session; jobs dropped without a session figure |

## New bugs found and fixed

All five are in the commit "Keep full and cooling accounts out of reach of new starts".

1. Only the primary seat's `/usage` reading reached admission. Another seat whose week was used up still took jobs. Every
   subscription seat's reading is merged now. The seats are read in parallel, at most once in 3 minutes each, so a start
   waits for the slowest seat instead of the primary alone.
2. A rate-limit event that names a window without a figure (`utilization` missing or not a number) erased the stored one:
   a full account became unknown, which counts as free. Such an event is ignored now.
3. `retry after 2 days` was read as 2 seconds, `retry after 40 h and 20 hr` as 40 hours, and `Retry-After: 5:34 PM` as 5
   seconds. All parts of a duration count now, days included, and a value csa can't read falls back to the reported reset
   or `cooldown_minutes`.
4. A second limit answer could open a cooling account early: a 5-hour cooldown followed by a 2-day one with a retry after an
   hour opened after 2 hours. After a due retry, a second answer with no retry time of its own left the account open at
   once. The later of the two times counts now.
5. On a coarse clock (Windows, Python 3.12) an event's own time can equal the time of the write that stores it. That made it
   look like a copied time, so the next lease dropped it and an old figure looked fresh. The two times always differ now.

The spend, cost and panel properties found no new bug.

## Cost of reading every seat

2026-12-22, Windows 11, Python 3.12, Claude Code 2.1.354, three subscription seats. Forced reads, alternating, in seconds:

| | run 1 | run 2 | run 3 | run 4 |
|---|---:|---:|---:|---:|
| primary seat only (before) | 11.03 | 10.86 | 9.38 | 9.07 |
| all three seats (now) | 9.87 | 10.08 | 9.21 | 7.36 |

A reading younger than 3 minutes is reused (0.04 s). Measured by timing `claude_usage.observation(runtime, refresh=True,
force=True)` against `claude_usage.observations(...)` with the same arguments.
