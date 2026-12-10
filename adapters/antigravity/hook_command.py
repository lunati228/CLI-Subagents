"""Build Antigravity hook commands without fragile Windows shell quoting."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

# Mirrors GATE-31 SHELL_SIGNIFICANT in src/cli_subagents/agy_review/install.py
# (incl comma) plus apostrophe and parentheses (AGY-30 residual): list2cmdline
# leaves these bare, so a shell would split or expand them instead of running
# this command. Parentheses were previously rejected only for bridge paths in
# bootstrap_local; the broker path check in agy_adapter uses this same set.
SHELL_SIGNIFICANT = frozenset('"&<>^%`$;,|\'()')


def shell_significant_chars(text: str) -> list[str]:
    return sorted({char for char in text if char.isspace() or char in SHELL_SIGNIFICANT})


def python_command_prefix() -> list[str]:
    """Return a Python command prefix safe for Antigravity's Windows hook runner.

    Antigravity CLI 1.1.5 passes quoted hook executables to cmd.exe with the
    quote characters escaped. When the current interpreter lives below
    ``Program Files``, use the standard Windows Python launcher instead. The
    installed bridge venv path has no spaces and therefore uses its own Python.
    """

    executable = str(Path(sys.executable).resolve())
    if os.name == "nt" and any(char.isspace() for char in executable):
        launcher = Path(os.environ.get("WINDIR", r"C:\Windows")) / "py.exe"
        if launcher.is_file():
            return [str(launcher), f"-{sys.version_info.major}.{sys.version_info.minor}"]
    return [executable]


def hook_command(argv: list[str]) -> str:
    """Return a command string, rejecting arguments the hook runner mangles."""

    for argument in argv:
        bad = shell_significant_chars(argument)
        if bad:
            shown = ", ".join(repr(char) for char in bad)
            raise ValueError(
                f"Antigravity hook command argument {argument!r} contains "
                f"shell-significant character(s) {shown}; agy runs the hook "
                "through a shell without quoting, so move the bridge/Python to "
                "a path without them (variable paths belong in the encoded "
                "hook configuration instead)"
            )
    return subprocess.list2cmdline(argv)
