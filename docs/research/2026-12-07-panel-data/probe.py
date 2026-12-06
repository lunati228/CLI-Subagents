"""Reproduce the panel feed measurements from the repository root with PYTHONPATH=src."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


BASELINE = "838a3bd5f94220cd5d3d1eff3139d69c55233368"
FIXTURE = Path("tests/fixtures/agy-usage.json").resolve()
BASELINE_MODULES = ("runtimes.antigravity", "usage_view", "peek", "cli")


def _child(baseline, args, *, live=False):
    from cli_subagents import cli

    if baseline:
        import importlib

        for name in BASELINE_MODULES:
            module = importlib.import_module(f"cli_subagents.{name}")
            path = "src/cli_subagents/" + name.replace(".", "/") + ".py"
            source = (baseline / f"{name}.py").read_bytes()
            exec(compile(source, path, "exec"), vars(module))
    if live:
        from cli_subagents.config import load_config

        config = load_config()
        cli.load_config = lambda: config
    return cli.main(args)


def timed(args, *, label, baseline=False, live=False, env=None):
    command = [sys.executable, __file__, "--child"]
    if baseline:
        command.extend(("--baseline", str(baseline)))
    if live:
        command.append("--live")
    start = time.perf_counter()
    result = subprocess.run([*command, *args], env=env, encoding="utf-8", capture_output=True)
    elapsed = time.perf_counter() - start
    print(f"{label} {elapsed:.3f}s (exit {result.returncode})")
    if result.returncode:
        print(result.stderr.splitlines()[-1])
        return {}
    return json.loads(result.stdout)


def agy_rows(data):
    return [{"account": row["account"], "windows": [
        {"group": window["group"], "name": window["name"]} for window in row["windows"]
    ]} for row in data["accounts"] if row["runtime"] == "antigravity"]


def seed_jobs(home):
    for index in range(120):
        folder = home / "jobs" / f"demo-{index:03d}"
        folder.mkdir(parents=True)
        helper = index == 118
        matching = index == 119
        spec = {"runtime": "codex", "model": "gpt-6.2-sol", "prompt": "[depth 1 of 2]\n\nInspect the panel",
                "host_session_id": "panel-session" if matching else None, "access": "read"}
        if helper:
            spec["parent_job"] = "demo-119"
        status = {"state": "running" if matching else "done", "account": "primary",
                  "started_at": 1796500000, "updated_at": 1796500010}
        if not matching:
            status.update(outcome="success", finished_at=1796500010)
        events = [{"type": "item.started", "item": {"id": "item_0", "type": "command_execution",
                   "command": r'''"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe" -Command 'git status' '''}}]
        if not matching:
            events.append({"type": "turn.completed", "usage": {
                "input_tokens": 1000, "cached_input_tokens": 600, "output_tokens": 100,
                "cache_write_input_tokens": 100}})
        for name, value in (("spec.json", spec), ("status.json", status)):
            (folder / name).write_text(json.dumps(value), encoding="utf-8")
        (folder / "events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")


def run(live):
    print("Fixture SHA-256", hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        old_source = root / "baseline-source"
        old_source.mkdir()
        for module in BASELINE_MODULES:
            path = "src/cli_subagents/" + module.replace(".", "/") + ".py"
            (old_source / f"{module}.py").write_bytes(subprocess.check_output(["git", "show", f"{BASELINE}:{path}"]))
        fake = root / "agy.py"
        fake.write_text(
            "import shutil, sys, time\n"
            "if sys.argv[2] == '--version':\n"
            "    print('1.5.25')\n"
            "else:\n"
            "    time.sleep(2.8)\n"
            "    with open(sys.argv[1], 'rb') as fixture:\n"
            "        shutil.copyfileobj(fixture, sys.stdout.buffer)\n",
            encoding="utf-8",
        )
        fake_env = {**os.environ, "CLI_SUBAGENTS_AGY_COMMAND": json.dumps([sys.executable, str(fake), str(FIXTURE)]),
                    "CLAUDE_CONFIG_DIR": str(root / "claude"), "CODEX_HOME": str(root / "codex"),
                    "HOME": str(root), "USERPROFILE": str(root)}
        for baseline in (True, False):
            name = "baseline" if baseline else "branch"
            source = old_source if baseline else None
            home = root / name
            home.mkdir()
            (home / "config.toml").write_text(
                '[codex]\nplan = "pro"\n[[antigravity.accounts]]\nname = "extra"\nhome = "extra"\n',
                encoding="utf-8",
            )
            seed_jobs(home)
            for temperature in ("cold", "warm"):
                data = timed(["--home", str(home), "usage", "--json"], label=f"{name} fixture usage {temperature}",
                             baseline=source, env=fake_env)
                print(json.dumps(agy_rows(data)))
            if not baseline:
                for _ in range(3):
                    timed(["--home", str(home), "usage", "--json", "--cached"],
                          label=f"{name} fixture usage cached", env=fake_env)
            jobs = ["--home", str(home), "jobs", "--json", "--all"]
            if not baseline:
                jobs.extend(("--session", "panel-session"))
            for _ in range(3):
                data = timed(jobs, label=f"{name} fixture jobs", baseline=source, env=fake_env)
            if not baseline:
                print(json.dumps(data["jobs"], indent=2))
            if live:
                for temperature in ("cold", "warm"):
                    data = timed(["--home", str(root / f"{name}-live"), "usage", "--json"],
                                 label=f"{name} live usage {temperature}", baseline=source, live=True)
                    print(json.dumps(agy_rows(data)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--baseline", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--live", action="store_true", help="Also run the local agy usage command with the configured logins.")
    options, rest = parser.parse_known_args()
    if options.child:
        sys.exit(_child(options.baseline, rest, live=options.live))
    run(options.live)
