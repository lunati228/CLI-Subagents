"""Load test for 0.2.59: Antigravity parents that start helpers, with caps, depth, access and folders.

Usage (from the repository root):

    python docs/research/2026-12-01-agy-helpers/scripts/load_test.py <empty scratch folder>

Everything runs in the scratch folder with its own CLI_SUBAGENTS_HOME, config.toml, Gemini, Claude
and user folders; the real ~/.cli-subagents, ~/.gemini and ~/.claude are never read or written. No
model is called: the Antigravity parents are tests/fake_agy.py, which runs the review hooks like agy
and really starts each approved MCP server from its own job home (without passing CLI_SUBAGENTS_*
on), and the Claude helpers are the 0.2.58 load_worker.py.

Config: max_depth = 2. Antigravity has the primary and one extra account, 2 jobs per account,
when_full = "queue". Claude has two accounts with an explicit max_jobs = 1 each, when_full = "refuse"
(only an explicit cap refuses; the plain max_jobs_per_account default lets the runner wait). Six Antigravity
parents start together through `csa run --watch` (the manager flow) at access=read:

    A1-A3  each start a Claude helper in the project and wait for it. A3 asks a few seconds later,
           while A1's and A2's helpers hold both Claude slots, so the cap refuses it. Each helper tries
           one more level.
    A4     starts a helper in a registered linked worktree of the project (allowed) and one outside
           the repository (refused).
    A5     asks for an edit helper (refused: the parent is read-only).
    A6     starts an Antigravity helper; that helper (depth 2) tries the helper tools itself.

A monitor parses every status.json twice a second, counts running jobs per runtime and account,
and peeks at every parent. The script prints a JSON report and exits 1 if a rule broke.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[4]
FAKE_AGY = ROOT / "tests" / "fake_agy.py"
WORKER = ROOT / "docs" / "research" / "2026-12-01-unified-jobs" / "scripts" / "load_worker.py"
TOKEN = Path(".gemini") / "antigravity-cli" / "antigravity-oauth-token"
PRODUCT = re.compile(r"cli[ _-]?subagents|\bcsa\b", re.IGNORECASE)


def run(argv, **kwargs):
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)


def call(tool: str, arguments: dict) -> dict:
    return {"name": "call_mcp_tool", "args": {"ServerName": "subagents", "ToolName": tool, "Arguments": arguments}}


def setup(scratch: Path) -> dict:
    home, user = scratch / "csa-home", scratch / "user"
    project, outside = scratch / "project", scratch / "outside"
    worktree = scratch / ".worktrees" / "project-wt"
    gemini = scratch / "gemini"
    for folder in (home, user, project, outside, gemini / "antigravity-cli", scratch / "claude-primary"):
        folder.mkdir(parents=True)
    run(["git", "init", "-q", "-b", "main"], cwd=project, check=True)
    (project / "README.md").write_text("load test\n", encoding="utf-8")
    run(["git", "add", "."], cwd=project, check=True)
    run(["git", "-c", "user.name=load", "-c", "user.email=load@example.invalid", "commit", "-qm", "init"],
        cwd=project, check=True)
    run(["git", "worktree", "add", "-q", "--detach", str(worktree)], cwd=project, check=True)
    token = scratch / "agy-homes" / "g1" / TOKEN
    token.parent.mkdir(parents=True)
    token.write_text("fake", encoding="utf-8")
    if os.name == "nt":
        claude = scratch / "load_worker.cmd"
        claude.write_text(f'@"{sys.executable}" "{WORKER}" %*\r\n', encoding="utf-8")
    else:
        claude = scratch / "load_worker.sh"
        claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{WORKER}" "$@"\n', encoding="utf-8")
        claude.chmod(0o755)
    agy_command = json.dumps([sys.executable, str(FAKE_AGY)])
    (home / "config.toml").write_text("\n".join([
        "max_depth = 2",
        "[sandbox]", "enabled = false",
        "[antigravity]", f"primary = {json.dumps(str(gemini / 'antigravity-cli'))}", 'failover = "on-limit"',
        "max_jobs_per_account = 2", "primary_max_jobs = 2", 'when_full = "queue"',
        'reviewer = "agy"', 'reviewer_model = "gemini-test"',
        "[[antigravity.accounts]]", 'name = "g1"', f"home = {json.dumps(str(scratch / 'agy-homes' / 'g1'))}",
        "[claude]", f"binary = {json.dumps(str(claude))}",
        f"primary = {json.dumps(str(scratch / 'claude-primary'))}", 'when_full = "refuse"',
        "max_jobs_per_account = 1", "include_primary = false",
        "[[claude.accounts]]", 'name = "c1"', f"home = {json.dumps(str(scratch / 'homes' / 'c1'))}", "max_jobs = 1",
        "[[claude.accounts]]", 'name = "c2"', f"home = {json.dumps(str(scratch / 'homes' / 'c2'))}", "max_jobs = 1",
        "",
    ]), encoding="utf-8")
    env = {**os.environ, "CLI_SUBAGENTS_HOME": str(home), "PYTHONPATH": str(ROOT / "src"),
           "CLI_SUBAGENTS_AGY_COMMAND": agy_command, "CLI_SUBAGENTS_CLAUDE_COMMAND": json.dumps([str(claude)]),
           # What the fake agy passes on to the MCP servers it starts, besides each entry's own env.
           "FAKE_AGY_MCP_ENV": json.dumps({"CLI_SUBAGENTS_AGY_COMMAND": agy_command}),
           "CLAUDE_CONFIG_DIR": str(scratch / "claude-primary"), "CODEX_HOME": str(scratch / "codex"),
           "HOME": str(user), "USERPROFILE": str(user)}
    for key in ("CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID", "CLAUDE_CODE_SESSION_ID", "FAKE_AGY_TOOLS",
                "SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
        env.pop(key, None)
    return {"home": home, "project": project, "worktree": worktree, "outside": outside, "env": env}


def task(name: str, calls: list[dict], sleep: float = 2) -> str:
    return f"{name}\nFAKE_AGY_SLEEP: {sleep}\nFAKE_AGY_TOOLS: {json.dumps(calls)}"


class Monitor(threading.Thread):
    def __init__(self, home: Path, env: dict) -> None:
        super().__init__(daemon=True)
        self.home, self.env = home, env
        self.stop = threading.Event()
        self.parents: list[str] = []
        self.samples = 0
        self.unparsable: dict[str, int] = {}
        self.max_running: dict[str, int] = {}
        self.max_per_account: dict[str, int] = {}
        self.peeks = 0
        self.peek_errors: list[str] = []
        sys.path.insert(0, str(ROOT / "src"))

    def run(self) -> None:
        os.environ.update({key: value for key, value in self.env.items() if key.startswith(("CLI_SUBAGENTS", "CLAUDE"))})
        from cli_subagents import peek
        from cli_subagents.fsutil import read_text

        while not self.stop.is_set():
            self.samples += 1
            running: dict[str, int] = {}
            per_account: dict[str, int] = {}
            for folder in (self.home / "jobs").glob("*"):
                try:
                    status = json.loads(read_text(folder / "status.json"))
                except FileNotFoundError:
                    continue
                except ValueError:
                    self.unparsable[folder.name] = self.unparsable.get(folder.name, 0) + 1
                    continue
                if status.get("state") == "running":
                    runtime = str(status.get("runtime"))
                    running[runtime] = running.get(runtime, 0) + 1
                    if status.get("account"):
                        key = f"{runtime}:{status['account']}"
                        per_account[key] = per_account.get(key, 0) + 1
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


def mcp_lines(result: str) -> list[tuple[str, dict]]:
    found = []
    for line in (result or "").splitlines():
        if line.startswith("mcp "):
            name, value = line[4:].split(": ", 1)
            found.append((name.split("/", 1)[1], json.loads(value)))
    return found


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    scratch = Path(sys.argv[1]).resolve()
    scratch.mkdir(parents=True, exist_ok=False)
    ctx = setup(scratch)
    project, worktree, outside = str(ctx["project"]), str(ctx["worktree"]), str(ctx["outside"])
    claude_helper = {"prompt": "WORK 8\nTRYNEST", "cwd": project, "access": "read", "runtime": "claude",
                     "model": "fake-helper"}
    wait = call("subagent_wait", {"job_ids": ["$JOB"], "timeout_seconds": 120})
    nested = task("A6 helper", [call("subagent_start", {"prompt": "x", "cwd": project, "access": "read"})], sleep=0)
    tasks = {
        "A1 Claude helper": task("A1", [call("subagent_start", claude_helper), wait]),
        "A2 Claude helper": task("A2", [call("subagent_start", claude_helper), wait]),
        # A3 asks a few seconds later, when A1's and A2's helpers hold both Claude slots.
        "A3 Claude helper": task("A3", [call("subagent_start", claude_helper), wait], sleep=6),
        "A4 worktree and outside": task("A4", [
            call("subagent_start", {**claude_helper, "cwd": outside}),
            call("subagent_start", {**claude_helper, "cwd": worktree, "prompt": "WORK 1\nTRYNEST"}), wait], sleep=20),
        "A5 edit helper from a read parent": task("A5", [call("subagent_start", {**claude_helper, "access": "edit"})]),
        "A6 Antigravity helper": task("A6", [call("subagent_start", {"prompt": nested, "cwd": project, "access": "read",
                                                                     "runtime": "antigravity", "model": "gemini-test"}),
                                             wait]),
    }
    monitor = Monitor(ctx["home"], ctx["env"])
    monitor.start()
    began = time.monotonic()
    procs = {}
    for index, (name, text) in enumerate(tasks.items()):
        if index == 3:
            time.sleep(1.5)  # A1-A3 take the first Antigravity slots
        procs[name] = subprocess.Popen(
            [sys.executable, "-m", "cli_subagents", "run", "--watch", "--every", "3", "--runtime", "antigravity",
             "--model", "gemini-test", "--access", "read", "--cwd", project, text],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            env=ctx["env"])
    outputs, jobs_of = {}, {}

    def read(name, proc):
        lines = []
        for line in proc.stdout:
            if line.startswith("[csa] started job ") and name not in jobs_of:
                jobs_of[name] = line.split()[-1]
                monitor.parents.append(jobs_of[name])
            lines.append(line.rstrip("\n"))
        outputs[name] = lines

    readers = [threading.Thread(target=read, args=(name, proc), daemon=True) for name, proc in procs.items()]
    for thread in readers:
        thread.start()
    for proc in procs.values():
        proc.wait(timeout=900)
    for thread in readers:
        thread.join(10)
    elapsed = round(time.monotonic() - began, 1)
    time.sleep(1)
    monitor.stop.set()
    monitor.join(5)

    sys.path.insert(0, str(ROOT / "src"))
    os.environ.update({key: value for key, value in ctx["env"].items() if key.startswith(("CLI_SUBAGENTS", "CLAUDE"))})
    from cli_subagents import jobs

    report: dict = {"elapsed_seconds": elapsed, "parents": {}, "helpers": [], "problems": []}
    calls_of: dict[str, list[tuple[str, dict]]] = {}
    for name in tasks:
        job = jobs_of.get(name)
        status = jobs.read_status(job) if job else {}
        result = jobs.read_result(job).get("result") if job else ""
        calls_of[name] = mcp_lines(result)
        gate = [line for line in (result or "").splitlines() if line.startswith("call_mcp_tool:")]
        report["parents"][name] = {
            "job": job, "exit": procs[name].returncode, "outcome": status.get("outcome"),
            "account": status.get("account"), "gate": gate,
            "calls": [(tool, value.get("error", "")[:160] or {key: value.get(key) for key in ("job_id", "state", "outcome")}
                       if tool != "subagent_wait" else
                       [(item.get("job_id"), item.get("outcome")) for item in value.get("finished", [])])
                      for tool, value in calls_of[name]],
        }
        if not job or not any(line.startswith(f"[csa] DONE · success · job {job}") for line in outputs.get(name, [])):
            report["problems"].append(f"{name}: watch did not end with DONE for its job")
        if any(decision != "call_mcp_tool: auto_approve" for decision in gate):
            report["problems"].append(f"{name}: a helper tool call did not pass the gate cleanly: {gate}")
        review_log = (ctx["home"] / "jobs" / str(job) / "review.jsonl")
        reviewed = [json.loads(line) for line in review_log.read_text(encoding="utf-8").splitlines()] if review_log.exists() else []
        if any(item.get("source") == "reviewer" for item in reviewed):
            report["problems"].append(f"{name}: a reviewer was asked about the parent's own helper tools")
        if PRODUCT.search(json.dumps(calls_of[name]).replace(json.dumps(str(scratch))[1:-1], "")):
            report["problems"].append(f"{name}: a helper tool answer names the product")
    every = sorted(path.name for path in (ctx["home"] / "jobs").glob("*") if path.is_dir())
    depth_of = {}
    for job in every:
        spec = json.loads((ctx["home"] / "jobs" / job / "spec.json").read_text(encoding="utf-8"))
        depth_of[job] = spec.get("depth")
        if spec.get("depth", 0) >= 2:
            status = jobs.read_status(job)
            report["helpers"].append({"job": job, "runtime": status.get("runtime"), "account": status.get("account"),
                                      "depth": spec.get("depth"), "can_delegate": spec.get("can_delegate"),
                                      "access": spec.get("access"), "outcome": status.get("outcome"),
                                      "cwd": spec.get("cwd"), "result": (jobs.read_result(job).get("result") or "")[:300]})
    report["jobs_by_depth"] = {str(depth): sum(1 for value in depth_of.values() if value == depth)
                               for depth in sorted(set(depth_of.values()))}
    report["monitor"] = {"samples": monitor.samples, "max_running": monitor.max_running,
                         "max_per_account": monitor.max_per_account, "unparsable_status_reads": monitor.unparsable,
                         "peeks": monitor.peeks, "peek_errors": monitor.peek_errors[:5]}

    starts = [value for name in ("A1 Claude helper", "A2 Claude helper", "A3 Claude helper")
              for tool, value in calls_of[name] if tool == "subagent_start"]
    refused_by_cap = [str(value["error"]).splitlines()[0] for value in starts if " running" in str(value.get("error", ""))]
    report["claude_starts"] = {"started": sum(1 for value in starts if value.get("job_id")), "refused_by_cap": refused_by_cap}
    a4 = [value for tool, value in calls_of["A4 worktree and outside"] if tool == "subagent_start"]
    a5 = [value for tool, value in calls_of["A5 edit helper from a read parent"] if tool == "subagent_start"]
    a6 = calls_of["A6 Antigravity helper"]
    if max(depth_of.values()) > 2:
        report["problems"].append("a job ran below depth 2")
    if any(helper["can_delegate"] for helper in report["helpers"]):
        report["problems"].append("a depth-2 helper could delegate")
    if any(helper["access"] != "read" for helper in report["helpers"]):
        report["problems"].append("a helper got more access than its read-only parent")
    if any(count > 2 for key, count in monitor.max_per_account.items() if key.startswith("antigravity:")):
        report["problems"].append(f"an Antigravity account ran more than 2 jobs: {monitor.max_per_account}")
    if any(count > 1 for key, count in monitor.max_per_account.items() if key.startswith("claude:")):
        report["problems"].append(f"a Claude account ran more than 1 job: {monitor.max_per_account}")
    if not refused_by_cap:
        report["problems"].append("three Claude helpers on two one-job accounts: no start was refused by the cap")
    if not ("outside the parent job" in str(a4[0].get("error", "")) and a4[1].get("job_id")):
        report["problems"].append("A4: the outside helper was not refused or the worktree helper did not start")
    if not (a5 and "can't start a helper with access=edit" in str(a5[0].get("error", ""))):
        report["problems"].append("A5: the edit helper was not refused")
    a6_helper = next((value.get("job_id") for tool, value in a6 if tool == "subagent_start"), None)
    a6_result = jobs.read_result(a6_helper).get("result") if a6_helper else ""
    report["a6_helper_answer"] = a6_result
    log = ctx["home"] / "jobs" / str(a6_helper) / "review.jsonl"
    a6_review = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    report["a6_helper_review"] = [{key: item.get(key) for key in ("tool", "summary", "decision", "source")} for item in a6_review]
    trusted = json.loads((ctx["home"] / "jobs" / str(a6_helper) / "review-context.json").read_text(encoding="utf-8"))
    report["a6_helper_trusted_servers"] = trusted.get("trusted_mcp_servers")
    if ("no MCP server named subagents" not in (a6_result or "") or "subagents" in trusted.get("trusted_mcp_servers", [])
            or not any(item.get("source") == "reviewer" for item in a6_review)):
        report["problems"].append("A6: the depth-2 Antigravity helper reached helper tools or was not reviewed")
    for helper in report["helpers"]:
        if helper["runtime"] == "claude" and helper["outcome"] == "success" and "depth-2 start refused" not in helper["result"]:
            report["problems"].append(f"helper {helper['job']} could start a third level")
    if monitor.unparsable or monitor.peek_errors:
        report["problems"].append("a status.json could not be parsed or peek failed")
    text = json.dumps(report, indent=2, ensure_ascii=False).replace(json.dumps(str(scratch))[1:-1], "<scratch>")
    print(text)
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
