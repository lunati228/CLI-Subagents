#!/usr/bin/env python
"""Execute one command only after consuming a signed reviewer approval."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys

from broker_security import (
    consume_approval,
    default_approval_dir,
    default_secret_path,
    is_inside,
    parse_request,
    read_request_bytes,
    request_digest,
    validate_approval_id,
)


ALLOWED_ENV_KEYS = {
    "ALLUSERSPROFILE",
    "APPDATA",
    "CARGO_HOME",
    "CI",
    "COLORTERM",
    "COMMONPROGRAMFILES",
    "COMMONPROGRAMFILES(X86)",
    "COMMONPROGRAMW6432",
    "COMSPEC",
    "CONDA_PREFIX",
    "DOTNET_ROOT",
    "GOPATH",
    "GOROOT",
    "HOME",
    "HOMEDRIVE",
    "HOMEPATH",
    "JAVA_HOME",
    "LANG",
    "LC_ALL",
    "LOCALAPPDATA",
    "NO_COLOR",
    "NODE_ENV",
    "NUMBER_OF_PROCESSORS",
    "OS",
    "PATH",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "PSMODULEPATH",
    "PUBLIC",
    "PYTHONPATH",
    "PYTHONUTF8",
    "RUSTUP_HOME",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TERM",
    "TMP",
    "USERPROFILE",
    "VIRTUAL_ENV",
    "WINDIR",
}


def sanitized_environment() -> dict[str, str]:
    """Build a minimal allowlisted environment so unrelated secrets never reach approved commands."""

    return {key: value for key, value in os.environ.items() if key.upper() in ALLOWED_ENV_KEYS}


def _windows_taskkill() -> str:
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")


def run_approved_command(command: str, cwd: str, timeout_seconds: int) -> int:
    env = sanitized_environment()
    kwargs = {
        "cwd": cwd,
        "shell": True,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(command, **kwargs)
    try:
        return int(process.wait(timeout=timeout_seconds))
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(
                [_windows_taskkill(), "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
                env=env,
                timeout=15,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
        raise


def main() -> int:
    if len(sys.argv) != 2:
        print("reviewed-exec: expected exactly one command-request path", file=sys.stderr)
        return 64

    try:
        approval_id = validate_approval_id(sys.argv[1])
        approval = consume_approval(
            approval_id=approval_id,
            secret_path=default_secret_path(),
            approval_dir=default_approval_dir(),
        )
        project_root = Path(approval["project_root"]).resolve(strict=True)
        request_dir = Path(approval["request_dir"]).resolve(strict=True)
        request_path = (request_dir / f"{approval_id}.json").resolve()
        if not is_inside(request_path, request_dir) or request_path.parent != request_dir:
            raise ValueError("command request path is outside its approved request directory")
        raw = read_request_bytes(request_path)
        if request_digest(raw) != approval["request_sha256"]:
            raise ValueError("command request changed after review")
        request = parse_request(
            raw, project_root=project_root, request_dir=request_dir
        )
        if request["cwd"] != approval["cwd"]:
            raise ValueError("command request cwd target changed after review")
        request_path.unlink()
        return run_approved_command(
            request["command"],
            request["cwd"],
            request["timeout_seconds"],
        )
    except subprocess.TimeoutExpired:
        print("reviewed-exec: approved command timed out", file=sys.stderr)
        return 124
    except Exception as exc:
        print(f"reviewed-exec: denied ({type(exc).__name__})", file=sys.stderr)
        return 77


if __name__ == "__main__":
    raise SystemExit(main())
