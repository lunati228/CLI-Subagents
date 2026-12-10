"""Worker records and model tokens, read from the worker's own logs.

`WorkerRecord` collects what a worker's events say about it while it is
followed (peek/live/watch). `clean` reduces a reported model or effort to a
short plain token. `rollout_settings` reads a Codex rollout's last
`turn_context` (job cost). Every value is reduced to a short plain token
before display.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

TAIL_BYTES = 4_000_000  # read from the end of a rollout file

_NOT_TOKEN = re.compile(r"[^A-Za-z0-9._:/@+-]")


def clean(value: Any) -> str | None:
    """A model or effort name as a short plain token, or None."""

    text = str(value or "").strip()
    if not text or text.startswith("<"):  # Claude Code's "<synthetic>" entries name no model
        return None
    return _NOT_TOKEN.sub("", text.split("[", 1)[0])[:80] or None


def _tail_lines(path: Path, limit: int = TAIL_BYTES) -> list[bytes]:
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - limit))
        lines = handle.read().splitlines()
    return lines[1:] if size > limit else lines  # the first line may be cut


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


