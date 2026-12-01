"""Fake worker for the load test: stands in for `claude -p` and `opencode run`, never calls a model.

It works for a few seconds (tool events every second), and when its prompt asks for it, starts a
nested helper through the real `csa start` with the environment csa gave it, then reports what
happened in its result. Prompt keywords (one per line):

    WORK <seconds>          how long to work (default 6)
    NEST <runtime> <folder> start a helper in that folder and wait for it (up to 120 s)
    TRYNEST                 try to start a helper and report the refusal (a depth-2 helper)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

SRC = Path(__file__).resolve().parents[4] / "src"


def say(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def csa(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run([sys.executable, "-m", "cli_subagents", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=300)


def start_helper(runtime: str, folder: str) -> str:
    done = csa("start", "--runtime", runtime, "--cwd", folder, "--access", "read", "--model", "fake-helper",
               "WORK 3\nTRYNEST")
    if done.returncode != 0:
        return f"helper refused: {(done.stderr or done.stdout).strip()[:300]}"
    job = json.loads(done.stdout)["job_id"]
    waited = csa("wait", job, "--timeout", "120")
    try:
        finished = json.loads(waited.stdout).get("finished") or []
    except ValueError:
        finished = []
    if not finished:
        return f"helper {job} did not finish within 120 s"
    return f"helper {job}: {finished[0].get('outcome')}: {str(finished[0].get('result') or '')[:300]}"


def main() -> int:
    argv = sys.argv[1:]
    if argv == ["--version"]:
        print("2.1.4")
        return 0
    prompt = sys.stdin.read()
    opencode = bool(argv) and argv[0] == "run"
    session = f"load-{os.getpid()}"
    lines = [line.strip() for line in prompt.splitlines()]
    seconds = next((float(line.split()[1]) for line in lines if line.startswith("WORK ")), 6.0)
    if opencode:
        say({"type": "step_start", "sessionID": session, "part": {"id": "s", "type": "step-start"}})
    else:
        say({"type": "system", "subtype": "init", "session_id": session, "model": "fake-load-worker"})
    notes = [f"depth {os.environ.get('CLI_SUBAGENTS_DEPTH')}, job {os.environ.get('CLI_SUBAGENTS_JOB_ID')}"]
    started = time.monotonic()
    step = 0
    while time.monotonic() - started < seconds:
        step += 1
        command = f"python -m pytest -q tests/test_{step}.py"
        if opencode:
            say({"type": "tool_use", "sessionID": session, "part": {"id": f"t{step}", "tool": "bash", "state": {
                "status": "completed", "input": {"command": command}, "output": f"{step} passed"}}})
        else:
            say({"type": "assistant", "session_id": session, "message": {"content": [
                {"type": "tool_use", "id": f"t{step}", "name": "Bash", "input": {"command": command}}]}})
            say({"type": "user", "session_id": session, "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"t{step}", "content": f"{step} passed"}]}})
        time.sleep(1.0)
    for line in lines:
        if line.startswith("NEST "):
            _, runtime, folder = line.split(" ", 2)
            notes.append(start_helper(runtime, folder))
        elif line == "TRYNEST":
            done = csa("start", "--runtime", "opencode", "--cwd", os.getcwd(), "--access", "read", "x")
            notes.append("depth-2 start " + ("refused: " + (done.stderr or done.stdout).strip()[:200]
                                             if done.returncode else "ALLOWED (unexpected)"))
    text = "\n".join(notes)
    if opencode:
        say({"type": "text", "sessionID": session, "part": {"id": "answer", "text": text}})
        say({"type": "step_finish", "sessionID": session, "part": {"id": "f", "reason": "stop", "cost": 0,
                                                                   "tokens": {"input": 1, "output": 1}}})
    else:
        say({"type": "result", "subtype": "success", "is_error": False, "result": text, "session_id": session,
             "total_cost_usd": 0.0, "num_turns": 1})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
