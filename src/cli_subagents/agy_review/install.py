"""Wiring for agy: the hook command, the hooks.json entry and the settings the gate relies on."""

from __future__ import annotations

import copy
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

HOOK_SET = "cli-subagents-review"
HOOK_TIMEOUT = 90  # seconds; agy's default of 30 is too short for a cold reviewer call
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


def hook_command(python: str | None = None) -> str:
    """`<python> -I <run_hook.py>`, with no spaces or quotes (agy mangles quoted hook executables on Windows)."""

    parts = [_short_path(str(Path(python or sys.executable))), "-I", _short_path(str(entry_script()))]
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


def merged_hooks(user_hooks: Any, command: str, timeout: int = HOOK_TIMEOUT) -> dict[str, Any]:
    """The user's hooks.json content plus the review gate as its own hook set."""

    data = copy.deepcopy(user_hooks) if isinstance(user_hooks, dict) else {}
    data.pop(HOOK_SET, None)
    data[HOOK_SET] = {
        "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command, "timeout": timeout}]}]
    }
    return data


def gated_settings(user_settings: Any) -> dict[str, Any]:
    """The user's settings.json content with the permission mode the gate relies on."""

    data = copy.deepcopy(user_settings) if isinstance(user_settings, dict) else {}
    data["toolPermission"] = TOOL_PERMISSION
    return data
