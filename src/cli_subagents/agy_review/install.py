"""Wiring for agy: the hook command, the hooks.json entry and the settings the gate relies on."""

from __future__ import annotations

import copy
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Iterable

HOOK_SET = "cli-subagents-review"
HOOK_TIMEOUT = 90  # seconds; agy's default of 30 is too short for a cold reviewer call
STEER_TIMEOUT = 20
# The gate only answers auto_approve or deny. With "request-review" a hook that doesn't
# load leaves agy's headless default in place (commands, MCP calls and outside reads are
# refused), never "run everything" as "always-proceed" or "proceed-in-sandbox" would.
TOOL_PERMISSION = "request-review"
# Characters a shell reads as operators/expansion even unquoted (GATE-31); see hook_command.
SHELL_SIGNIFICANT = set('"&<>^%`$;,|')


def entry_script() -> Path:
    return Path(__file__).with_name("run_hook.py").resolve()


def _short_path(path: str) -> str:
    """The Windows 8.3 form of a path (no spaces), or the path unchanged."""

    if os.name != "nt" or not any(char.isspace() for char in path):
        return path
    try:
        import ctypes

        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetShortPathNameW(path, buffer, len(buffer)):
            return buffer.value
    except (OSError, AttributeError):
        pass
    return path


def hook_command(python: str | None = None, script: Path | None = None) -> str:
    """`<python> -I <run_hook.py>` (or another hook `script`), with no spaces or quotes (agy mangles quoted hook executables on Windows)."""

    parts = [_short_path(str(Path(python or sys.executable))), "-I", _short_path(str(script or entry_script()))]
    for part in parts:
        # GATE-31: list2cmdline leaves these bare, so the shell agy runs the hook through
        # would split (& | ;) or expand (%var%, ^, <, >, `, $) the command instead of
        # running this hook. Whitespace (incl. CR/LF) and quotes need quoting agy can't do.
        bad = sorted({char for char in part if char.isspace() or char in SHELL_SIGNIFICANT})
        if bad:
            shown = ", ".join(repr(char) for char in bad)
            raise ValueError(
                f"the hook command path {part!r} contains shell-significant character(s) {shown}; "
                "agy runs the hook through a shell without quoting, so move Python/CLI Subagents "
                "to a path without them")
    return subprocess.list2cmdline(parts)


def merged_hooks(user_hooks: Any, command: str, timeout: int = HOOK_TIMEOUT, steer: str | None = None) -> dict[str, Any]:
    """The user's hooks.json content plus the review gate as its own hook set.

    `steer` is a second command, run before each model call: it hands the worker new messages.
    """

    data = copy.deepcopy(user_hooks) if isinstance(user_hooks, dict) else {}
    data.pop(HOOK_SET, None)
    data[HOOK_SET] = {
        "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": timeout}]}],
        **({"PreInvocation": [{"type": "command", "command": steer, "timeout": STEER_TIMEOUT}]} if steer else {}),
    }
    return data


def _read_allow_rules(read_folders: Iterable[str | Path]) -> list[str]:
    """permissions.allow read rules for a job's folders: only each folder's exact `.git` entry.

    agy 1.5.24+ keeps its builtin protection on sensitive paths (.git, .env, ...) even when a hook
    approves the call, and a headless denial of one aborts the whole run. The exact `.git` rule is
    the one agy's own denial message prescribes for a worktree's `.git` file (the usual case when a
    job sits in a linked worktree). Ordinary in-workspace reads already work, so the folder itself
    gets no rule: a folder-wide allow could let agy skip the gate for .env and other secrets there.

    WARNING: a folder whose path contains "(" or ")" gets NO rule. agy's permission syntax is
    `read_file(path)` with no documented escaping, so such a path cannot be expressed (the adapter
    in adapters/antigravity/settings_guard.py likewise refuses it); the .git abort therefore stays
    possible for those cwds until agy documents a form. This is a known, deliberate skip.
    """

    rules: list[str] = []
    for folder in read_folders:
        text = os.path.normpath(str(folder)).replace("\\", "/")
        if "(" in text or ")" in text:
            continue
        # A root keeps its slash: "C:/" must not collapse to the malformed "C:", and its .git
        # entry is "C:/.git", not "C://.git".
        is_root = text == "/" or (len(text) == 3 and text[1] == ":" and text[2] == "/")
        if not text or (not is_root and not text.rstrip("/")):
            continue
        folder_text = text if is_root else text.rstrip("/")
        git_text = folder_text + ".git" if folder_text.endswith("/") else folder_text + "/.git"
        rule = f"read_file({git_text})"
        if rule not in rules:
            rules.append(rule)
    return rules


def gated_settings(user_settings: Any, read_folders: Iterable[str | Path] = ()) -> dict[str, Any]:
    """The user's settings.json content with the permission mode the gate relies on.

    With `read_folders` (a job's cwd and added folders), permissions.allow also gains a read rule
    for each folder's exact `.git` entry (see _read_allow_rules). The user's own rules are
    kept, nothing is added twice, and no write, command or network rule is introduced: secrets
    such as .env or .git/config get no rule of their own and stay with the review gate, which
    answers for every tool call before agy's permission layer applies.
    """

    data = copy.deepcopy(user_settings) if isinstance(user_settings, dict) else {}
    data["toolPermission"] = TOOL_PERMISSION
    rules = _read_allow_rules(read_folders)
    if rules:
        # Malformed user permissions are preserved verbatim (as before this parameter existed):
        # destroying a value we don't understand could drop rules the user relies on. Only a dict
        # `permissions` with an absent or list `allow` can take the new rules; anything else is
        # left exactly as the user wrote it and simply gets none.
        permissions = data.get("permissions")
        if permissions is None and "permissions" not in data:
            permissions = {}
            data["permissions"] = permissions
        if isinstance(permissions, dict):
            allow = permissions.get("allow")
            if allow is None and "allow" not in permissions:
                allow = []
                permissions["allow"] = allow
            if isinstance(allow, list):
                for rule in rules:
                    if rule not in allow:
                        allow.append(rule)
    return data
