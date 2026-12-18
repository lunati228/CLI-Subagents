"""Replay recorded OpenCode jobs: slot waits that ran out, and starts after the free quota was used up.

The jobs that never started have no run length of their own; each simulated start holds the slot
for the median length of the jobs that did run, in creation order (first come, first served).

Reads ~/.cli-subagents/jobs/<id>/{spec,status}.json (or the folder given as the first argument)
and prints, for the date prefixes given, how each job that ended as no_account without starting
would have fared with a longer queue_minutes, and which jobs started while every exit was used up.
Usage: python replay.py [jobs folder] [date prefix ...]
"""
import glob
import json
import os
import statistics
import sys
from datetime import datetime, timezone

folder = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/.cli-subagents/jobs")
prefixes = sys.argv[2:] or ["20261217", "20261218"]


def load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


jobs = []
for prefix in prefixes:
    for path in sorted(glob.glob(os.path.join(folder, prefix + "-*"))):
        try:
            spec, status = load(os.path.join(path, "spec.json")), load(os.path.join(path, "status.json"))
        except (OSError, ValueError):
            continue
        if spec.get("runtime") == "opencode":
            jobs.append((os.path.basename(path), spec, status))

# A job holds OpenCode's one slot (max_jobs_per_account = 1) from its first run's start to its
# last run's end, quota resumes included. A waiting job gets it only when no OpenCode job runs.
held = []
for _, _, s in jobs:
    runs = [a for a in s.get("attempts", []) if a.get("started_at") and a.get("ended_at")]
    if runs:
        held.append((min(a["started_at"] for a in runs), max(a["ended_at"] for a in runs)))
lengths = sorted(end - start for start, end in held)
median_run = statistics.median(lengths)
never = sorted(((job, s) for job, _, s in jobs if s.get("outcome") == "no_account" and not s.get("attempts")),
               key=lambda item: item[1]["created_at"])
print(f"OpenCode jobs: {len(jobs)}; ended no_account without starting: {len(never)}; "
      f"median job run {median_run / 60:.1f} min")


def first_free(moment, busy, slots):
    """Earliest time at or after `moment` when fewer than `slots` intervals in `busy` cover it."""
    while True:
        cover = sorted(end for start, end in busy if start <= moment < end)
        if len(cover) < slots:
            return moment
        moment = cover[len(cover) - slots]


for slots in (1, 2, 3):
    for limit in (15, 30, 60, 120):
        busy, started, waits = list(held), 0, []
        for job, status in never:
            created = status["created_at"]
            free = first_free(created, busy, slots)
            if free - created <= limit * 60:
                started += 1
                waits.append((free - created) / 60)
                # It then runs for a typical job's length and holds a slot meanwhile.
                busy.append((free, free + median_run))
        tail = f", median wait {statistics.median(waits):.0f} min, longest {max(waits):.0f} min" if waits else ""
        print(f"slots={slots} queue_minutes={limit:>3}: {started} of {len(never)} would have started{tail}")

# Starts after the hook reported every exit used up (on_limit exit code 2), until the reset.
used_up = [a["ended_at"] for _, _, s in jobs for a in s.get("attempts", [])
           if (a.get("on_limit") or {}).get("exit_code") == 2]
if used_up:
    first = min(used_up)
    late = [(job, s) for job, _, s in jobs if s["created_at"] >= first]
    stamp = datetime.fromtimestamp(first, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"first 'all exits used up': {stamp}; jobs started after it: {len(late)}")
    for job, status in late:
        runs = [a for a in status.get("attempts", []) if a.get("started_at")]
        spent = sum(a["ended_at"] - a["started_at"] for a in runs if a.get("ended_at"))
        print(f"  {job}  outcome {status.get('outcome')}, {len(runs)} run(s), {spent:.0f} s, "
              f"continues {status.get('continues')}")
