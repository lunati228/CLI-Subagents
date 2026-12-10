#!/usr/bin/env python
"""Execution adapter for Antigravity CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from agy_pty import clean_terminal_output, run_pty
from approved_exec import approved_shell_name
from hook_command import shell_significant_chars
from capabilities import detect_capabilities
from executor_workspace import gated_executor_workspace


class PromptTooLargeError(ValueError):
    """The fully assembled prompt (incl. execution contract) exceeds the limit."""

    def __init__(
        self, prompt_chars: int, max_prompt_chars: int, execution_prompt: str | None = None
    ):
        super().__init__(
            f"Prompt is too large for Antigravity delegation: {prompt_chars} chars. "
            f"Limit is {max_prompt_chars}. Pass file paths and focused questions instead."
        )
        self.prompt_chars = prompt_chars
        self.max_prompt_chars = max_prompt_chars
        self.execution_prompt = execution_prompt


def _with_execution_contract(
    prompt: str,
    *,
    project_root: Path,
    request_dir: Path,
    broker_path: Path,
    approval_id: str,
) -> str:
    request_path = request_dir / f"{approval_id}.json"
    request_example = json.dumps(
        {
            "cwd": str(project_root),
            "command": "<exact command>",
            "timeout_seconds": 300,
        },
        separators=(",", ":"),
    )
    broker_command = broker_path.as_posix()
    # AGY-30: the broker path is interpolated unquoted into a terminal command
    # line; reject shell-significant chars (GATE-31 list plus ' and ()) instead
    # of quoting that list2cmdline-style quoting would leave bare.
    bad = shell_significant_chars(broker_command)
    if bad:
        shown = ", ".join(repr(char) for char in bad)
        raise ValueError(
            f"broker path {broker_command!r} contains shell-significant "
            f"character(s) {shown}; move the bridge to a path without them"
        )
    return f"""{prompt}

Mandatory terminal execution contract:
- Never call a terminal command directly; headless Antigravity will deny it.
- For each terminal command, first use the workspace file-write tool to write
  exactly one UTF-8 JSON object to `{request_path}` with exactly these fields:
  `{request_example}`.
- Then call the terminal tool with exactly this command line:
  `{broker_command} {approval_id}`
- Wait for that call to finish before creating the next request. The broker
  removes the request after consuming a separate reviewer's signed one-use
  approval. If the reviewer denies it, do not bypass or rephrase the command.
- Write each command for {approved_shell_name()}, the shell the broker
  executes approved commands under.
"""


def validate_model_effort_flags(
    *,
    model: str | None,
    effort: str | None,
    capabilities: dict[str, Any],
) -> tuple[bool, bool]:
    """Reject model/effort when the installed AGY lacks the flags (AGY-25).

    Shared by run_agy_print and mcp_server, which calls it before enforcing
    bridge settings so a refusal never persists a new trust grant.
    """

    supports = capabilities.get("supports", {}) if isinstance(capabilities, dict) else {}
    supports_model_flag = bool(supports.get("model_flag"))
    supports_effort_flag = bool(supports.get("effort_flag"))
    if model and not supports_model_flag:
        raise RuntimeError("Installed AGY does not support --model; refusing settings-file fallback.")
    if effort and not supports_effort_flag:
        raise RuntimeError("Installed AGY does not support --effort.")
    return supports_model_flag, supports_effort_flag


def _build_print_args(
    *,
    agy_cmd: str,
    prompt: str,
    timeout: str,
    model: str | None,
    effort: str | None,
    supports_model_flag: bool,
    supports_effort_flag: bool,
    add_dirs: list[Path],
) -> list[str]:
    args = [agy_cmd, "--mode=accept-edits"]
    if model and supports_model_flag:
        args.extend(["--model", model])
    if effort and supports_effort_flag:
        args.extend(["--effort", effort])
    for directory in add_dirs:
        args.append(f"--add-dir={directory}")
    args.extend([f"--print={prompt}", f"--print-timeout={timeout}"])
    return args


def run_agy_print(
    *,
    prompt: str,
    cwd: Path,
    model: str | None,
    effort: str | None,
    timeout: str,
    wall_timeout_seconds: float,
    add_dirs: list[Path],
    audit_dir: Path,
    capabilities: dict[str, Any] | None = None,
    max_prompt_chars: int | None = None,
) -> dict[str, Any]:
    """Run `agy -p` through the selected backend and return captured output."""

    caps = capabilities or detect_capabilities(cwd)
    supports_model_flag, supports_effort_flag = validate_model_effort_flags(
        model=model, effort=effort, capabilities=caps
    )
    agy_cmd = str(caps.get("agy_cmd") or os.environ.get("AGY_CMD") or "agy")
    execution_prompt = prompt
    workspace_dirs: list[Path] = []
    for directory in [cwd, *add_dirs]:
        if directory not in workspace_dirs:
            workspace_dirs.append(directory)
    with gated_executor_workspace(
        project_root=cwd,
        objective=prompt,
        agy_cmd=agy_cmd,
        audit_dir=audit_dir,
    ) as harness:
        execution_prompt = _with_execution_contract(
            prompt,
            project_root=cwd,
            request_dir=harness.request_dir,
            broker_path=harness.broker_path,
            approval_id=harness.approval_id,
        )
        if max_prompt_chars is not None and len(execution_prompt) > max_prompt_chars:
            raise PromptTooLargeError(
                len(execution_prompt), max_prompt_chars, execution_prompt
            )
        args = _build_print_args(
            agy_cmd=agy_cmd,
            prompt=execution_prompt,
            timeout=timeout,
            model=model,
            effort=effort,
            supports_model_flag=supports_model_flag,
            supports_effort_flag=supports_effort_flag,
            # Explicitly mount the short-lived harness so Antigravity treats
            # its `.agents/hooks.json` as a workspace customization. The real
            # project roots follow and remain the only user-data roots that
            # the gate authorizes.
            add_dirs=[harness.workspace, *workspace_dirs],
        )
        backend = "pty" if os.name == "nt" else "subprocess"
        used_cli_model_flag = bool(model and supports_model_flag)
        exitstatus, raw_output = run_pty(
            args, str(harness.workspace), wall_timeout_seconds
        )

    backend_warning = None
    output_source = raw_output
    if raw_output.startswith("[pty unavailable:"):
        first_line, _separator, remainder = raw_output.partition("\n")
        backend_warning = first_line.strip()
        output_source = remainder

    return {
        "prompt_chars": len(execution_prompt),
        "execution_prompt": execution_prompt,
        "exit_status": exitstatus,
        "raw_output": raw_output,
        "output": clean_terminal_output(output_source),
        "backend": backend,
        "backend_warning": backend_warning,
        "used_cli_model_flag": used_cli_model_flag,
        "used_settings_model_fallback": False,
        "args_shape": [
            arg if not arg.startswith("--print=") else "--print=<prompt>"
            for arg in args
        ],
    }
