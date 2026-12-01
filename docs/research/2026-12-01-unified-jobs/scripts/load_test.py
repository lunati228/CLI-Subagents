"""Load test for 0.2.58: five jobs at once, nested helpers, caps, depth, worktrees, heartbeats and peek.

Usage (from the repository root):

    python docs/research/2026-12-01-unified-jobs/scripts/load_test.py <empty scratch folder>

Everything runs in the scratch folder with its own CLI_SUBAGENTS_HOME, config.toml, Claude and
OpenCode homes and user folder; the real ~/.cli-subagents, ~/.claude and OpenCode profile are never
read or written. Workers are load_worker.py (no model calls). The config caps OpenCode at 2 jobs
(when_full = "queue") and Claude at 1 job per account on two accounts (when_full = "refuse"),
with max_depth = 2. Five OpenCode parents start together through `csa run --watch` (the manager
flow); four of them start a Claude helper (in the project, in a registered linked worktree of
it, in an unrelated folder, and once more in the project), and every helper tries to start one more
level. A torn status.json of a dead job sits in the jobs folder from the start.

A monitor parses every status.json twice a second, counts running jobs per pool and account and
calls peek on every parent. The script prints a JSON report and exits 1 if a rule broke.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[4]
WORKER = Path(__file__).with_name("load_worker.py")


def run(argv, **kwargs):
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)


def setup(scratch: Path) -> dict:
    home, user = scratch / "csa-home", scratch / "user"
    project, outside = scratch / "project", scratch / "outside"
    worktree = scratch / ".worktrees" / "project-wt"
    for folder in (home, user, project, outside, scratch / "claude-primary", scratch / "opencode"):
        folder.mkdir(parents=True)
    run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    (project / "README.md").write_text("load test\n", encoding="utf-8")
    run(["git", "add", "."], cwd=project, check=True)
    run(["git", "-c", "user.name=load", "-c", "user.email=load@example.invalid", "commit", "-qm", "init"],
        cwd=project, check=True)
    run(["git", "worktree", "add", "-q", "--detach", str(worktree)], cwd=project, check=True)
    # Workers get no CLI_SUBAGENTS_* variables (csa strips them), so a nested `csa start` must find the
    # fake through config.toml, never a real claude or opencode on PATH.
    if os.name == "nt":
        binary = scratch / "load_worker.cmd"
        binary.write_text(f'@"{sys.executable}" "{WORKER}" %*\r\n', encoding="utf-8")
    else:
        binary = scratch / "load_worker.sh"
        binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{WORKER}" "$@"\n', encoding="utf-8")
        binary.chmod(0o755)
    command = json.dumps([str(binary)])
    (home / "config.toml").write_text("\n".join([
        "max_depth = 2",
        "[sandbox]", "enabled = false",
        "[claude]", f"binary = {json.dumps(str(binary))}",
        f"primary = {json.dumps(str(scratch / 'claude-primary'))}", 'when_full = "refuse"',
        "max_jobs_per_account = 1", "include_primary = false",
        "[[claude.accounts]]", 'name = "a1"', f"home = {json.dumps(str(scratch / 'homes' / 'a1'))}",
        "[[claude.accounts]]", 'name = "a2"', f"home = {json.dumps(str(scratch / 'homes' / 'a2'))}",
        "[opencode]", f"binary = {json.dumps(str(binary))}", "max_jobs = 2", "max_jobs_per_account = 5",
        'when_full = "queue"', "",
    ]), encoding="utf-8")
    env = {**os.environ, "CLI_SUBAGENTS_HOME": str(home), "PYTHONPATH": str(ROOT / "src"),
           "CLI_SUBAGENTS_CLAUDE_COMMAND": command, "CLI_SUBAGENTS_OPENCODE_COMMAND": command,
           "CLAUDE_CONFIG_DIR": str(scratch / "claude-primary"), "CODEX_HOME": str(scratch / "codex"),
           "HOME": str(user), "USERPROFILE": str(user), "XDG_CONFIG_HOME": str(scratch / "opencode")}
    for key in ("CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID", "CLAUDE_CODE_SESSION_ID"):
        env.pop(key, None)
    # A torn record of a job whose runner is gone, as a PC restart left one on 2026-12-01.
    torn = home / "jobs" / "20261201-000000-dead00"
    torn.mkdir(parents=True)
    (torn / "spec.json").write_text(json.dumps({"job_id": torn.name, "runtime": "opencode", "prompt": "x",
                                                "cwd": str(project), "created": time.time() - 60}), encoding="utf-8")
    (torn / "runner.pid").write_text("99999999", encoding="utf-8")
    (torn / "status.json").write_bytes(b" " * 1311)
    return {"home": home, "project": project, "worktree": worktree, "outside": outside, "env": env, "torn": torn.name}


class Monitor(threading.Thread):
    def __init__(self, home: Path, env: dict) -> None:
        super().__init__(daemon=True)
        self.home, self.env = home, env
        self.stop = threading.Event()
        self.parents: list[str] = []
        self.samples = 0
        self.unparsable: dict[str, int] = {}
        self.max_running = {"opencode": 0, "claude": 0}
        self.max_per_account: dict[str, int] = {}
        self.peeks = 0
        self.peek_errors: list[str] = []
        sys.path.insert(0, str(ROOT / "src"))

    def run(self) -> None:
        os.environ.update({key: value for key, value in self.env.items() if key.startswith(("CLI_SUBAGENTS", "CLAUDE"))})
        from cli_subagents import peek
        from cli_subagents.fsutil import read_text  # retries Windows' sharing violation during a replace

        while not self.stop.is_set():
            self.samples += 1
            running = {"opencode": 0, "claude": 0}
            per_account: dict[str, int] = {}
            for folder in (self.home / "jobs").glob("*"):
                path = folder / "status.json"
                try:
                    status = json.loads(read_text(path))
                except FileNotFoundError:
                    continue
                except ValueError:
                    self.unparsable[folder.name] = self.unparsable.get(folder.name, 0) + 1
                    continue
                if status.get("state") == "running":
                    runtime = status.get("runtime")
                    running[runtime] = running.get(runtime, 0) + 1
                    if runtime == "claude" and status.get("account"):
                        per_account[status["account"]] = per_account.get(status["account"], 0) + 1
            for key, value in running.items():
                self.max_running[key] = max(self.max_running.get(key, 0), value)
            for key, value in per_account.items():
                self.max_per_account[key] = max(self.max_per_account.get(key, 0), value)
            for job in list(self.parents):
                try:
                    peek.snapshot(job)
                    self.peeks += 1
                except Exception as exc:  # noqa: BLE001 - every failure is a finding
                    self.peek_errors.append(f"{job}: {type(exc).__name__}: {exc}")
            time.sleep(0.5)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    scratch = Path(sys.argv[1]).resolve()
    scratch.mkdir(parents=True, exist_ok=False)
    ctx = setup(scratch)
    tasks = {
        "P1 helper in the project": f"WORK 8\nNEST claude {ctx['project']}",
        "P2 helper in a registered worktree": f"WORK 8\nNEST claude {ctx['worktree']}",
        "P3 helper outside the repo": f"WORK 8\nNEST claude {ctx['outside']}",
        "P4 second helper in the project": f"WORK 8\nNEST claude {ctx['project']}",
        "P5 no helper": "WORK 8",
    }
    monitor = Monitor(ctx["home"], ctx["env"])
    monitor.start()
    began = time.monotonic()
    procs = {}
    for name, task in tasks.items():
        procs[name] = subprocess.Popen(
            [sys.executable, "-m", "cli_subagents", "run", "--watch", "--every", "3", "--runtime", "opencode",
             "--model", "opencode/fake-parent", "--access", "read", "--cwd", str(ctx["project"]), task],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            env=ctx["env"])
    outputs, started_after, jobs_of = {}, {}, {}
    readers = []

    def read(name, proc):
        lines = []
        for line in proc.stdout:
            if line.startswith("[csa] started job ") and name not in jobs_of:
                jobs_of[name] = line.split()[-1]
                started_after[name] = round(time.monotonic() - began, 2)
                monitor.parents.append(jobs_of[name])
            lines.append(line.rstrip("\n"))
        outputs[name] = lines

    for name, proc in procs.items():
        thread = threading.Thread(target=read, args=(name, proc), daemon=True)
        thread.start()
        readers.append(thread)
    for name, proc in procs.items():
        proc.wait(timeout=600)
    for thread in readers:
        thread.join(10)
    elapsed = round(time.monotonic() - began, 1)
    monitor.stop.set()
    monitor.join(5)

    sys.path.insert(0, str(ROOT / "src"))
    os.environ.update({key: value for key, value in ctx["env"].items() if key.startswith(("CLI_SUBAGENTS", "CLAUDE"))})
    from cli_subagents import jobs

    report: dict = {"elapsed_seconds": elapsed, "parents": {}, "helpers": [], "problems": []}
    for name in tasks:
        job = jobs_of.get(name)
        lines = outputs.get(name, [])
        status = jobs.read_status(job) if job else {}
        result = jobs.read_result(job).get("result") if job else ""
        report["parents"][name] = {
            "job": job, "started_after_s": started_after.get(name), "exit": procs[name].returncode,
            "outcome": status.get("outcome"),
            "queued_s": round(float(((status.get("attempts") or [{}])[0]).get("started_at") or 0)
                              - float(status.get("created_at") or 0), 1),
            "heartbeat_lines": sum(" steps, " in line or " step, " in line or "queued:" in line for line in lines),
            "last_line_of_summary": next((line for line in lines if line.startswith("[csa] DONE") or line.startswith("[csa] FAILED")), None),
            "result": result,
        }
        if not job or not any(line.startswith(f"[csa] DONE · success · job {job}") for line in lines):
            report["problems"].append(f"{name}: watch did not end with DONE for its job")
    every = sorted(path.name for path in (ctx["home"] / "jobs").glob("*") if path.is_dir())
    for job in every:
        status = jobs.read_status(job)
        spec = json.loads((ctx["home"] / "jobs" / job / "spec.json").read_text(encoding="utf-8"))
        if spec.get("depth") == 2:
            report["helpers"].append({"job": job, "runtime": status.get("runtime"), "account": status.get("account"),
                                      "outcome": status.get("outcome"), "cwd": spec.get("cwd"),
                                      "result": (jobs.read_result(job).get("result") or "")[:300]})
    torn = jobs.read_status(ctx["torn"])
    report["torn_record"] = {"state": torn.get("state"), "outcome": torn.get("outcome"), "damaged": torn.get("damaged")}
    report["monitor"] = {"samples": monitor.samples, "max_running": monitor.max_running,
                         "max_per_claude_account": monitor.max_per_account,
                         "unparsable_status_reads": monitor.unparsable, "peeks": monitor.peeks,
                         "peek_errors": monitor.peek_errors[:5]}
    bad_files = []
    for job in every:
        try:
            json.loads((ctx["home"] / "jobs" / job / "status.json").read_text(encoding="utf-8"))
        except ValueError:
            bad_files.append(job)
    report["status_files_unparsable_at_end"] = bad_files

    results = {name: entry["result"] or "" for name, entry in report["parents"].items()}
    if monitor.max_running["opencode"] > 2:
        report["problems"].append(f"OpenCode ran {monitor.max_running['opencode']} jobs at once (cap 2)")
    if monitor.max_running["opencode"] < 2:
        report["problems"].append("OpenCode never ran 2 jobs at once: the torn record may hold a slot")
    if any(count > 1 for count in monitor.max_per_account.values()):
        report["problems"].append(f"a Claude account ran more than 1 job: {monitor.max_per_account}")
    if "refused" not in results["P3 helper outside the repo"] or "outside the parent job" not in results["P3 helper outside the repo"]:
        report["problems"].append("the helper outside the repository was not refused")
    if ": success:" not in results["P2 helper in a registered worktree"]:
        report["problems"].append("the helper in the registered worktree did not run")
    for helper in report["helpers"]:
        if "depth-2 start refused" not in helper["result"]:
            report["problems"].append(f"helper {helper['job']} could start a third level")
    if {job: count for job, count in monitor.unparsable.items() if job != ctx["torn"]} or bad_files:
        report["problems"].append("a status.json could not be parsed")
    if monitor.peek_errors:
        report["problems"].append("peek failed")
    if torn.get("outcome") != "lost":
        report["problems"].append("the torn record was not marked lost")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
