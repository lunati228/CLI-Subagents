"""Shared workspace validation, env-path parsing, and private-dir ACL helpers."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

from broker_security import is_network_or_device_path
from review_gate import paths_overlap, runtime_protected_roots


FORBIDDEN_WORKSPACE_MARKERS = (
    "/.ssh",
    "/.aws",
    "/.azure",
    "/.gcloud",
    "/.gnupg",
    "/.kube",
    "/.password-store",
    "/.gemini",
    "/.codex",
    "/.claude",
    "/.opencode",
    "/appdata/roaming/microsoft/credentials",
    "/appdata/local/microsoft/credentials",
    "/google/chrome/user data",
    "/microsoft/edge/user data",
    "/mozilla/firefox/profiles",
    "/1password",
    "/bitwarden",
)


def _path_is_inside(path: Path, root: Path) -> bool:
    path = path.resolve()
    root = root.resolve()
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return path == root


def validate_project_root(path: Path, field_name: str) -> None:
    if is_network_or_device_path(str(path)):
        raise ValueError(f"{field_name} cannot be a network or device path")
    resolved = path.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"{field_name} must be an existing directory")
    if resolved == Path(resolved.anchor) or resolved == Path.home().resolve():
        raise ValueError(f"{field_name} cannot be a drive root or the user-profile root")
    if any(ord(char) < 32 for char in str(resolved)):
        raise ValueError(f"{field_name} contains control characters")
    windows_root = Path(os.environ.get("WINDIR", r"C:\Windows")).resolve()
    if _path_is_inside(resolved, windows_root):
        raise ValueError(f"{field_name} cannot be inside the Windows system directory")
    normalized = str(resolved).replace("\\", "/").lower()
    if any(marker in normalized for marker in FORBIDDEN_WORKSPACE_MARKERS):
        raise ValueError(f"{field_name} cannot be a credential or agent-state directory")
    if any(paths_overlap(resolved, root) for root in runtime_protected_roots()):
        raise ValueError(
            f"{field_name} cannot overlap the active Antigravity adapter or Python runtime"
        )


def parse_workspace_root_env(raw: str) -> Path | None:
    """Parse a single workspace root env var without splitting on os.pathsep (semicolons are valid on Windows)."""

    value = raw.strip()
    if not value:
        return None
    if is_network_or_device_path(value):
        raise ValueError("workspace root cannot be a network or device path")
    return Path(value).expanduser().resolve()


def parse_trusted_roots_env(raw: str) -> list[Path]:
    """Parse multi-root env var: JSON array, newline-separated list, single path (even with ';'), or os.pathsep."""

    text = raw.strip()
    if not text:
        return []
    items: list[str]
    if text.startswith("["):
        parsed = json.loads(text)
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise ValueError("trusted roots JSON must be a list of path strings")
        items = parsed
    elif "\n" in text:
        items = text.splitlines()
    else:
        single = Path(text).expanduser()
        if not is_network_or_device_path(text) and single.exists():
            items = [text]
        else:
            items = text.split(os.pathsep)
    roots: list[Path] = []
    for item in items:
        cleaned = item.strip()
        if not cleaned or is_network_or_device_path(cleaned):
            continue
        try:
            roots.append(Path(cleaned).expanduser().resolve())
        except OSError:
            continue
    return roots


def harden_private_dir(path: Path) -> None:
    """Apply user-private directory permissions (owner-only ACL on Windows, 0o700 on POSIX)."""

    target = path.resolve()
    if os.name != "nt":
        os.chmod(target, 0o700)
        return
    icacls = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
    username = os.environ.get("USERNAME", "").strip()
    domain = os.environ.get("USERDOMAIN", "").strip()
    principal = f"{domain}\\{username}" if domain and username else username
    if not principal:
        raise OSError("cannot determine current Windows user for private directory ACL")
    result = subprocess.run(
        [icacls, str(target), "/inheritance:r", "/grant:r", f"{principal}:(OI)(CI)F"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise OSError(f"failed to apply private Windows ACL to {target}: {detail}")
