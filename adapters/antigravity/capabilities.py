#!/usr/bin/env python
"""Capability detection for Google Antigravity CLI."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from agy_pty import EXIT_LAUNCH_FAILURE, EXIT_TIMEOUT, clean_terminal_output, decode_stream, run_pty
from reviewer_client import _write_deny_hook


CACHE_TTL_SECONDS = 300
_CACHE: dict[tuple[str, str, bool], tuple[float, dict[str, Any]]] = {}


def _agy_cmd() -> str:
    raw = os.environ.get("AGY_CMD", "agy")
    found = shutil.which(raw)
    if found:
        return str(Path(found).resolve())
    return raw


def _run_subprocess(argv: list[str], cwd: Path, timeout_seconds: float) -> tuple[int | None, str]:
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
        return completed.returncode, decode_stream(completed.stdout) + decode_stream(completed.stderr)
    except subprocess.TimeoutExpired as exc:
        output = decode_stream(exc.stdout) + decode_stream(exc.stderr)
        return EXIT_TIMEOUT, output + f"\n[subprocess timeout after {timeout_seconds}s]"
    except OSError:
        # AGY-21: launch failure = explicit status, no answer/version text.
        return EXIT_LAUNCH_FAILURE, ""


def _parse_flags(help_output: str) -> list[str]:
    flags: set[str] = set()
    for match in re.finditer(r"(?m)^\s+(--[a-zA-Z0-9][a-zA-Z0-9-]*)\b", help_output):
        flags.add(match.group(1))
    return sorted(flags)


def _parse_subcommands(help_output: str) -> list[str]:
    subcommands: set[str] = set()
    in_section = False
    for line in help_output.splitlines():
        if line.strip() == "Available subcommands:":
            in_section = True
            continue
        if not in_section:
            continue
        match = re.match(r"^\s{2,}([a-zA-Z][a-zA-Z0-9-]*)\s{2,}", line)
        if match:
            subcommands.add(match.group(1))
    return sorted(subcommands)


def _probe_live(cwd: Path, timeout_seconds: int) -> dict[str, Any]:
    prompt = "Reply with exactly: CAPABILITY_OK"
    gate_script = Path(__file__).with_name("review_gate.py").resolve()
    argv = [_agy_cmd(), "--mode=plan", "-p", prompt, "--print-timeout", "60s"]
    with tempfile.TemporaryDirectory(
        prefix=".codex-agy-reviewer-", dir=str(cwd.resolve())
    ) as temp:
        workspace = Path(temp).resolve()
        _write_deny_hook(workspace, gate_script)
        direct_exit, direct_raw = _run_subprocess(
            argv,
            workspace,
            timeout_seconds,
        )
        direct_output = clean_terminal_output(direct_raw)

        try:
            pty_exit, pty_raw = run_pty(
                argv,
                str(workspace),
                timeout_seconds,
            )
        except Exception:  # pragma: no cover - defensive diagnostics.
            pty_exit, pty_raw = EXIT_LAUNCH_FAILURE, ""
        pty_output = clean_terminal_output(pty_raw)

    return {
        "direct_stdout": {
            "exit_status": direct_exit,
            "ok": direct_exit == 0 and direct_output == "CAPABILITY_OK",
            "output": direct_output,
        },
        "pty": {
            "exit_status": pty_exit,
            "ok": pty_exit == 0 and pty_output == "CAPABILITY_OK",
            "output": pty_output,
        },
    }


def detect_capabilities(
    cwd: str | Path,
    *,
    include_live_probe: bool = False,
    timeout_seconds: int = 90,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Return detected Antigravity CLI capabilities.

    The default probe is free of LLM calls. Set include_live_probe=True only for
    smoke diagnostics; it sends a tiny prompt to Antigravity.
    """

    resolved_cwd = Path(cwd).resolve()
    agy_cmd = _agy_cmd()
    cache_key = (str(resolved_cwd), agy_cmd, include_live_probe)
    now = time.monotonic()
    if use_cache:
        cached = _CACHE.get(cache_key)
        if cached and now - cached[0] < CACHE_TTL_SECONDS:
            return cached[1]

    version_exit, version_raw = _run_subprocess([agy_cmd, "--version"], resolved_cwd, 15)
    help_exit, help_raw = _run_subprocess([agy_cmd, "--help"], resolved_cwd, 15)
    # AGY-21 remnant: only a successful probe's output is trusted. A timeout
    # (124) or other nonzero/None exit may carry partial help/version text.
    version_lines = clean_terminal_output(version_raw).splitlines() if version_exit == 0 else []
    version = version_lines[0] if version_lines and version_lines[0].strip() else None
    help_output = clean_terminal_output(help_raw) if help_exit == 0 else ""
    flags = _parse_flags(help_output)
    subcommands = _parse_subcommands(help_output)

    supports = {
        "print_flag": "--print" in flags,
        "prompt_alias": "--prompt" in flags,
        "print_timeout_flag": "--print-timeout" in flags,
        "model_flag": "--model" in flags,
        "effort_flag": "--effort" in flags,
        "add_dir_flag": "--add-dir" in flags,
        "sandbox_flag": "--sandbox" in flags,
        "output_format_flag": "--output-format" in flags,
        "models_subcommand": "models" in subcommands,
        "run_subcommand": "run" in subcommands,
        "app_server_subcommand": "app-server" in subcommands,
    }

    backend_recommendation = "pty" if os.name == "nt" else "subprocess"
    warnings: list[str] = []
    if os.name == "nt":
        warnings.append(
            "Windows direct stdout for `agy -p` can be empty; prefer PTY backend."
        )
    if not supports["model_flag"]:
        warnings.append("`--model` is unavailable; requests naming a model will be rejected.")
    if supports["run_subcommand"]:
        warnings.append("`agy run` detected; bridge can add a future run backend.")
    if supports["app_server_subcommand"]:
        warnings.append("`agy app-server` detected; verify before using as backend.")

    result: dict[str, Any] = {
        "agy_cmd": agy_cmd,
        "agy_version": version,
        "version_exit_status": version_exit,
        "help_exit_status": help_exit,
        "flags": flags,
        "subcommands": subcommands,
        "supports": supports,
        "backend_recommendation": backend_recommendation,
        "live_probe_included": include_live_probe,
        "live_probe": None,
        "warnings": warnings,
    }

    if include_live_probe:
        result["live_probe"] = _probe_live(resolved_cwd, timeout_seconds)
        direct_ok = bool(result["live_probe"]["direct_stdout"]["ok"])
        pty_ok = bool(result["live_probe"]["pty"]["ok"])
        if os.name == "nt" and not direct_ok and pty_ok:
            result["backend_recommendation"] = "pty"
        elif direct_ok:
            result["backend_recommendation"] = "subprocess"

    _CACHE[cache_key] = (now, result)
    return result
