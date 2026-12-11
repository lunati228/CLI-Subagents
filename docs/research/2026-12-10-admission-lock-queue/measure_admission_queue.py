#!/usr/bin/env python3
"""Measure concurrent `create_job` starts against the admission lock.

Each case launches N separate child processes that all call the real
`jobs.create_job` (codex, fake runtime binary, spawn patched to a no-op in
the child) at the same moment, after sleeping D seconds inside the lock by
wrapping `limits.admit`. Prints one line per case: N, D, succeeded,
TimeoutError count, other failures, wall time. Before the cases it records
the median wall time of sequential uncontended `create_job` calls (the lock
is held for the whole call, so this is the single-admission hold time).

Stdlib only. Everything lives in a fresh temporary directory; run from the
repository root:

    python docs/research/2026-12-10-admission-lock-queue/measure_admission_queue.py
    python docs/research/2026-12-10-admission-lock-queue/measure_admission_queue.py --ns 2 --delays 0.5
"""

import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[3]
SRC = REPO / "src"
FAKE_CODEX = REPO / "tests" / "fake_codex.py"
STRIP_ENV = (
    "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_AGENT",
    "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ORGANIZATION_UUID", "CLAUDE_CODE_USER_EMAIL",
    "CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID",
)


def child_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key in STRIP_ENV or key.startswith(("CODEX_THREAD", "CODEX_SANDBOX")):
            env.pop(key)
    pythonpath = str(SRC) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.update(
        {
            "CLI_SUBAGENTS_HOME": str(home / "csa"),
            "HOME": str(home / "user"),
            "USERPROFILE": str(home / "user"),
            "CLAUDE_CONFIG_DIR": str(home / "claude-config"),
            "CODEX_HOME": str(home / "codex-config"),
            "CLI_SUBAGENTS_CODEX_COMMAND": json.dumps([sys.executable, str(FAKE_CODEX)]),
            "PYTHONPATH": pythonpath,
        }
    )
    return env


def write_config(home: Path) -> None:
    (home / "csa").mkdir(parents=True, exist_ok=True)
    (home / "codex").mkdir(parents=True, exist_ok=True)
    (home / "primary-claude").mkdir(parents=True, exist_ok=True)
    (home / "user").mkdir(parents=True, exist_ok=True)
    text = (
        "[codex]\n"
        f"primary = {json.dumps(str(home / 'codex'))}\n"
        "[claude]\n"
        f"primary = {json.dumps(str(home / 'primary-claude'))}\n"
    )
    (home / "csa" / "config.toml").write_text(text, encoding="utf-8")


def load_package():
    sys.path.insert(0, str(SRC))
    from cli_subagents import jobs, limits

    return jobs, limits


def run_child(args: argparse.Namespace) -> int:
    jobs, limits = load_package()
    original_admit = limits.admit

    def delayed_admit(*positional, **keyword):
        if args.delay > 0:
            time.sleep(args.delay)
        return original_admit(*positional, **keyword)

    limits.admit = delayed_admit
    jobs.spawn_detached = lambda *positional, **keyword: os.getpid()
    go = Path(args.go)
    while not go.exists():
        time.sleep(0.01)
    try:
        jobs.create_job(runtime="codex", prompt="measure", cwd=args.cwd)
        outcome = "ok"
    except TimeoutError:
        outcome = "timeout"
    except Exception as exc:  # counted by the parent, message kept for the report
        outcome = f"other:{type(exc).__name__}:{exc}"
    print(json.dumps({"outcome": outcome}), flush=True)
    return 0


def run_hold(args: argparse.Namespace) -> int:
    jobs, _limits = load_package()
    jobs.spawn_detached = lambda *positional, **keyword: os.getpid()
    times = []
    for _ in range(args.hold_runs):
        started = time.monotonic()
        jobs.create_job(runtime="codex", prompt="hold", cwd=args.cwd)
        times.append(round(time.monotonic() - started, 4))
    print(json.dumps({"times": times, "median": statistics.median(times)}), flush=True)
    return 0


def last_json_line(text: str) -> dict | None:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    return None


def run_hold_measurement(runs: int) -> None:
    with tempfile.TemporaryDirectory(prefix="csa-admission-hold-") as temporary:
        base = Path(temporary)
        home = base / "home"
        project = base / "project"
        project.mkdir(parents=True)
        write_config(home)
        done = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--hold", "--hold-runs", str(runs), "--cwd", str(project)],
            capture_output=True, text=True, env=child_env(home), cwd=str(REPO), timeout=300,
        )
    result = last_json_line(done.stdout)
    if result is None:
        raise RuntimeError(f"hold measurement produced no result: {done.stderr.strip().splitlines()[:1]}")
    times = ",".join(str(value) for value in result["times"])
    print(f"hold_runs={runs} hold_median_s={result['median']:.4f} hold_times_s=[{times}]", flush=True)


def run_case(count: int, delay: float) -> None:
    with tempfile.TemporaryDirectory(prefix="csa-admission-case-") as temporary:
        base = Path(temporary)
        home = base / "home"
        project = base / "project"
        project.mkdir(parents=True)
        write_config(home)
        go = base / "go"
        env = child_env(home)
        processes = [
            subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--child", "--delay", str(delay),
                 "--go", str(go), "--cwd", str(project)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=str(REPO),
            )
            for _ in range(count)
        ]
        started = time.monotonic()
        go.touch()
        succeeded = timed_out = other = 0
        examples: list[str] = []
        for process in processes:
            stdout, stderr = process.communicate()
            result = last_json_line(stdout)
            outcome = result.get("outcome") if result else None
            if outcome == "ok":
                succeeded += 1
            elif outcome == "timeout":
                timed_out += 1
            else:
                other += 1
                detail = outcome or (stderr.strip().splitlines()[:1] or ["no outcome line"])[0]
                if len(examples) < 3:
                    examples.append(detail)
        wall = time.monotonic() - started
    line = f"N={count} D={delay:g}s succeeded={succeeded} timeout={timed_out} other={other} wall_s={wall:.3f}"
    if examples:
        line += f" other_examples={examples!r}"
    print(line, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ns", type=int, nargs="+", default=[4, 8, 12, 16])
    parser.add_argument("--delays", type=float, nargs="+", default=[0, 3])
    parser.add_argument("--hold-runs", type=int, default=7)
    parser.add_argument("--child", action="store_true", help="internal: one measured start")
    parser.add_argument("--hold", action="store_true", help="internal: sequential hold-time runs")
    parser.add_argument("--delay", type=float, default=0.0)
    parser.add_argument("--go", default="")
    parser.add_argument("--cwd", default="")
    args = parser.parse_args()
    if args.child:
        return run_child(args)
    if args.hold:
        return run_hold(args)
    if not FAKE_CODEX.exists():
        parser.error(f"fake runtime not found at {FAKE_CODEX} (run from a checkout)")
    run_hold_measurement(args.hold_runs)
    for count in args.ns:
        for delay in args.delays:
            run_case(count, delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
