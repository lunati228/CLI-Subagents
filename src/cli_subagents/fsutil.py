"""Small filesystem and process helpers shared by every module."""

from __future__ import annotations

import calendar
import contextlib
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time
from typing import Any, BinaryIO, Iterator

if os.name == "nt":
    import msvcrt
else:  # pragma: no cover - exercised on POSIX only
    import fcntl


def read_json(path: Path, default: Any = None) -> Any:
    try:
        # Editors and PowerShell 5.1 can save user files such as settings.json with a byte order mark.
        return json.loads(read_text(path).removeprefix("\ufeff"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return default


def read_text(path: Path) -> str:
    """Read a UTF-8 file that another process may be replacing with write_private."""

    attempt = 0
    while True:
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            # Windows refuses to open a file for a moment while os.replace swaps it.
            attempt += 1
            if os.name != "nt" or attempt == 20:
                raise
            time.sleep(0.05)


def make_private_dir(path: Path) -> None:
    """Create `path` and its missing parents with owner-only permissions (0o700).

    `Path.mkdir(parents=True)` ignores the mode for parents, so each missing
    level is created on its own. Existing folders are left as they are.
    """

    missing: list[Path] = []
    current = Path(path)
    while not os.path.lexists(current) and current.parent != current:
        missing.append(current)
        current = current.parent
    for folder in reversed(missing):
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            pass


def open_private(path: Path, append: bool = True) -> BinaryIO:
    """Open a log file for binary writing; a new file gets owner-only permissions (0o600)."""

    make_private_dir(path.parent)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    return os.fdopen(os.open(path, flags, 0o600), "ab" if append else "wb")


def temp_sibling(path: Path) -> Path:
    """A random, unused-looking name next to `path` for write-then-rename."""

    return path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")


def copy_exclusive(source: Path, destination: Path, *, private: bool = False) -> None:
    """Copy a file to a path that must not exist yet (O_EXCL: never follows a link)."""

    if private:
        mode = 0o600
    else:
        try:
            mode = stat.S_IMODE(source.stat().st_mode) & 0o666
        except OSError:
            mode = 0o600
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(destination, flags, mode)
    try:
        if os.name != "nt":
            with contextlib.suppress(OSError):
                os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as target, source.open("rb") as origin:
            shutil.copyfileobj(origin, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(destination)
        raise


def replace_with_copy(source: Path, destination: Path, *, private: bool = False) -> None:
    """Put a copy of `source` at `destination` via a fresh temporary file and a rename.

    A link already at `destination` is replaced, never written through.
    """

    temporary = temp_sibling(destination)
    copy_exclusive(source, temporary, private=private)
    try:
        os.replace(temporary, destination)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


def write_private(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    """Write a file atomically with owner-only permissions where the OS supports it.

    The data reaches the disk before the rename: without the fsync, a hard restart
    can keep the rename but not the data (a job's status.json was left as 1,311
    bytes of padding on 2026-12-01). It costs about 0.6 ms per write.

    `mode` is the permission bits for a new file; the default stays owner-only.
    Callers that replace an existing file can pass its previous mode so a
    rename does not silently drop group or other read access.
    """

    make_private_dir(path.parent)
    temporary = temp_sibling(path)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        if os.name != "nt":
            with contextlib.suppress(OSError):
                os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(20):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                # Windows refuses to replace a file another process has open.
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_json(path: Path, value: Any, *, errors: str = "strict") -> None:
    write_text(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n", errors=errors)


def write_text(path: Path, text: str, *, errors: str = "strict") -> None:
    """Worker output can hold half an emoji (a lone surrogate from a cut JSON string), which UTF-8 can't
    store. `errors="replace"` puts "?" there, for job records, where a failed write would end the job.
    Config, policies and manifests stay strict: a path changed without notice is worse than an error."""

    write_private(path, text.encode("utf-8", errors))


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def same_path(left: Path | str, right: Path | str) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 10.0) -> Iterator[None]:
    """Hold an exclusive OS lock on `path` for the duration of the block."""

    handle = try_lock(path, timeout=timeout)
    if handle is None:
        raise TimeoutError(f"timed out waiting for lock {path.name}")
    try:
        yield
    finally:
        unlock(handle)


def try_lock(path: Path, timeout: float = 0.0) -> BinaryIO | None:
    """Return an open, locked handle, or None if the lock is held elsewhere."""

    make_private_dir(path.parent)
    deadline = time.monotonic() + timeout
    while True:
        handle = path.open("a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            handle.close()
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.05)


def unlock(handle: BinaryIO) -> None:
    try:
        handle.seek(0)
        if os.name == "nt":
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:  # pragma: no cover
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        handle.close()


# How long one holder may sit on a progress lock (the admission lock) before
# a waiter gives up. The clock resets whenever the holder changes, so a queue
# of short holders never trips it however long the queue is.
ADMISSION_STALL_TIMEOUT_S = 30.0

# Width of the holder-token field written at offset 1 (byte 0 stays the lock
# byte). Fixed width, space padded: a waiter reading any point of a rewrite
# sees either the old token, the new one, or a mix of both - never a token
# that grows or shrinks the file.
_LOCK_TOKEN_FIELD = 64


def _read_lock_token(handle: BinaryIO) -> str:
    """The holder token at offset >= 1, best effort ('' when unreadable)."""

    try:
        handle.seek(1)
        raw = handle.read(_LOCK_TOKEN_FIELD)
    except (OSError, ValueError):
        return ""
    return raw.decode("ascii", errors="ignore").strip()


def _write_lock_token(handle: BinaryIO) -> None:
    token = f"{os.getpid()}:{secrets.token_hex(8)}".encode("ascii")
    handle.seek(1)
    handle.truncate(1)  # append handles write at EOF; cut the old token first
    handle.write(token.ljust(_LOCK_TOKEN_FIELD, b" "))
    handle.flush()


def _lock_holder_pid(token: str) -> str:
    head = token.split(":", 1)[0].strip()
    return head if head.isdigit() else "unknown"


@contextlib.contextmanager
def progress_file_lock(path: Path, stall_timeout: float = ADMISSION_STALL_TIMEOUT_S) -> Iterator[None]:
    """Hold an exclusive OS lock, queueing behind changing holders.

    Like file_lock, but the timeout counts only one holder sitting still:
    the holder writes a ``pid:token`` marker at offset >= 1 (byte 0 remains
    the lock byte, readable/writable by others while locked), and each poll
    that sees a different marker starts a fresh stall_timeout deadline. A
    queue of normal holders therefore waits however long it takes, while a
    single stuck holder still raises TimeoutError naming its pid. Empty or
    partial reads neither reset the deadline nor fail. A crashed holder's
    OS lock releases itself, so the next poll simply acquires.
    """

    make_private_dir(path.parent)
    deadline = time.monotonic() + stall_timeout
    seen_token = ""
    while True:
        handle = path.open("a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            token = _read_lock_token(handle)
            handle.close()
            if token and token != seen_token:
                seen_token = token
                deadline = time.monotonic() + stall_timeout
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"timed out waiting for lock {path.name}: held by pid "
                    f"{_lock_holder_pid(seen_token)} for over {stall_timeout:g}s without progress"
                )
            time.sleep(0.05)
            continue
        try:
            _write_lock_token(handle)
        except BaseException:
            unlock(handle)
            raise
        break
    try:
        yield
    finally:
        unlock(handle)

# Links -----------------------------------------------------------------------


def is_link(path: Path) -> bool:
    """True for symlinks and Windows directory junctions."""

    if path.is_symlink():
        return True
    if os.name == "nt":
        try:
            return bool(os.lstat(path).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT)
        except (OSError, AttributeError):
            return False
    return False


def link_target(path: Path) -> str | None:
    try:
        target = os.readlink(path)
    except OSError:
        return None
    if target.startswith("\\\\?\\"):
        target = target[4:]
    return target


def make_dir_link(source: Path, link: Path, *, allow_copy: bool = True) -> str:
    """Link a directory without admin rights. Returns 'junction', 'symlink' or 'copy'."""

    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(source), str(link))
            return "junction"
        except (ImportError, OSError):
            pass
    try:
        os.symlink(source, link, target_is_directory=True)
        return "symlink"
    except OSError:
        if not allow_copy:
            raise
        shutil.copytree(source, link)
        return "copy"


def remove_link(path: Path) -> None:
    """Remove a symlink or junction without touching what it points to."""

    if not is_link(path):
        raise ValueError(f"refusing to remove non-link {path}")
    if os.name == "nt" and path.is_dir():
        os.rmdir(path)
    else:
        os.unlink(path)


def tree_signature(path: Path, follow_links: bool = False) -> str:
    """Content-verified directory digest covering directory entries, links and file contents.

    With follow_links, links are dereferenced as a plain copy would be: a link
    to a file hashes as that file, a link to a directory as a directory with
    its contents, so the result is directly comparable to the normal signature
    of a dereferenced copy (see sync._matching_signatures). Plain trees hash
    identically either way.
    """

    digest = hashlib.sha256()
    root = Path(path)
    if follow_links:
        return _deref_tree_digest(root, digest)
    for folder, dirs, files in os.walk(root, followlinks=False):
        folder_path = Path(folder)
        dirs.sort()
        files.sort()
        for name in list(dirs):
            entry = folder_path / name
            rel = entry.relative_to(root).as_posix()
            if is_link(entry):
                dirs.remove(name)
                digest.update(b"L\0" + rel.encode("utf-8") + b"\0" + (link_target(entry) or "").encode("utf-8") + b"\0")
            else:
                digest.update(b"D\0" + rel.encode("utf-8") + b"\0")
        for name in files:
            entry = folder_path / name
            rel = entry.relative_to(root).as_posix()
            if is_link(entry):
                digest.update(b"L\0" + rel.encode("utf-8") + b"\0" + (link_target(entry) or "").encode("utf-8") + b"\0")
                continue
            file_hash = hashlib.sha256()
            size = 0
            with entry.open("rb") as handle:
                while chunk := handle.read(65536):
                    size += len(chunk)
                    file_hash.update(chunk)
            digest.update(b"F\0" + rel.encode("utf-8") + b"\0" + str(size).encode("ascii") + b"\0" + file_hash.digest())
    return "v2:" + digest.hexdigest()


# Processes -------------------------------------------------------------------


def _deref_tree_digest(root: Path, digest: Any) -> str:
    """tree_signature with links followed; entry order mirrors the os.walk above."""

    def dir_identity(path: Path) -> tuple[int, int] | None:
        try:
            st = os.stat(path)  # follows links: a linked dir is its target dir
        except OSError:
            return None
        return (int(st.st_dev), int(st.st_ino))

    def visit(folder: Path, prefix: str, ancestors: frozenset) -> None:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        dirs = sorted((e for e in entries if e.is_dir(follow_symlinks=True)), key=lambda e: e.name)
        files = sorted((e for e in entries if not e.is_dir(follow_symlinks=True)), key=lambda e: e.name)
        subdirs: list[tuple[Path, str, tuple[int, int] | None]] = []
        for entry in dirs:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            identity = dir_identity(Path(entry.path))
            if identity is not None and identity in ancestors:
                # A loop back to an ancestor has no finite dereferenced copy;
                # hash the link form so it can never match one.
                digest.update(b"L\0" + rel.encode("utf-8") + b"\0" + (link_target(Path(entry.path)) or "").encode("utf-8") + b"\0")
                continue
            digest.update(b"D\0" + rel.encode("utf-8") + b"\0")
            subdirs.append((Path(entry.path), rel, identity))
        for entry in files:
            entry_path = Path(entry.path)
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            if is_link(entry_path) and not entry_path.is_file():
                # Broken (or non-file) link: no content to dereference to.
                digest.update(b"L\0" + rel.encode("utf-8") + b"\0" + (link_target(entry_path) or "").encode("utf-8") + b"\0")
                continue
            file_hash = hashlib.sha256()
            size = 0
            with entry_path.open("rb") as handle:
                while chunk := handle.read(65536):
                    size += len(chunk)
                    file_hash.update(chunk)
            digest.update(b"F\0" + rel.encode("utf-8") + b"\0" + str(size).encode("ascii") + b"\0" + file_hash.digest())
        for subdir, rel, identity in subdirs:
            visit(subdir, rel, ancestors | {identity} if identity is not None else ancestors)

    root_identity = dir_identity(root)
    visit(root, "", frozenset({root_identity}) if root_identity is not None else frozenset())
    return "v2:" + digest.hexdigest()


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        import ctypes

        process = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not process:
            return False
        try:
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(process, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(process)
    return _posix_alive(int(pid))


def _posix_alive(pid: int) -> bool:
    """pid_alive() for POSIX, where an unreaped zombie still answers kill(pid, 0)."""

    for process in _SPAWNED:  # pragma: no cover - POSIX zombie reaping
        if process.pid == pid and process.poll() is not None:
            return False
    try:  # pragma: no cover
        finished, _status = os.waitpid(pid, os.WNOHANG)
        if finished == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        return False
    try:  # pragma: no cover
        os.kill(pid, 0)
    except OSError:
        return False
    # A process killed while its parent hasn't reaped it stays a zombie: kill()
    # still succeeds, but it runs no code, so a launcher can't check itself any more.
    return process_state(pid) not in ("Z", "X")


# macOS has no /proc, so the state comes from ps. The sandbox launcher asks every
# 50 ms whether its parent still runs, so keep a moment's answer per PID instead
# of starting a process 20 times a second.
_PS_STATE_TTL = 1.0
_PS_STATES: dict[int, tuple[float, str | None]] = {}


def process_state(pid: int | None) -> str | None:
    """The single-letter state of a POSIX process ('R', 'S', 'Z', ...), or None when unreadable.

    Linux reads field 3 of /proc/<pid>/stat; macOS and other Unixes ask
    `ps -o stat=`. A zombie ('Z') has exited and only waits to be reaped.
    """

    if not pid:
        return None
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        raw = ""
    if raw:
        # Field 2 (the command name) may contain spaces or ')': split after the last ')'.
        fields = raw[raw.rindex(")") + 2:].split()
        return fields[0] if fields else None
    if os.name == "nt":
        return None
    cached = _PS_STATES.get(int(pid))
    if cached is not None and time.monotonic() - cached[0] < _PS_STATE_TTL:
        return cached[1]
    try:  # macOS and other Unixes without /proc
        done = subprocess.run(["ps", "-o", "stat=", "-p", str(int(pid))],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    state = done.stdout.strip()
    state = state[:1].upper() if done.returncode == 0 and state else None
    if len(_PS_STATES) > 128:
        _PS_STATES.clear()
    _PS_STATES[int(pid)] = (time.monotonic(), state)
    return state


def process_start_time(pid: int | None) -> int | None:
    """An opaque start-time stamp for a running process, to tell it from a later one with the same PID.

    Windows: creation time from GetProcessTimes (100 ns units). Linux: field 22
    of /proc/<pid>/stat (clock ticks since boot). Elsewhere, or when it can't be
    read: None.
    """

    if not pid:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = wintypes.HANDLE
        process = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not process:
            return None
        try:
            # An exited process stays readable while anyone holds a handle to it; it isn't running.
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(process, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
                return None
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            ok = kernel32.GetProcessTimes(
                process, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
            )
            if not ok:
                return None
            return (created.dwHighDateTime << 32) | created.dwLowDateTime
        finally:
            kernel32.CloseHandle(process)
    try:  # pragma: no cover - Linux only
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="ascii", errors="replace")
        # The command name (field 2) may contain spaces or ')', so split after the last ')'.
        fields = raw[raw.rindex(")") + 2 :].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        pass
    try:  # macOS and other Unixes without /proc
        env = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}
        done = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(int(pid))],
            capture_output=True, text=True, timeout=10, env=env,
        )
        text = " ".join(done.stdout.strip().split())
        if done.returncode == 0 and text:
            return int(calendar.timegm(time.strptime(text, "%a %b %d %H:%M:%S %Y")))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def process_started_at(pid: int | None) -> float | None:
    """When a running process started, in seconds since the epoch, or None when unknown."""

    stamp = process_start_time(pid)
    if stamp is None:
        return None
    if os.name == "nt":
        return stamp / 10_000_000 - 11_644_473_600  # FILETIME: 100 ns units since 1601
    if Path(f"/proc/{int(pid)}/stat").exists():  # pragma: no cover - Linux only
        try:
            boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text(encoding="ascii").splitlines()
                        if line.startswith("btime "))
            return boot + stamp / os.sysconf("SC_CLK_TCK")
        except (OSError, ValueError, StopIteration):
            return None
    return float(stamp)  # pragma: no cover - `ps -o lstart` is already epoch seconds


def same_process(pid: int | None, started: int | None, *, require_match: bool = False) -> bool:
    """True if `pid` is alive and is the process whose start stamp was recorded.

    When `require_match` is False (liveness checks), an unknown stamp still counts
    as a match. When `require_match` is True (destructive cleanup), both stamps must
    be known and equal.
    """

    if not pid or not pid_alive(int(pid)):
        return False
    if started is None:
        return not require_match
    current = process_start_time(int(pid))
    if current is None:
        return not require_match
    return current == int(started)


def recorded_process_alive(pid: Any, started: Any) -> bool:
    """same_process() for a PID and start stamp read from a record; malformed values count as gone."""

    try:
        return same_process(int(pid), int(started) if started is not None else None) if pid else False
    except (TypeError, ValueError, OverflowError):
        return False


def find_program(name: str, path: str | None = None, cwd: str | Path | None = None) -> str | None:
    """shutil.which() without the current folder or relative PATH entries.

    On Windows shutil.which() searches the current folder first, even with an
    explicit `path`, unless NoDefaultCurrentDirectoryInExePath is set. csa's
    own processes often run in a project a sandboxed command can write, so a
    planted claude.cmd or opencode.cmd there would run on the host. A name with
    a folder part is checked as given; with `cwd`, a relative folder part is
    resolved against that folder instead of this process's (SBX-28).
    """

    if os.path.dirname(name):
        if cwd and not os.path.isabs(name):
            base = os.path.join(cwd, name)
            if os.name == "nt":
                extensions = [ext for ext in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if ext]
                has_extension = os.path.splitext(name)[1].lower() in {ext.lower() for ext in extensions}
                candidates = ([base] if has_extension else []) + [base + ext for ext in extensions]
            else:
                candidates = [base]
            for full in candidates:
                if os.path.isfile(full) and os.access(full, os.X_OK):
                    return full
            return None
        return shutil.which(name)
    if os.name == "nt":
        extensions = [ext for ext in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if ext]
        has_extension = os.path.splitext(name)[1].lower() in {ext.lower() for ext in extensions}
        candidates = ([name] if has_extension else []) + [name + ext for ext in extensions]
    else:
        candidates = [name]
    for entry in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        folder = entry.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue
        for candidate in candidates:
            full = os.path.join(folder, candidate)
            if os.path.isfile(full) and os.access(full, os.X_OK):
                return full
    return None


def locate_program(candidate: str | None) -> str | None:
    """Absolute path of a configured program, or None when it isn't found.

    A bare name is looked up on PATH only, never in the current folder (a
    workspace a sandboxed command can write). A name with a folder part is
    checked as given. The answer is always absolute, so callers never run a
    program relative to their own folder.
    """

    if not candidate:
        return None
    found = find_program(candidate)
    if found:
        return os.path.abspath(found)
    if os.path.dirname(candidate):
        path = os.path.abspath(candidate)
        if os.path.isfile(path):
            return path
    return None


def system_tool(name: str) -> str:
    """A Windows system program by absolute path (never one found in the current folder)."""

    root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows"
    return str(Path(root) / "System32" / name)


def _descendant_pids(pid: int, proc: str = "/proc") -> list[int]:
    """Every descendant of `pid` still discoverable through its parent chain, breadth-first.

    Walks /proc/<pid>/stat (pid, ppid) where /proc exists (Linux). Returns []
    when it does not (macOS), so callers fall back to signalling the root's
    process group only. A descendant whose ancestors all exited before this
    runs -- a double-forked daemon reparented to init -- has no chain left to
    walk and cannot be found this way.
    """

    try:
        entries = list(Path(proc).iterdir())
    except OSError:
        return []
    children: dict[int, list[int]] = {}
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            rest = text[text.rfind(")") + 2:]
            ppid = int(rest.split()[1])
            child = int(entry.name)
        except (OSError, IndexError, ValueError):
            continue
        if child > 1:
            children.setdefault(ppid, []).append(child)
    descendants: list[int] = []
    seen = {pid}
    frontier = [pid]
    while frontier:
        nxt: list[int] = []
        for parent in frontier:
            for child in sorted(children.get(parent, [])):
                if child not in seen:
                    seen.add(child)
                    descendants.append(child)
                    nxt.append(child)
        frontier = nxt
    return descendants


def _kill_tree_posix(pid: int) -> None:
    """Terminate a POSIX process tree: SIGTERM, 2s grace, then SIGKILL.

    Descendants are snapshotted BEFORE the root is signalled, because a
    descendant that called setsid sits in a new process group (a killpg on the
    root misses it) and one whose parent dies in the first wave is reparented
    (a later tree walk would miss it). Each snapshotted descendant then gets
    the signal both by pid and by its own group, which catches a setsid
    leader's group. The root itself gets both forms too, so a root that is
    not its group's leader (killpg alone would miss it) still dies. Where
    /proc is absent the snapshot is empty and this degrades to signalling
    the root by pid and by group only.

    Snapshotted pids are re-signalled after the grace period without being
    revalidated, so a pid recycled in that window could in principle be hit.
    Accepted: the window is only the grace sleep, bounded by taking the
    snapshot before the first signal rather than walking the tree again.
    """

    if pid <= 1:
        return
    descendants = _descendant_pids(pid)
    # SIGKILL is POSIX-only in the signal module; this path never runs on
    # Windows, but the fallback keeps the seam importable/testable there.
    for index, sig in enumerate((signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM))):
        hits = 0
        for target_pid in (pid, *descendants):
            for target in (os.kill, os.killpg):
                try:
                    target(target_pid, sig)
                    hits += 1
                except OSError:
                    pass
        if index == 0 and hits:
            time.sleep(2)


def kill_tree(pid: int) -> None:
    """Terminate a process and all of its children."""

    if os.name == "nt":
        subprocess.run(
            [system_tool("taskkill.exe"), "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
            timeout=30,
            **no_window_kwargs(),
        )
        return
    _kill_tree_posix(pid)


def no_window_kwargs() -> dict[str, Any]:
    """Popen/run arguments that keep a console program from opening a window on Windows.

    The background runner has no console of its own, so without this every console
    program it starts (version and login checks, taskkill) flashes a window.
    """

    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def new_group_kwargs() -> dict[str, Any]:
    """Popen arguments that put the child in its own process group."""

    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}  # pragma: no cover


def process_command_line(pid: int) -> str | None:
    """A Windows process's command line, or None when it can't be read (gone, access denied)."""

    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class UnicodeString(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    kernel.CloseHandle.argtypes, kernel.CloseHandle.restype = [wintypes.HANDLE], wintypes.BOOL
    query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    query.restype = ctypes.c_long
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = wintypes.ULONG(0)
        query(handle, 60, None, 0, ctypes.byref(size))  # ProcessCommandLineInformation
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if query(handle, 60, buffer, size, ctypes.byref(size)) < 0:
            return None
        text = UnicodeString.from_buffer(buffer)
        return ctypes.wstring_at(text.Buffer, text.Length // 2) if text.Buffer else ""
    finally:
        kernel.CloseHandle(handle)


class _WindowsJob:
    """Own a worker tree, including descendants whose original parent has exited.

    https://learn.microsoft.com/windows/win32/procthread/job-objects
    """

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits), ("IoInfo", ctypes.c_ulonglong * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            "SetInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
            "AssignProcessToJobObject": ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
            "TerminateJobObject": ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            "QueryInformationJobObject": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.c_void_p], wintypes.BOOL),
            "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = arguments, result
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.kernel.CloseHandle(self.handle)
            raise error

    def start(self, process: subprocess.Popen) -> None:
        import ctypes
        from ctypes import wintypes

        handle = wintypes.HANDLE(int(process._handle))
        if not self.kernel.AssignProcessToJobObject(self.handle, handle):
            raise ctypes.WinError(ctypes.get_last_error())
        # Popen closes the initial thread handle. Resume through its process handle
        # only after assignment, so even a short-lived worker cannot escape the job.
        resume = ctypes.WinDLL("ntdll").NtResumeProcess
        resume.argtypes, resume.restype = [wintypes.HANDLE], ctypes.c_long
        status = resume(handle)
        if status < 0:
            raise OSError(f"NtResumeProcess failed: {status:#x}")

    def process_ids(self) -> list[int]:
        """The processes still in the job (JobObjectBasicProcessIdList)."""

        import ctypes
        from ctypes import wintypes

        class ProcessIdList(ctypes.Structure):
            _fields_ = [("Assigned", wintypes.DWORD), ("Listed", wintypes.DWORD),
                        ("Ids", ctypes.c_size_t * 1024)]

        listing = ProcessIdList()
        if not self.kernel.QueryInformationJobObject(self.handle, 3, ctypes.byref(listing),
                                                     ctypes.sizeof(listing), None):
            return []
        return [int(listing.Ids[index]) for index in range(min(listing.Listed, 1024))]

    def wait_for_spared(self, markers: tuple[str, ...], seconds: float) -> bool:
        """Wait up to `seconds` while a process in the job has one of `markers` in its command line.

        For a program's own background work that must not be cut off halfway, such as
        agy's self-update, which renames agy.exe away before writing the new one.
        True when such a process was found (and waited for).
        """

        if not markers or seconds <= 0:
            return False
        deadline = time.monotonic() + seconds
        found = False
        while True:
            spared = [pid for pid in self.process_ids()
                      if any(marker in (process_command_line(pid) or "") for marker in markers)]
            if not spared:
                return found
            found = True
            if time.monotonic() >= deadline:
                return found
            time.sleep(0.25)

    def close(self, spare: tuple[str, ...] = (), spare_seconds: float = 0.0) -> None:
        import ctypes
        from ctypes import wintypes

        with contextlib.suppress(Exception):
            self.wait_for_spared(spare, spare_seconds)

        class Accounting(ctypes.Structure):
            _fields_ = [
                ("times", ctypes.c_longlong * 4), ("TotalPageFaultCount", wintypes.DWORD),
                ("TotalProcesses", wintypes.DWORD), ("ActiveProcesses", wintypes.DWORD),
                ("TotalTerminatedProcesses", wintypes.DWORD),
            ]

        try:
            if not self.kernel.TerminateJobObject(self.handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            while True:
                accounting = Accounting()
                if not self.kernel.QueryInformationJobObject(
                    self.handle, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None
                ):
                    raise ctypes.WinError(ctypes.get_last_error())
                if not accounting.ActiveProcesses:
                    break
                time.sleep(0.01)
        finally:
            self.kernel.CloseHandle(self.handle)


BATCH_SUFFIXES = (".cmd", ".bat")
BATCH_UNQUOTED = frozenset("&|<>^()")


def batch_argument_problem(argv: list[str]) -> str | None:
    """Why cmd.exe would not pass `argv` to a .cmd/.bat program unchanged, or None.

    Windows starts a batch file through cmd.exe, which reads the command line that
    subprocess.list2cmdline built: `&`, `|`, `<`, `>`, `^` and parentheses outside
    double quotes start other commands or vanish, and `%` expands variables even
    inside quotes. list2cmdline writes an embedded quote as `\\"`, which cmd.exe
    still counts as a quote, so such an argument can leave the quoted part.
    """

    if not argv or Path(str(argv[0])).suffix.lower() not in BATCH_SUFFIXES:
        return None
    quoted = False
    for char in subprocess.list2cmdline([str(item) for item in argv[1:]]):
        if char in "\r\n":
            return "an argument contains a line break"
        if char == "%":
            return "an argument contains %"
        if char == '"':
            quoted = not quoted
        elif not quoted and char in BATCH_UNQUOTED:
            return f"an argument contains {char!r} that cmd.exe would interpret"
    return None


@contextlib.contextmanager
def worker_process(argv: list[str], *, spare: tuple[str, ...] = (), spare_seconds: float = 0.0,
                   **kwargs: Any) -> Iterator[subprocess.Popen]:
    """Launch a contained worker; destroy its whole tree before releasing its lease.

    On Windows, processes whose command line holds one of `spare` get up to
    `spare_seconds` to finish before the tree goes (see _WindowsJob.wait_for_spared).
    """

    problem = batch_argument_problem(argv) if os.name == "nt" else None
    if problem:
        raise OSError(f"{Path(str(argv[0])).name} is a batch file run by cmd.exe and {problem}; "
                      "point the runtime's binary setting at the program itself (an .exe, or node with its script)")
    job = _WindowsJob() if os.name == "nt" else None
    process = None
    options = new_group_kwargs()
    if job is not None:
        options["creationflags"] |= 0x4  # CREATE_SUSPENDED: assign before the first instruction
    try:
        process = subprocess.Popen(argv, **kwargs, **options)
        if job is not None:
            job.start(process)
        yield process
    finally:
        try:
            if job is not None:
                job.close(spare, spare_seconds)
            elif process is not None:
                # The group can outlive its leader, so cleanup is unconditional.
                kill_tree(process.pid)
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()  # also covers a Windows assignment failure while suspended
                process.wait(timeout=15)
                for stream in (process.stdin, process.stdout):
                    if stream is not None:
                        stream.close()


# Detached children we started. Keeping them referenced lets us reap finished
# ones (no zombies on POSIX) without warnings about still-running processes.
_SPAWNED: list[subprocess.Popen] = []


def spawn_detached(
    argv: list[str],
    log_path: Path,
    env: dict[str, str] | None = None,
    cwd: str | Path | None = None,
) -> int:
    """Start a background process that outlives its parent. Returns its PID."""

    _SPAWNED[:] = [process for process in _SPAWNED if process.poll() is None]
    log = open_private(log_path)
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": log,
        "stderr": log,
        "close_fds": True,
        "env": env,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    try:
        if os.name == "nt":
            base = (
                subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NO_WINDOW
            )
            try:
                # Leave the host's job object so closing the host doesn't kill running jobs.
                process = subprocess.Popen(argv, creationflags=base | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
            except OSError:
                process = subprocess.Popen(argv, creationflags=base, **kwargs)
        else:  # pragma: no cover
            process = subprocess.Popen(argv, start_new_session=True, **kwargs)
    finally:
        log.close()
    _SPAWNED.append(process)
    return process.pid


def python_executable() -> str:
    """The interpreter to use for background runners (pythonw-safe)."""

    executable = Path(sys.executable)
    if executable.name.lower() == "pythonw.exe":
        candidate = executable.with_name("python.exe")
        if candidate.exists():
            return str(candidate)
    return str(executable)
