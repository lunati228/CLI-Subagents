"""Time csa's read commands against a temp home seeded with fake jobs.

Usage: python scripts/bench_startup.py [--runs 10] [--jobs 30] [--launcher module|csa] [--importtime]
           [--src LABEL=PATH ...]

--src names source trees (each a folder holding the cli_subagents package) to compare. Their runs are
interleaved, so background load on the PC hits every tree equally. Without --src the tree this script is in
is timed. The launcher `csa` runs the installed command and ignores --src.

Never reads ~/.cli-subagents: the home is a fresh temp folder (CLI_SUBAGENTS_HOME).
Seeds N jobs. Up to five run with this process as their runner and 3000 events each.
The rest, including the job used for peek, status and result, have 300 events each.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

SESSION = "bench-session-1"


def event_lines(count: int) -> str:
    rows = []
    for i in range(count // 3):
        rows.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": "Bash",
                                                                   "input": {"command": f"python -m pytest -q tests/test_{i}.py"}}]}})
        rows.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}",
                                                              "content": "ok " * 20, "is_error": False}]}})
        rows.append({"type": "assistant", "message": {"content": [{"type": "text", "text": f"step {i} done " * 5}]}})
    return "".join(json.dumps(r) + "\n" for r in rows)


def seed(home: Path, count: int) -> str:
    from cli_subagents import jobs
    from cli_subagents.fsutil import process_start_time

    os.environ["CLI_SUBAGENTS_HOME"] = str(home)
    project = home / "project"
    project.mkdir(parents=True)
    first = ""
    for n in range(count):
        session = SESSION if n % 2 == 0 else "other-session"
        with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=session):
            job = jobs.create_job(runtime="claude", prompt=f"fake task {n}", cwd=str(project), model="claude-haiku-5-5",
                                  start=False)["job_id"]
        first = first or job
        folder = jobs.job_dir(job)
        active = n > 0 and n >= count - 5
        (folder / "events.jsonl").write_text(event_lines(3000 if active else 300), encoding="utf-8")
        now = time.time()
        if active:
            jobs.update_status(job, state="running", account="a1", started_at=now - 75, runner_pid=os.getpid(),
                               runner_started=process_start_time(os.getpid()))
        else:
            (folder / "result.md").write_text("done\n", encoding="utf-8")
            jobs.update_status(job, state="done", outcome="success", account="a1", started_at=now - 200,
                               finished_at=now - 100)
    # IDs have random suffixes within a second. Only creation order identifies a finished job.
    return first


def run(cmd: list[str], env: dict[str, str]) -> float:
    start = time.perf_counter()
    done = subprocess.run(cmd, env=env, capture_output=True)
    elapsed = (time.perf_counter() - start) * 1000
    if done.returncode != 0:
        raise SystemExit(f"{cmd} failed: {done.stderr.decode(errors='replace')[:500]}")
    return elapsed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--jobs", type=int, default=30)
    parser.add_argument("--launcher", choices=("module", "csa"), default="module")
    parser.add_argument("--importtime", action="store_true")
    parser.add_argument("--src", action="append", default=[], metavar="LABEL=PATH")
    args = parser.parse_args()
    if args.jobs < 1 or args.runs < 1:
        parser.error("--jobs and --runs must be positive")
    trees = dict(item.split("=", 1) for item in args.src) or {"tree": str(Path(__file__).resolve().parents[1] / "src")}
    if args.src:
        sys.path.insert(0, next(iter(trees.values())))

    home = Path(tempfile.mkdtemp(prefix="csa-bench-"))
    try:
        peek_job = seed(home, args.jobs)
        base_env = {**os.environ, "CLI_SUBAGENTS_HOME": str(home)}
        base_env.pop("CLAUDE_CODE_SESSION_ID", None)
        envs = {label: {**base_env, "PYTHONPATH": path} for label, path in trees.items()}
        base = [sys.executable, "-m", "cli_subagents"] if args.launcher == "module" else [shutil.which("csa")]
        commands = {
            "python -c pass": [sys.executable, "-c", "pass"],
            "--version": [*base, "--version"],
            "jobs --json": [*base, "jobs", "--json"],
            "jobs --json --all": [*base, "jobs", "--json", "--all"],
            "jobs --json --all --session": [*base, "jobs", "--json", "--all", "--session", SESSION],
            "peek <finished> --json": [*base, "peek", peek_job, "--json"],
            "usage --json --cached": [*base, "usage", "--json", "--cached"],
            "status <finished>": [*base, "status", peek_job],
            "result <finished>": [*base, "result", peek_job],
        }
        print(f"launcher={args.launcher} runs={args.runs} jobs={args.jobs} python={sys.version.split()[0]} trees={trees}")
        for name, cmd in commands.items():
            for env in envs.values():
                run(cmd, env)  # warm the file cache and .pyc files
            samples: dict[str, list[float]] = {label: [] for label in envs}
            for _ in range(args.runs):
                for label, env in envs.items():
                    samples[label].append(run(cmd, env))
            for label, values in samples.items():
                times = sorted(values)
                p90 = times[min(len(times) - 1, int(0.9 * len(times)))]
                print(f"{name:30s} {label:8s} median {statistics.median(times):6.0f} ms  p90 {p90:6.0f} ms  "
                      f"min {times[0]:6.0f}  max {times[-1]:6.0f}")
        if args.importtime:
            env = next(iter(envs.values()))
            for label, argv in (("--version", ["--version"]), ("jobs --json --all", ["jobs", "--json", "--all"])):
                done = subprocess.run([sys.executable, "-X", "importtime", "-m", "cli_subagents", *argv], env=env,
                                      capture_output=True)
                lines = [l for l in done.stderr.decode(errors="replace").splitlines() if "cli_subagents" in l]
                print(f"-- importtime {label}: {len(lines)} cli_subagents modules")
                rows = []
                for l in lines:
                    parts = l.split("|")
                    rows.append((int(parts[1]), parts[2].strip()))
                for cum, mod in sorted(rows, reverse=True)[:8]:
                    print(f"   {cum / 1000:7.1f} ms  {mod}")
    finally:
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
