"""Shared PowerShell command encoding for host integrations; input is data."""

from __future__ import annotations

import base64
import os
from pathlib import Path
import secrets
import subprocess
from typing import Any

from cli_subagents.fsutil import python_executable, write_json
from cli_subagents.sandbox.model import Command, Network, Policy, PolicyError

# Keep toolchain/build settings, not the agent's login or provider credentials.
ENV_NAMES = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "PROGRAMFILES", "PROGRAMFILES(X86)",
             "PROGRAMDATA", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "LANG", "LC_ALL", "CI",
             "PYTHONPATH", "PYTHONHOME", "PYTHONIOENCODING", "PYTHONUTF8", "VIRTUAL_ENV", "NODE_OPTIONS",
             "DOTNET_ROOT", "JAVA_HOME", "GOPATH", "GOROOT", "RUSTUP_HOME", "CARGO_HOME", "NUGET_PACKAGES",
             "VCINSTALLDIR", "VSINSTALLDIR", "PSMODULEPATH", "VCPKG_ROOT", "CONDA_PREFIX", "PYENV_ROOT"}


def powershell() -> str:
    # Pick the installed OS executable by absolute path, never a planted PATH tool.
    root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
    return str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


# PowerShell's tokenizer treats all five single-quote characters as delimiters.
_PS_SINGLE_QUOTES = ("'", "\u2018", "\u2019", "\u201a", "\u201b")


def literal(value: str) -> str:
    if "\0" in value:
        raise PolicyError("PowerShell literal cannot contain NUL")
    escaped = value
    for quote in _PS_SINGLE_QUOTES:
        escaped = escaped.replace(quote, quote + quote)
    return "'" + escaped + "'"


def host_discovery_env(env: dict[str, str]) -> dict[str, str]:
    """Env for discovering read grants, before filtering drops the host dirs.

    APPDATA/LOCALAPPDATA (Programs tool dirs, the Python folder) and
    NUGET_PACKAGES are not passed into the sandbox, but a worker's commands
    still need to read the tool folders they name on the host.
    """

    merged = dict(env)
    present = {key.upper() for key in merged}
    for name in ("APPDATA", "LOCALAPPDATA", "NUGET_PACKAGES"):
        if name not in present:
            value = next((item for key, item in os.environ.items() if key.upper() == name and item), None)
            if value:
                merged[name] = value
    return merged


def write_request(folder: Path, policy: Policy, command: Command, backend: dict[str, Any]) -> Path:
    request = folder / ("command-" + secrets.token_hex(16) + ".json")
    write_json(request, {"version": 1, "policy": policy.to_dict(), "command": command.to_dict(), "backend": backend})
    return request


def powershell_wrapper(launcher: Path, request: Path) -> str:
    return (f"& {literal(python_executable())} '-I' {literal(str(launcher))} '--request' {literal(str(request))} "
            "'--parent-pid' $PID; exit $LASTEXITCODE")


def powershell_command(line: str, cwd: str, env: dict[str, str], network: Network, timeout: float) -> Command:
    preamble = (
        "$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';"
        "$csaToolHome=Join-Path $env:TEMP 'csa-tools';"
        "[IO.Directory]::CreateDirectory($csaToolHome)|Out-Null;"
        "$env:HOME=$csaToolHome;$env:USERPROFILE=$csaToolHome;$env:DOTNET_CLI_HOME=$csaToolHome;"
        "$env:APPDATA=Join-Path $csaToolHome 'appdata';"
        "$env:NUGET_USER_SETTINGS_DIRECTORY=Join-Path $csaToolHome 'nuget';"
        "$env:npm_config_cache=Join-Path $csaToolHome 'npm';"
        "$env:PIP_CACHE_DIR=Join-Path $csaToolHome 'pip';"
        "$ErrorActionPreference='Continue';$global:LASTEXITCODE=0;$csaErr0=$global:Error.Count;"
        # Preset success defaults: a scriptblock-level `return` skips the capture
        # at the block's end, and must read as a successful final statement, not
        # as the fail-closed $null below (SBX-16).
        "$global:csaInnerOk=$true;$global:csaInnerCode=0;$global:csaInnerCaptured=$false;\ntry { & {\n"
    )
    # SBX-16: capture the final statement's own status inside the block (the
    # scriptblock invocation's $? is always success, and $LASTEXITCODE keeps
    # an earlier handled native failure). A native code counts only when the
    # final operation failed without writing a PowerShell error. The
    # try/finally captures again when `return` skipped the in-block capture
    # (finally runs on the way out; a terminating error then still propagates
    # and exits nonzero). Genuine failures keep failing closed below.
    script = (preamble + line +
              "\n$global:csaInnerOk=$?;$global:csaInnerCode=$LASTEXITCODE;$global:csaInnerCaptured=$true\n"
              "} } finally {if(-not $global:csaInnerCaptured){$global:csaInnerOk=$?;$global:csaInnerCode=$LASTEXITCODE}};"
              "if($null -eq $global:csaInnerOk){exit 1};if($global:csaInnerOk){exit 0};"
              "if(($global:Error.Count-$csaErr0) -gt 0){exit 1};"
              "if($global:csaInnerCode){exit $global:csaInnerCode};exit 1\n")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    command = Command([powershell(), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                      cwd, env, network, timeout)
    if os.name == "nt" and len(subprocess.list2cmdline(command.argv).encode("utf-16-le")) // 2 >= 32767:
        raise PolicyError("shell command exceeds the Windows command-line limit after PowerShell encoding; "
                          "split it into shorter commands or run a workspace script")
    return command
