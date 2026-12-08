"""Time a full `csa peek --json` against `csa peek --json --since <cursor>` on a large synthetic job.

Usage (from the repo root):
    python docs/research/2026-12-08-live-view/measure.py [--events 5000] [--runs 10]

Builds a throwaway CLI_SUBAGENTS_HOME in a temp folder with one running Claude job whose
events.jsonl holds --events events (thinking, tool calls, tool results and messages in turn,
about the sizes real DeepSeek jobs write), then times, as separate processes like the pane runs them:
  full:   csa peek <job> --json
  since:  csa peek <job> --json --since <cursor>   (cursor taken at the end, then 3 new events appended)
Each command runs --runs times; prints the median and p90 in milliseconds, the log size and its SHA-256.
Then times the same two reads inside one process (peek.snapshot against live.feed), without start-up.
Nothing outside the temp folder is read or written; no worker or model is started.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]


def events(count: int) -> list[dict]:
    out = [{"type": "system", "subtype": "init", "session_id": "s-1", "model": "deepseek/deepseek-v4.1-flash-1017"}]
    for n in range(count - 1):
        kind = n % 4
        if kind == 0:
            out.append({"type": "assistant", "message": {"content": [{"type": "thinking", "signature": "",
                        "thinking": f"Step {n}: the parser test fails on the timezone; check parse_date. " * 6}]}})
        elif kind == 1:
            out.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{n}", "name": "Bash",
                        "input": {"command": f"python -m pytest tests/test_parser.py -q -k case_{n}"}}]}})
        elif kind == 2:
            out.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n - 1}",
                        "content": "....F....\n1 failed, 8 passed in 0.31s\n" * 8, "is_error": False}]}})
        else:
            out.append({"type": "assistant", "message": {"content": [{"type": "text",
                        "text": f"Case {n} still fails; trying the next fix."}]}})
    return out


def run(env: dict, *argv: str) -> tuple[float, str]:
    started = time.perf_counter()
    done = subprocess.run([sys.executable, "-m", "cli_subagents", *argv], env=env, capture_output=True, text=True,
                          encoding="utf-8")
    elapsed = (time.perf_counter() - started) * 1000
    if done.returncode != 0:
        raise SystemExit(f"csa {' '.join(argv)} failed: {done.stderr}")
    return elapsed, done.stdout


def summary(samples: list[float]) -> str:
    ordered = sorted(samples)
    p90 = ordered[max(0, int(round(0.9 * len(ordered))) - 1)]
    return f"median {statistics.median(ordered):.0f} ms, p90 {p90:.0f} ms (n={len(ordered)})"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=5000)
    parser.add_argument("--runs", type=int, default=10)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp) / "csa"
        (home / "jobs").mkdir(parents=True)
        (home / "config.toml").write_text(f"[claude]\nprimary = {json.dumps(str(Path(temp) / 'primary'))}\n",
                                          encoding="utf-8")
        env = {**os.environ, "CLI_SUBAGENTS_HOME": str(home), "PYTHONPATH": str(ROOT / "src")}
        sys.path.insert(0, str(ROOT / "src"))
        os.environ.update({"CLI_SUBAGENTS_HOME": str(home)})
        from cli_subagents import jobs
        from cli_subagents.fsutil import process_start_time

        job = jobs.create_job(runtime="claude", prompt="task", cwd=temp, model="deepseek/deepseek-v4.1-flash-1017",
                              start=False)["job_id"]
        log = jobs.job_dir(job) / "events.jsonl"
        log.write_text("".join(json.dumps(event) + "\n" for event in events(args.events)), encoding="utf-8")
        jobs.update_status(job, state="running", account="deepseek", started_at=time.time() - 600,
                           runner_pid=os.getpid(), runner_started=process_start_time(os.getpid()))
        digest = hashlib.sha256(log.read_bytes()).hexdigest()
        size = log.stat().st_size

        _, first = run(env, "peek", job, "--json", "--since", "0")
        cursor = json.loads(first)["cursor"]
        with log.open("a", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(event) + "\n" for event in events(4)[1:]))
        full = [run(env, "peek", job, "--json")[0] for _ in range(args.runs)]
        since = []
        for _ in range(args.runs):
            elapsed, out = run(env, "peek", job, "--json", "--since", cursor)
            since.append(elapsed)
        new_items = len(json.loads(out)["items"])
        # The read itself, in one process: what is left once Python's start-up is paid.
        from cli_subagents import live, peek

        def timed(call) -> float:
            started = time.perf_counter()
            call()
            return (time.perf_counter() - started) * 1000

        full_read = [timed(lambda: peek.snapshot(job)) for _ in range(args.runs)]
        since_read = [timed(lambda: live.feed(job, cursor)) for _ in range(args.runs)]
        print(f"events.jsonl: {args.events} events, {size} bytes, sha256 {digest}")
        print(f"full peek --json:        {summary(full)}")
        print(f"peek --json --since:     {summary(since)} ({new_items} new items per read)")
        print(f"first read --since 0:    returns {len(json.loads(first)['items'])} items (limit 100)")
        print(f"in-process full snapshot: {summary(full_read)}")
        print(f"in-process feed --since:  {summary(since_read)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
