"""Which model a worker runs, read from the worker's own records.

The worker's model and effort come from its CLI's own records: Claude Code's
init event and session transcript, Codex's rollout file (`turn_context`) and
Antigravity's init event. OpenCode's JSON output does not name the model, so
its session store is read instead. Every value is reduced to a short plain
token before display.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TAIL_BYTES = 4_000_000  # read from the end of a transcript or rollout file
SOURCES = {"claude": "the worker's transcript", "codex": "Codex's session log", "antigravity": "the worker's start event",
           "opencode": "OpenCode's session store"}

_NOT_TOKEN = re.compile(r"[^A-Za-z0-9._:/@+-]")
_CLAUDE_MODEL = re.compile(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?")


def clean(value: Any) -> str | None:
    """A model or effort name as a short plain token, or None."""

    text = str(value or "").strip()
    if not text or text.startswith("<"):  # Claude Code's "<synthetic>" entries name no model
        return None
    return _NOT_TOKEN.sub("", text.split("[", 1)[0])[:80] or None


def display_model(model: str) -> str:
    """`claude-haiku-5-5` reads as "Haiku 5.5"; other names stay as reported."""

    match = _CLAUDE_MODEL.fullmatch(model)
    if not match:
        return model
    family, major, minor = match.groups()
    return f"{family.capitalize()} {major}" + (f".{minor}" if minor else "")


def _tail_lines(path: Path, limit: int = TAIL_BYTES) -> list[bytes]:
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - limit))
        lines = handle.read().splitlines()
    return lines[1:] if size > limit else lines  # the first line may be cut


def transcript_model(path: Path) -> tuple[str, str | None] | None:
    """(model, effort) of the last answered request in a Claude Code transcript."""

    try:
        lines = _tail_lines(path)
    except OSError:
        return None
    for raw in reversed(lines):
        if b'"assistant"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        message = entry.get("message")
        model = clean(message.get("model")) if isinstance(message, dict) else None
        if model:
            return model, clean(entry.get("effort"))
    return None


def rollout_settings(path: Path) -> tuple[str, str | None] | None:
    """(model, effort) from the last `turn_context` in a Codex rollout file."""

    try:
        lines = _tail_lines(path)
    except OSError:
        return None
    for raw in reversed(lines):
        if b'"turn_context"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        payload = entry.get("payload") if isinstance(entry, dict) and entry.get("type") == "turn_context" else None
        model = clean(payload.get("model")) if isinstance(payload, dict) else None
        if model:
            return model, clean(payload.get("effort"))
    return None


def opencode_settings(session: str) -> tuple[str, str | None] | None:
    """(provider/model, variant) of the last answer in OpenCode v2's session store, read-only.

    OpenCode keeps sessions in `<XDG_DATA_HOME or ~/.local/share>/opencode/opencode.db` (or the
    file `OPENCODE_DB` names, which the worker inherits too); each assistant message's JSON names
    the model it used (`{"model": {"providerID", "id", "variant"}}`).
    Only the `session_message` rows of this session are read. A missing file or another schema
    means the model stays unreported.
    """

    if not re.fullmatch(r"[A-Za-z0-9_-]{4,120}", session):
        return None
    import sqlite3

    # ACCT-28: the worker's database wins. Mirrors sandbox/policy.opencode_db_paths
    # (OPENCODE_DB, then the XDG and default stores) without importing the sandbox
    # package into this display-only module.
    candidates: list[Path] = []
    override = (os.environ.get("OPENCODE_DB") or "").strip()
    if override and override != ":memory:":
        candidates.append(Path(os.path.expandvars(override)).expanduser())
    candidates.append(Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
                      / "opencode" / "opencode.db")
    candidates.append(Path.home() / ".local" / "share" / "opencode" / "opencode.db")
    for path in dict.fromkeys(candidates):
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.is_file():
            continue
        try:
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
                rows = db.execute("select data from session_message where session_id = ? order by seq desc limit 50",
                                  (session,)).fetchall()
        except (sqlite3.Error, OSError, ValueError):
            continue
        for (data,) in rows:
            try:
                model = json.loads(data).get("model") if isinstance(data, str) else None
            except (ValueError, AttributeError):
                continue
            if isinstance(model, dict) and clean(model.get("id")):
                provider = clean(model.get("providerID"))
                name = f"{provider}/{clean(model['id'])}" if provider else clean(model["id"])
                return clean(name) or name, clean(model.get("variant"))
    return None


class WorkerRecord:
    """What the worker's own events say about it, collected while following."""

    def __init__(self, runtime: str) -> None:
        self.runtime = runtime
        self.model: str | None = None
        self.session = ""
        self.answered = False  # the worker produced output after starting

    def observe(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if self.runtime == "claude":
            if kind == "system" and event.get("subtype") == "init":
                self.model = clean(event.get("model"))
                self.session = str(event.get("session_id") or "")
                self.answered = False
            elif kind == "assistant" and self.session:
                self.answered = True
        elif self.runtime == "codex":
            if kind == "thread.started":
                self.session = str(event.get("thread_id") or "")
                self.answered = False
            elif kind in ("item.started", "item.completed") and self.session:
                self.answered = True
        elif self.runtime == "antigravity":
            if event.get("event") == "init":
                init = event.get("init")
                self.model = clean(init.get("model")) if isinstance(init, dict) else None
                self.answered = True
        elif self.runtime == "opencode":
            session = str(event.get("sessionID") or "")
            if session and session != self.session:  # a new attempt runs a new session
                self.session, self.answered = session, False
            if kind in ("text", "tool_use", "step_finish") and self.session:
                self.answered = True


@dataclass
class Worker:
    model: str | None
    effort: str | None
    source: str | None


def _account_home(runtime: str, account: str | None) -> Path | None:
    from cli_subagents.config import load_config

    try:
        found = load_config().runtime(runtime).find(account or "primary")
    except Exception:  # identity is display text; a config problem never stops a follow
        return None
    return found.home if found else None


def worker_identity(record: WorkerRecord, account: str | None, final: bool = False) -> Worker | None:
    """The worker's model and effort, or None while its records aren't written yet."""

    runtime = record.runtime
    if runtime == "opencode":
        if not (record.answered or final):
            return None  # OpenCode stores the model with the first answer
        found = opencode_settings(record.session) if record.session else None
        return Worker(found[0], found[1], SOURCES["opencode"]) if found else Worker(None, None, None)
    if runtime == "claude":
        if not (record.answered or final):
            return None  # the transcript entry follows the first answer
        home = _account_home(runtime, account) if record.session else None
        if home and re.fullmatch(r"[A-Za-z0-9-]+", record.session):
            for path in (home / "projects").glob(f"*/{record.session}.jsonl"):
                found = transcript_model(path)
                if found:
                    return Worker(found[0], found[1], SOURCES["claude"])
        return Worker(record.model, None, "the worker's start event" if record.model else None)
    if runtime == "codex":
        if record.session:
            from cli_subagents.runtimes.codex import find_rollout

            home = _account_home(runtime, account)
            rollout = find_rollout(home, record.session) if home else None
            found = rollout_settings(rollout) if rollout else None
            if found:
                return Worker(found[0], found[1], SOURCES["codex"])
        return Worker(None, None, None) if (record.answered or final) else None
    if runtime == "antigravity":
        if record.model:
            return Worker(record.model, None, SOURCES["antigravity"])
        return Worker(None, None, None) if final else None
    return Worker(None, None, None)


