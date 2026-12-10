"""One-use approvals for commands reviewed by the Antigravity hook."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time
from typing import Any, BinaryIO, Iterator

if os.name == "nt":
    import msvcrt
else:  # pragma: no cover - the supported installation target is Windows.
    import fcntl


MAX_REQUEST_BYTES = 64 * 1024
MAX_APPROVAL_BYTES = 64 * 1024
MAX_COMMAND_CHARS = 32_000
MAX_TIMEOUT_SECONDS = 1_800
APPROVAL_TTL_SECONDS = 60
APPROVAL_ID_RE = re.compile(r"^[0-9a-f]{32}$")
RUNTIME_SECRET_RE = re.compile(r"^[0-9a-f]{64}$")
TOKEN_POOL_SIZE_LIMIT = 32
_TOKEN_CONDITION = threading.Condition()
_AVAILABLE_TOKENS: list[str] | None = None


def _token_lock_path(token: str) -> Path:
    lock_dir = state_root() / "token-leases"
    lock_dir.mkdir(parents=True, exist_ok=True)
    return lock_dir / f"{validate_approval_id(token)}.lock"


def _try_lock_token(token: str) -> BinaryIO | None:
    """Acquire a non-blocking OS lock so separate MCP processes cannot collide."""

    try:
        handle = _token_lock_path(token).open("a+b")
    except OSError:
        return None
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:  # pragma: no cover - the supported installation target is Windows.
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


def _unlock_token(handle: BinaryIO) -> None:
    try:
        handle.seek(0)
        if os.name == "nt":
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:  # pragma: no cover - the supported installation target is Windows.
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def state_root() -> Path:
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return local / "Codex" / "antigravity-bridge"


def default_secret_path() -> Path:
    return Path(
        os.environ.get(
            "ANTIGRAVITY_BRIDGE_BROKER_SECRET",
            state_root() / "broker-secret.bin",
        )
    ).resolve()


def default_approval_dir() -> Path:
    return Path(
        os.environ.get(
            "ANTIGRAVITY_BRIDGE_APPROVALS_DIR",
            state_root() / "approvals",
        )
    ).resolve()


def default_tokens_path() -> Path:
    return Path(
        os.environ.get(
            "ANTIGRAVITY_BRIDGE_BROKER_TOKENS",
            state_root() / "broker-tokens.json",
        )
    ).resolve()


def load_broker_tokens(path: Path | None = None) -> list[str]:
    value = json.loads((path or default_tokens_path()).read_text(encoding="utf-8"))
    if not isinstance(value, list) or not 1 <= len(value) <= TOKEN_POOL_SIZE_LIMIT:
        raise ValueError("broker token pool must contain between 1 and 32 tokens")
    tokens = [validate_approval_id(item) for item in value]
    if len(tokens) != len(set(tokens)):
        raise ValueError("broker token pool contains duplicates")
    return tokens


class BrokerTokenLease:
    def __init__(self, timeout_seconds: float = 30.0):
        self.timeout_seconds = timeout_seconds
        self.token: str | None = None
        self._lock_handle: BinaryIO | None = None

    def __enter__(self) -> str:
        global _AVAILABLE_TOKENS
        deadline = time.monotonic() + self.timeout_seconds
        with _TOKEN_CONDITION:
            if _AVAILABLE_TOKENS is None:
                _AVAILABLE_TOKENS = load_broker_tokens()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("timed out waiting for a reviewed-command broker token")
                for _attempt in range(len(_AVAILABLE_TOKENS)):
                    token = _AVAILABLE_TOKENS.pop()
                    try:
                        lock_handle = _try_lock_token(token)
                    except Exception:
                        _AVAILABLE_TOKENS.insert(0, token)
                        raise
                    if lock_handle is not None:
                        self.token = token
                        self._lock_handle = lock_handle
                        return token
                    _AVAILABLE_TOKENS.insert(0, token)
                # A different bridge process may hold every token, so wake
                # periodically instead of relying only on this process's condition.
                _TOKEN_CONDITION.wait(min(remaining, 0.1))

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self.token is None:
            return
        with _TOKEN_CONDITION:
            assert _AVAILABLE_TOKENS is not None
            assert self._lock_handle is not None
            _unlock_token(self._lock_handle)
            self._lock_handle = None
            _AVAILABLE_TOKENS.append(self.token)
            self.token = None
            _TOKEN_CONDITION.notify()


def is_network_or_device_path(value: str) -> bool:
    """True for Windows UNC or NT/Win32 device paths (lexical check before resolve)."""

    if os.name != "nt":
        return False
    text = str(value).strip().strip("\"'").replace("/", "\\")
    return text.startswith(("\\\\", "\\??\\"))


def is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _stat_identity(value: Any) -> tuple[int, int]:
    return (value.st_dev, value.st_ino)


def lstat_identity(path: Path) -> tuple[int, int]:
    return _stat_identity(os.lstat(path))


def _identity_differs(left: Any, right: Any) -> bool:
    """True only when both stats carry a usable inode and they disagree.

    AGY-16 remnant, deliberately documented rather than "fixed": some
    filesystems (certain Windows/network filesystems) report ``st_ino == 0``
    for every file. Treating 0 as a real identity would either match every
    object (0 == 0) or reject every legitimate read/consume (nonzero vs 0),
    so a zero inode on either side is treated as "identity unknown" and the
    comparison is skipped. On NTFS here inodes are verified nonzero, so the
    check is active. The residual exposure on ino==0 filesystems is a swap
    during open/read/consume that identity cannot see; the link/reparse,
    size-cap, signature/HMAC, digest, expiry and slot-lock checks still apply.
    """

    return bool(
        left.st_ino and right.st_ino and _stat_identity(left) != _stat_identity(right)
    )


def _is_link_or_reparse(value: Any) -> bool:
    if stat.S_ISLNK(value.st_mode):
        return True
    # FILE_ATTRIBUTE_REPARSE_POINT: Windows symlinks/junctions can lstat as
    # directories, so check the reparse attribute when the platform sets it.
    return bool(getattr(value, "st_file_attributes", 0) & 0x400)


def _read_capped(handle: BinaryIO, limit: int = MAX_REQUEST_BYTES) -> bytes:
    data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("command request is oversized")
    return data


def read_request_bytes_and_identity(path: Path) -> tuple[bytes, tuple[int, int]]:
    """Read the original request entry without following a planted link (AGY-16).

    Uses O_NOFOLLOW where the platform offers it; elsewhere (Windows CPython
    has no O_NOFOLLOW) the lstat/fstat identity must match across open, so a
    link swapped in after the check opens a different object and is rejected.
    """

    path = Path(path)
    before = os.lstat(path)
    if _is_link_or_reparse(before) or not stat.S_ISREG(before.st_mode):
        raise ValueError("command request must be a regular non-symlink file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ValueError("command request cannot be opened without following links") from exc
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if _is_link_or_reparse(opened) or not stat.S_ISREG(opened.st_mode):
            raise ValueError("command request must be a regular non-symlink file")
        if _identity_differs(before, opened):
            raise ValueError("command request changed while opening")
        if opened.st_size <= 0 or opened.st_size > MAX_REQUEST_BYTES:
            raise ValueError("command request is empty or oversized")
        data = _read_capped(handle)
        after = os.lstat(path)
        if _is_link_or_reparse(after) or _identity_differs(opened, after):
            raise ValueError("command request changed while reading")
        identity = _stat_identity(opened)
    if not data:
        raise ValueError("command request is empty or oversized")
    return data, identity


def read_request_bytes(path: Path) -> bytes:
    return read_request_bytes_and_identity(path)[0]


def parse_request(
    raw: bytes, *, project_root: Path, request_dir: Path
) -> dict[str, Any]:
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict) or set(value) != {
        "cwd",
        "command",
        "timeout_seconds",
    }:
        raise ValueError("command request has the wrong fields")
    cwd_value = value["cwd"]
    command = value["command"]
    timeout = value["timeout_seconds"]
    if not isinstance(cwd_value, str) or not cwd_value:
        raise ValueError("command request cwd is invalid")
    if is_network_or_device_path(cwd_value):
        raise ValueError("command request cwd cannot be a network or device path")
    cwd_path = Path(cwd_value)
    if not cwd_path.is_absolute():
        raise ValueError("command request cwd must be an absolute path")
    cwd = cwd_path.resolve(strict=True)
    if not cwd.is_dir() or not is_inside(cwd, project_root):
        raise ValueError("command request cwd is outside the active project")
    if not isinstance(command, str) or not command.strip():
        raise ValueError("command request command is invalid")
    if len(command) > MAX_COMMAND_CHARS or "\x00" in command:
        raise ValueError("command request command is oversized or contains NUL")
    if not isinstance(timeout, int) or isinstance(timeout, bool):
        raise ValueError("command request timeout is invalid")
    if timeout < 1 or timeout > MAX_TIMEOUT_SECONDS:
        raise ValueError("command request timeout is outside the allowed range")
    return {
        "cwd": str(cwd),
        "command": command,
        "timeout_seconds": timeout,
        "project_root": str(project_root.resolve(strict=True)),
        "request_dir": str(request_dir.resolve(strict=True)),
    }


def request_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_secret(path: Path) -> bytes:
    secret = path.read_bytes()
    if len(secret) < 32:
        raise ValueError("broker secret is missing or too short")
    return secret


def runtime_secret_hash() -> str:
    secret = os.environ.get("ANTIGRAVITY_BRIDGE_RUNTIME_SECRET", "")
    if not RUNTIME_SECRET_RE.fullmatch(secret):
        raise ValueError("bridge runtime secret is missing or invalid")
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def new_runtime_secret() -> str:
    """Fresh per-launch runtime identity (AGY-14).

    Distinct from the persistent installation signing key (broker-secret.bin,
    loaded via load_secret) and from every other launch: launch_mcp generates
    one per server start and exports it in the environment, which the server
    passes to AGY and AGY passes to the hook and broker children.
    """

    return secrets.token_hex(32)


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def validate_approval_id(value: str) -> str:
    if not isinstance(value, str) or not APPROVAL_ID_RE.fullmatch(value):
        raise ValueError("approval id must be exactly 32 lowercase hexadecimal characters")
    return value


def _approval_path(approval_dir: Path, approval_id: str) -> Path:
    return approval_dir / f"{validate_approval_id(approval_id)}.json"


def _lock_blocking(handle: BinaryIO) -> None:
    deadline = time.monotonic() + 30.0
    while True:
        try:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover - the supported installation target is Windows.
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise TimeoutError("timed out waiting for the approval slot lock")
            time.sleep(0.01)


def _unlock_blocking(handle: BinaryIO) -> None:
    try:
        handle.seek(0)
        if os.name == "nt":
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:  # pragma: no cover - the supported installation target is Windows.
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def _approval_slot_lock(approval_dir: Path, approval_id: str) -> Iterator[None]:
    """Serialize issue/consume per approval slot across processes (AGY-15)."""

    approval_dir.mkdir(parents=True, exist_ok=True)
    lock_path = approval_dir / f".{validate_approval_id(approval_id)}.lock"
    handle = lock_path.open("a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        _lock_blocking(handle)
        try:
            yield
        finally:
            _unlock_blocking(handle)
    finally:
        handle.close()


def issue_approval(
    *,
    approval_id: str,
    raw_request: bytes,
    parsed_request: dict[str, Any],
    secret_path: Path,
    approval_dir: Path,
) -> Path:
    secret = load_secret(secret_path)
    digest = request_digest(raw_request)
    payload: dict[str, Any] = {
        "version": 1,
        "approval_id": validate_approval_id(approval_id),
        "request_sha256": digest,
        "cwd": parsed_request["cwd"],
        "project_root": parsed_request["project_root"],
        "request_dir": parsed_request["request_dir"],
        "runtime_sha256": runtime_secret_hash(),
        "expires_at_ns": time.time_ns() + APPROVAL_TTL_SECONDS * 1_000_000_000,
        "nonce": secrets.token_hex(16),
    }
    payload["hmac_sha256"] = hmac.new(
        secret, _canonical(payload), hashlib.sha256
    ).hexdigest()
    approval_dir.mkdir(parents=True, exist_ok=True)
    final = _approval_path(approval_dir, approval_id)
    temporary = approval_dir / f".{approval_id}.{secrets.token_hex(8)}.tmp"
    # AGY-15: never republish a slot while a consumer is mid-check.
    with _approval_slot_lock(approval_dir, approval_id):
        temporary.write_text(_canonical(payload).decode("utf-8"), encoding="utf-8")
        os.replace(temporary, final)
    return final


def consume_approval(
    *, approval_id: str, secret_path: Path, approval_dir: Path
) -> dict[str, Any]:
    approval_id = validate_approval_id(approval_id)
    path = _approval_path(approval_dir, approval_id)
    # AGY-15: hold the slot lock across read/validate/unlink so a consumer can
    # never delete a newer approval published after it read the old one.
    with _approval_slot_lock(approval_dir, approval_id):
        return _consume_approval_locked(approval_id, secret_path, path)


def _consume_approval_locked(
    approval_id: str, secret_path: Path, path: Path
) -> dict[str, Any]:
    with path.open("rb") as handle:
        try:
            raw_record = _read_capped(handle, MAX_APPROVAL_BYTES)
        except ValueError as exc:
            raise ValueError("approval record is oversized") from exc
        opened = os.fstat(handle.fileno())
    record = json.loads(raw_record.decode("utf-8"))
    expected = {
        "version",
        "approval_id",
        "request_sha256",
        "cwd",
        "project_root",
        "request_dir",
        "runtime_sha256",
        "expires_at_ns",
        "nonce",
        "hmac_sha256",
    }
    if not isinstance(record, dict) or set(record) != expected:
        raise ValueError("approval record has the wrong fields")
    supplied_mac = record.pop("hmac_sha256")
    if not isinstance(supplied_mac, str):
        raise ValueError("approval signature is invalid")
    expected_mac = hmac.new(
        load_secret(secret_path), _canonical(record), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(supplied_mac, expected_mac):
        raise ValueError("approval signature mismatch")
    if not hmac.compare_digest(
        str(record.get("runtime_sha256", "")), runtime_secret_hash()
    ):
        raise ValueError("approval belongs to a different bridge runtime")
    if record.get("version") != 1 or record.get("approval_id") != approval_id:
        raise ValueError("approval id mismatch")
    digest = record.get("request_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("approval request digest is invalid")
    expires = record.get("expires_at_ns")
    if not isinstance(expires, int) or time.time_ns() > expires:
        raise ValueError("approval has expired")
    # Consume only after signature/runtime validation. A process outside the
    # Codex MCP runtime cannot steal an approval merely by guessing its token.
    # Belt-and-braces behind the slot lock: refuse to unlink a different file
    # object than the one that was validated (non-cooperating replacement).
    current = os.lstat(path)
    if _identity_differs(opened, current):
        raise ValueError("approval changed during consumption")
    path.unlink()
    return record
