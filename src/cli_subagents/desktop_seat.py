"""A short-lived routing hint from the Claude Desktop status band."""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import time

from .config import RuntimeConfig, account_kind, state_dir
from .fsutil import is_link, read_json, same_path, write_json
from .plans import claude_account_id, claude_caller_id

# The band polls once a minute while idle. Don't reserve a CLI login indefinitely.
MAX_AGE = 180


def _fingerprint(identity: str | None) -> str | None:
    if not identity or not all(identity.partition("|")[::2]):
        return None
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _worker() -> bool:
    return bool(os.getenv("CLI_SUBAGENTS_JOB_ID")) or os.getenv("CLI_SUBAGENTS_DEPTH") not in (None, "", "0")


def _path() -> Path:
    return state_dir() / "claude-desktop.json"


def observe() -> None:
    """Only the Desktop session poll supplies the marker. Never persist raw identifiers."""
    if os.getenv("CLI_SUBAGENTS_DESKTOP_POLL") != "1" or _worker():
        return
    try:
        path = _path()
        if is_link(path.parent) or is_link(path):
            return
        write_json(path, {"at": time.time(), "seat": _fingerprint(claude_caller_id())})
    except OSError:
        return  # A read-only profile still gets its job feed.


def _current() -> str | None:
    if not _worker() and os.getenv("CLAUDE_CODE_HOST_SESSION_ID"):
        direct = _fingerprint(claude_caller_id())
        if direct:
            return direct
    path = _path()
    if is_link(path.parent) or is_link(path) or not path.is_file() or path.stat().st_size > 512:
        return None
    record = read_json(path)
    if not isinstance(record, dict):
        return None
    stamp = record.get("at")
    if stamp is None or type(stamp) not in (int, float) or not math.isfinite(stamp) or not 0 <= time.time() - stamp <= MAX_AGE:
        return None
    seat = record.get("seat")
    return seat if isinstance(seat, str) and len(seat) == 64 else None


def active_account(runtime: RuntimeConfig) -> str | None:
    """Match both account and organization. A stale or ambiguous hint cannot pick a seat."""
    if runtime.runtime != "claude":
        return None
    try:
        current = _current()
        if not current:
            return None
        matches = []
        # A named pool can include a primary excluded from automatic dispatch.
        for account in [runtime.primary_account(), *runtime.accounts]:
            if not account.enabled or account_kind(account) != "subscription":
                continue
            home = account.home.expanduser()
            default = account.is_primary and same_path(home, Path.home() / ".claude")
            if _fingerprint(claude_account_id(home, default_location=default)) == current:
                matches.append(account.name)
        return matches[0] if len(matches) == 1 else None
    except (OSError, ValueError, RecursionError, OverflowError):
        return None
