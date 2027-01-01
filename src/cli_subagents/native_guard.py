"""PreToolUse hook for the apps' own subagent tools: `<python> -I <path>/native_guard.py [codex]`.

Without an argument it speaks Antigravity's hook format, whose commands can't carry quoted
arguments on Windows. Claude Code runs the same check as `csa hook inbox account-pin` from the plugin.

It only ever denies or stays silent, so the app's own approvals decide everything else. Sessions
without an account pin leave before anything of csa is imported: Antigravity runs this before
every shell command.
"""

import json
import os
import sys

HOOK_SET = "cli-subagents-pin"
LABEL = "CLI Subagents: checking the pinned account"
TARGETS = ("codex", "antigravity")
MATCHERS = {
    # Newer multi-agent versions put the tool in a namespace, by default as `collaborationspawn_agent`.
    "codex": "^[A-Za-z0-9_-]*spawn_agent$",
    "antigravity": "invoke_subagent|run_command|call_mcp_tool|mcp_.*subagent_(start|resume|message)",
}


def _any_pin():
    channel = os.environ.get("CLI_SUBAGENTS_INBOX")
    if channel:
        # An Antigravity worker has a temporary HOME; its message channel is <home>/jobs/<job>/channel.
        os.environ["CLI_SUBAGENTS_HOME"] = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(channel))))
    root = os.environ.get("CLI_SUBAGENTS_HOME") or os.path.join(os.path.expanduser("~"), ".cli-subagents")
    try:
        return any(name.endswith(".json") for name in os.listdir(os.path.join(os.path.expanduser(root), "state", "pins")))
    except FileNotFoundError:
        return False


def answer(host, payload):
    """The hook's JSON answer for one tool call; {} lets it pass."""

    from cli_subagents import pins

    reason = pins.guard(host, payload)
    if not reason:
        return {}
    if os.environ.get("CLI_SUBAGENTS_INBOX"):
        from cli_subagents.tools import neutral_text  # Antigravity workers don't see the product name

        reason = neutral_text(reason)
    return denial(host, reason)


def denial(host, reason):
    if host == "antigravity":
        return {"decision": "deny", "reason": reason}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def run(host):
    """Always exits 0 with valid JSON: both apps let a tool run when its hook fails."""

    try:
        raw = getattr(sys.stdin, "buffer", sys.stdin).read()  # always drained, so the app's write never blocks
        # A subagent in Claude Code shares its session's ids, so a pin it sets would bind the main session.
        pinned = _any_pin() or (host == "claude" and b'"agent_id"' in raw and b"pin" in raw)
    except OSError:
        raw, pinned = b"", True
    result = {}
    if pinned:
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("the hook input isn't a JSON object")
            result = answer(host, payload)
        except Exception as exc:
            result = denial(host, f"The user's account pin couldn't be checked ({type(exc).__name__}: {exc}), so nothing "
                                  "was started. Ask the user.")
    if result or host == "antigravity":
        sys.stdout.write(json.dumps(result))
    return 0


# Installing it


def _path(config, target):
    if target == "codex":
        return config.runtime("codex").primary / "hooks.json"
    from cli_subagents.context import gemini_dir

    return gemini_dir(config) / "config" / "hooks.json"


def _entry(target):
    from cli_subagents import fsutil
    from pathlib import Path

    script = Path(__file__).resolve()
    if target == "antigravity":
        from cli_subagents.agy_review.install import hook_command

        return {"type": "command", "command": hook_command(fsutil.python_executable(), script), "timeout": 20}
    from cli_subagents.hooks import shell_command

    command = shell_command([fsutil.python_executable(), "-I", str(script), "codex"])["command"]
    entry = {"type": "command", "command": command, "statusMessage": LABEL, "timeout": 20}
    if os.name == "nt":
        entry["commandWindows"] = command
    return entry


def _merge(target, data, entry):
    """`data` with exactly this entry of ours (none for None); None when nothing changes."""

    if target == "antigravity":
        merged = {key: value for key, value in data.items() if key != HOOK_SET}
        if entry:
            merged[HOOK_SET] = {"PreToolUse": [{"matcher": MATCHERS[target], "hooks": [entry]}]}
        return None if merged == data else merged
    hooks = data.get("hooks", {})
    groups = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
    if not isinstance(groups, list) or not all(isinstance(group, dict) and isinstance(group.get("hooks"), list)
                                               for group in groups):
        raise ValueError("hooks.PreToolUse isn't in the expected shape")
    wanted = {"matcher": MATCHERS[target], "hooks": [entry]} if entry else None
    kept = []
    for group in groups:
        others = [item for item in group["hooks"] if not isinstance(item, dict) or item.get("statusMessage") != LABEL]
        if len(others) == len(group["hooks"]):
            kept.append(group)
        elif others:
            kept.append({**group, "hooks": others})
        elif wanted:
            # Codex remembers trust by position, so ours stays where it was.
            kept.append(wanted)
            wanted = None
    if wanted:
        kept.append(wanted)
    if kept == groups:
        return None
    hooks = {**hooks, "PreToolUse": kept}
    if not kept:
        del hooks["PreToolUse"]
    return {**data, "hooks": hooks}


def _state(config, target):
    from cli_subagents.setup import _read_json_object

    _, data = _read_json_object(_path(config, target))
    if _merge(target, data, None) is None:
        return "not installed"
    return "stale" if _merge(target, data, _entry(target)) else "installed"


def installed(config, target):
    try:
        return _state(config, target) == "installed"
    except (OSError, ValueError):
        return False


def status(config, targets):
    lines = []
    for target in targets:
        try:
            state = _state(config, target)
        except (OSError, ValueError) as exc:
            state = f"can't be read: {exc}"
        if state == "installed" and target == "codex":
            state += " (check its trust with /hooks)"
        lines.append(f"{target}: {_path(config, target)}: {state}")
    return lines


def update(config, targets, install, dry_run):
    from cli_subagents.setup import _merge_json_file

    lines = []
    for target in targets:
        path = _path(config, target)
        if not path.parent.is_dir():
            lines.append(f"{target}: no setup at {path.parent}, skipped.")
            continue
        entry = _entry(target) if install else None
        changed, backup = _merge_json_file(path, lambda data: _merge(target, data, entry), dry_run=dry_run)
        verb = "install" if install else "remove"
        if not changed:
            lines.append(f"{target}: {path} unchanged.")
            continue
        lines.append(f"{target}: " + (f"would {verb}" if dry_run else verb.rstrip("e") + "ed") + f" the hook in {path}."
                     + (f" Backup: {backup}." if backup else ""))
        if install and target == "codex" and not dry_run:
            lines.append("codex: open /hooks and trust it. Until then Codex skips it.")
    return lines


if __name__ == "__main__":
    here = os.path.dirname(os.path.realpath(__file__))
    sys.path[:] = [entry for entry in sys.path if os.path.realpath(entry or ".") != here]
    sys.path.insert(0, os.path.dirname(here))
    sys.exit(run("codex" if "codex" in sys.argv[1:] else "antigravity"))
