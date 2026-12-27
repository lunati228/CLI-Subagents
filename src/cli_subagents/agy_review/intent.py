"""What the agent itself says it is doing, for the reviewer: an explanation, never a permission.

Read from the job's event stream (its last words before the call) and from the labels agy's
model writes on a call. All of it is the agent's own text and may repeat text from a hostile
file, so the caller leaves it out for anything the fixed rules found risky.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .parent import clip

MAX_CHARS = 600
TAIL_BYTES = 256 * 1024
MAX_CALLS_SINCE = 3  # older words were about something else


def _last_words(events: Path) -> str:
    """The agent's latest message, or else its latest notes to itself, when at most a few calls old."""

    try:
        with events.open("rb") as handle:
            size = handle.seek(0, 2)
            handle.seek(max(0, size - TAIL_BYTES))
            raw = handle.read()
    except OSError:
        return ""
    notes = ""
    streamed: list[str] = []
    calls: set[str] = set()
    for line in reversed(raw.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue  # the first line may be cut, the last one still being written
        if not isinstance(event, dict):
            continue
        part = event.get("part")
        if not isinstance(part, dict):
            part = {}
        step = event.get("step_update")
        if not isinstance(step, dict):
            step = {}
        kind = event.get("type")
        if step.get("step_type") == "agent_response" and isinstance(step.get("text_delta"), str):
            streamed.append(step["text_delta"])
            continue
        if streamed and "".join(streamed).strip():
            break
        if kind == "text" and str(part.get("text") or "").strip():
            return str(part["text"])
        if kind == "reasoning" and not notes:
            notes = str(part.get("text") or "").strip()
        if kind == "tool_use" or step.get("step_type") == "tool":
            calls.add(str(part.get("callID") or part.get("id") or step.get("step_index") or len(calls)))
            if len(calls) > MAX_CALLS_SINCE:
                break
    return "".join(reversed(streamed)).strip() or notes


def statement(context: dict[str, Any], args: dict[str, Any]) -> str:
    """One short line of the agent's own words about this call, or an empty string."""

    labels = [str(value) for key, value in args.items() if key.lower() in ("toolaction", "toolsummary") and isinstance(value, str)]
    words = _last_words(Path(str(context["log"])).with_name("events.jsonl")) if context.get("log") else ""
    return clip(" | ".join(item for item in (*dict.fromkeys(labels), words) if item.strip()), MAX_CHARS)
