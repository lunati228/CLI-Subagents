"""What the parent session told the agent while it ran: its messages and its answers to questions.

The reviewer judges an action by them as by the task, so a direct permission counts. They come from the
job's message folder, which the caller writes and the agent's sandboxed commands can't reach. An answer
carries the question, because "yes" alone says nothing; the question is the agent's own text.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

MAX_BYTES = 1024 * 1024  # the newest part of each log


def clip(text: str, limit: int) -> str:
    """The text on one line, its middle cut out when it is longer than `limit`."""

    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return f"{compact[:limit - 260]} ... [truncated] ... {compact[-220:]}"


def _lines(path: Path) -> list[dict[str, Any]]:
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, 2)
            handle.seek(max(0, size - MAX_BYTES))
            raw = handle.read()
    except FileNotFoundError:
        return []
    records = []
    for line in raw.split(b"\n"):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            records.append(value)
    return records


def read_messages(channel: Path) -> list[dict[str, Any]]:
    """[{"text", "question"?, "from_job"?}] in one job's message folder, oldest first. Raises OSError."""

    records = [record for record in _lines(channel / "inbox.jsonl") if str(record.get("text") or "").strip()]
    if not records:
        return []
    asked = {record.get("id"): str(record.get("text") or "") for record in _lines(channel / "outbox.jsonl")
             if record.get("kind") == "question"} if any(record.get("reply_to") for record in records) else {}
    return [{
        "text": str(record["text"]),
        **({"question": asked.get(record["reply_to"]) or "(unknown)"} if record.get("reply_to") else {}),
        **({"from_job": str(record["from_job"])} if record.get("from_job") else {}),
    } for record in records]


def messages(context: dict[str, Any]) -> list[dict[str, Any]]:
    """Everything the parent said to this conversation; nothing when the current messages can't be read
    (the newest may withdraw an older permission)."""

    channel = context.get("channel")
    try:
        current = read_messages(Path(channel)) if channel else []
    except OSError:
        return []
    return [*(context.get("earlier_messages") or []), *current]


def digest(said: list[dict[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode("utf-8", "replace")).hexdigest()
