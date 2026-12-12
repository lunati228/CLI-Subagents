"""Measure named-account continuation before (09fabe0) and after (current HEAD) with fakes only.

Run from the repository root:

    python docs/research/2026-12-12-resume-other-account/measure.py [--before <worktree>]

The before tree is a scratch worktree of 09fabe0 at
C:/GitHub/Personal/.worktrees/CLI-Subagents-resume-account-u3-before by default
(override with --before or CSA_BEFORE_DIR). Each scenario runs in a temporary
CLI_SUBAGENTS_HOME with fake job records only: no real jobs, no model calls,
no `csa doctor --live`, and nothing under the real ~/.cli-subagents is read or
written. The worker below is generated into the temp folder and run twice,
once with PYTHONPATH=<before>/src and once with PYTHONPATH=<this repo>/src.
"""

import argparse
import datetime
import os
from pathlib import Path
import subprocess
import sys
import tempfile

WORKER = r'''
import contextlib
import io
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

mode = sys.argv[1]
root = Path(sys.argv[2]).resolve()
TASK = "map the area"
SESSION = "measure-session-1"
SEEDED_BYTES = 65536

csa_home = root / "csa"
primary = root / "primary"
project = root / "project"
user_home = root / "user"
explicit_home = root / "homes" / "claude" / "explicit1"
other_home = root / "homes" / "claude" / "other"
for folder in (csa_home, primary, project, user_home, explicit_home, other_home):
    folder.mkdir(parents=True, exist_ok=True)

os.environ.update({
    "CLI_SUBAGENTS_HOME": str(csa_home),
    "HOME": str(user_home),
    "USERPROFILE": str(user_home),
    "CLAUDE_CONFIG_DIR": str(primary),
    "CODEX_HOME": str(root / "codex-config"),
})
for key in ("CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID", "FAKE_CLAUDE_LIMITED", "FAKE_CLAUDE_SCENARIO",
            "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_AGENT",
            "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ORGANIZATION_UUID", "CLAUDE_CODE_USER_EMAIL"):
    os.environ.pop(key, None)
for key in list(os.environ):
    if key.startswith(("CODEX_THREAD", "CODEX_SANDBOX")):
        os.environ.pop(key)

(csa_home / "config.toml").write_text("\n".join([
    "[claude]",
    f"primary = {json.dumps(str(primary))}",
    'failover = "on-limit"',
    "",
    "[[claude.accounts]]",
    'name = "explicit1"',
    f"home = {json.dumps(str(explicit_home))}",
    "explicit_only = true",
    "",
    "[[claude.accounts]]",
    'name = "other"',
    f"home = {json.dumps(str(other_home))}",
    "",
]), encoding="utf-8")

from cli_subagents import cli, jobs, limits, usage_view  # noqa: E402

usage_view.refresh_claude = lambda config: None
limits._available_runtime = lambda runtime_name: False


def stopped(session, spec_account, status_account):
    status = jobs.create_job(runtime="claude", prompt=TASK, cwd=str(project),
                             account=spec_account, start=False)
    job_id = status["job_id"]
    jobs.update_status(job_id, state="done", outcome="success", session_id=session,
                       account=status_account, finished_at=time.time())
    return job_id


def labelled(name, value):
    print(f"{name}: {value}")


if mode == "before":
    origin = stopped(SESSION, "explicit1", "explicit1")
    labelled("origin job", origin)
    labelled("resume point", jobs.resume_point(origin))
    started = time.perf_counter()
    try:
        jobs.create_job(runtime="claude", prompt="go", cwd=str(project),
                        account="other", resume_job=origin, start=False)
        labelled("named-account continuation", "UNEXPECTEDLY ALLOWED")
    except ValueError as exc:
        labelled("named-account continuation refused", str(exc))
    labelled("refusal seconds", f"{time.perf_counter() - started:.4f}")

    out, err = io.StringIO(), io.StringIO()
    code = None
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            cli.main(["message", origin, "go", "--account", "other"])
    except SystemExit as exc:
        code = exc.code
    labelled("csa message --account exit code", code)
    print("csa message --account stderr (verbatim):")
    print(err.getvalue(), end="" if err.getvalue().endswith("\n") else "\n")
    print("RESULT_JSON " + json.dumps({"mode": mode, "origin": origin, "exit_code": code}))
else:
    origin = stopped(SESSION, "explicit1", "explicit1")
    labelled("origin job", origin)
    started = time.perf_counter()
    status = jobs.create_job(runtime="claude", prompt="go", cwd=str(project),
                             account="other", resume_job=origin, start=False)
    resume_seconds = time.perf_counter() - started
    spec = jobs.read_spec(status["job_id"])
    labelled("continuation job", spec.job_id)
    labelled("continuation account", spec.account)
    labelled("continuation resume_account", spec.resume_account)
    labelled("continuation resume_session", spec.resume_session)
    labelled("resume create seconds", f"{resume_seconds:.4f}")

    origin2 = stopped("measure-session-2", "explicit1", "explicit1")
    out, err = io.StringIO(), io.StringIO()
    started = time.perf_counter()
    with patch.object(jobs, "spawn_detached", return_value=os.getpid()), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["message", origin2, "phase 2", "--account", "other"])
    message_seconds = time.perf_counter() - started
    payload = json.loads(out.getvalue())
    new_spec = jobs.read_spec(payload["new_job"]["job_id"])
    labelled("csa message --account exit code", code)
    labelled("csa message account", new_spec.account)
    labelled("csa message resume_account", new_spec.resume_account)
    labelled("csa message changed", payload.get("changed"))
    labelled("csa message seconds", f"{message_seconds:.4f}")
    if err.getvalue():
        print("csa message stderr (verbatim):")
        print(err.getvalue(), end="")

    from cli_subagents.config import Account
    from cli_subagents.runtimes.claude import ClaudeRuntime, _project_dir_name

    seeded = (b'{"measure":"transcript padding line"}\n' * 4000)[:SEEDED_BYTES]
    assert len(seeded) == SEEDED_BYTES
    project_dir = _project_dir_name(str(project))
    source_file = explicit_home / "projects" / project_dir / f"{SESSION}.jsonl"
    source_file.parent.mkdir(parents=True, exist_ok=True)
    source_file.write_bytes(seeded)
    dest_file = other_home / "projects" / project_dir / f"{SESSION}.jsonl"
    started = time.perf_counter()
    moved = ClaudeRuntime().transfer_session(
        Account("explicit1", explicit_home), Account("other", other_home), SESSION, str(project))
    transfer_seconds = time.perf_counter() - started
    copied = dest_file.stat().st_size if dest_file.is_file() else 0
    intact = dest_file.is_file() and dest_file.read_bytes() == seeded
    labelled("transfer ok", moved)
    labelled("transcript bytes seeded", SEEDED_BYTES)
    labelled("transcript bytes copied", copied)
    labelled("transcript copy intact", intact)
    labelled("transfer seconds", f"{transfer_seconds:.4f}")
    labelled("fresh-start prompt bytes (same task text)", len(TASK.encode("utf-8")))
    labelled("task text", TASK)
    print("RESULT_JSON " + json.dumps({
        "mode": mode, "origin": origin, "continuation": spec.job_id,
        "account": spec.account, "resume_account": spec.resume_account,
        "resume_session": spec.resume_session, "resume_create_seconds": round(resume_seconds, 4),
        "cli_message_account": new_spec.account, "cli_message_resume_account": new_spec.resume_account,
        "message_seconds": round(message_seconds, 4), "transfer_ok": moved,
        "seeded_bytes": SEEDED_BYTES, "copied_bytes": copied, "copy_intact": intact,
        "transfer_seconds": round(transfer_seconds, 4),
        "fresh_prompt_bytes": len(TASK.encode("utf-8")),
    }))
'''


def git_short(path: Path) -> str:
    try:
        out = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=30)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def run_worker(python: str, src: Path, worker: Path, mode: str, root: Path) -> int:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(src)
    print(f"$ PYTHONPATH={src} {Path(python).name} <temp>/worker.py {mode} <temp-root>")
    done = subprocess.run([python, str(worker), mode, str(root)], env=env,
                          capture_output=True, text=True, timeout=300)
    sys.stdout.write(done.stdout)
    if done.stderr:
        print("worker stderr (verbatim):")
        sys.stdout.write(done.stderr)
    print(f"worker exit code: {done.returncode}")
    return done.returncode


def main() -> int:
    repo = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path,
                        default=Path(os.environ.get(
                            "CSA_BEFORE_DIR",
                            "C:/GitHub/Personal/.worktrees/CLI-Subagents-resume-account-u3-before")),
                        help="Scratch worktree of 09fabe0 (default: %(default)s)")
    parser.add_argument("--skip-before", action="store_true", help="Only run the after scenario")
    args = parser.parse_args()

    print("Named-account continuation: before/after with fakes only (no model calls).")
    print(f"Before commit: {git_short(args.before) if args.before.is_dir() else 'missing'} ({args.before})")
    print(f"After commit: {git_short(repo)} ({repo})")
    print("Machine: Windows 11, this PC")
    print(f"Date: {datetime.date.today().isoformat()}")
    print("Cost: $0 (fake job records in temporary homes only)")
    print()

    failures = 0
    with tempfile.TemporaryDirectory(prefix="csa-resume-account-measure-") as temp:
        base = Path(temp)
        worker = base / "worker.py"
        worker.write_text(WORKER, encoding="utf-8")
        if not args.skip_before:
            print("## Before")
            if not args.before.is_dir():
                print(f"before worktree missing: {args.before} (create it with: git worktree add --detach <path> 09fabe0)")
                failures += 1
            else:
                failures += run_worker(sys.executable, args.before / "src", worker, "before", base / "before")
            print()
        print("## After")
        failures += run_worker(sys.executable, repo / "src", worker, "after", base / "after")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
