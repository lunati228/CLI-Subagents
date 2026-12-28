"""Opt-in checkout context for cleanup work. No writes to provider settings."""

import argparse
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = ("plans/cleanup/PLAN.md", ".agents/skills/verify-csa/SKILL.md")


def context(root=ROOT):
    sys.path.insert(0, str(ROOT / "src"))
    from cli_subagents.context import required_context

    return required_context(str(root), list(DOCUMENTS))


def state_path(session):
    key = hashlib.sha256(session.encode()).hexdigest()
    git_dir = subprocess.check_output(["git", "rev-parse", "--absolute-git-dir"], cwd=ROOT, text=True)
    return Path(git_dir.strip()) / ("cleanup-" + key)


def challenge(body):
    return secrets.token_hex(12) + "-" + hashlib.sha256(body.encode()).hexdigest()


def validate(stored, answer, body):
    if not answer or stored != answer or not stored.endswith("-" + hashlib.sha256(body.encode()).hexdigest()):
        raise ValueError("Reopen the full cleanup plan and skill for this session after every compact or change.")


def packet(body, key):
    return f"{body}Cleanup receipt: {key}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("open", "check", "hook", "brief"))
    parser.add_argument("session")
    parser.add_argument("receipt", nargs="?")
    args = parser.parse_args()
    state = state_path(args.session)
    if args.action == "hook":
        event = json.load(sys.stdin)
        if event["session_id"] != args.session or Path(event["cwd"]).resolve() != ROOT:
            raise ValueError("Wrong cleanup session or checkout")
        if event["hook_event_name"] != "SessionStart":
            raise ValueError("Expected SessionStart")
    if args.action in ("open", "hook"):
        state.unlink(missing_ok=True)
        body = context()
        key = challenge(body)
        state.write_text(key, encoding="ascii")
        text = packet(body, key)
        if args.action == "hook":
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
        else:
            print(text)
        return
    body = context()
    validate(state.read_text(encoding="ascii"), args.receipt, body)
    subprocess.run(["git", "ls-files", "--error-unmatch", "--", *DOCUMENTS], cwd=ROOT, check=True,
                   stdout=subprocess.DEVNULL)
    subprocess.run(["git", "diff", "--exit-code", "--quiet", "--", *DOCUMENTS], cwd=ROOT, check=True)
    if args.action == "brief":
        task = sys.stdin.read().strip()
        if not task:
            raise ValueError("Supply the approved task on stdin")
        print(packet(body, args.receipt) + "\n" + task)
    else:
        subprocess.run(["git", "diff", "--cached", "--check"], cwd=ROOT, check=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Cleanup stopped: {error}")
