"""`csa peek <job> --json --since <cursor>`: an incremental live feed for panes that poll.

A pane that shows a running job polls every few seconds. A full peek re-reads the whole
events.jsonl each time; this reads only the bytes after the cursor, turns the new events into
items (thinking, messages, steps, notices, notes for the manager) with the same per-runtime
describers `csa follow` uses, and returns them with the job's state, heartbeat, cost and a new
cursor. The shape is documented in docs/live-feed.md.

The cursor is opaque to callers: base64 JSON with the byte offset, the step count, the last
heartbeat, a checksum of the bytes before the offset (a truncated or replaced log resets the
view), the number of manager notes already shown, the few ids a runtime's describer needs to
avoid repeating a step, and a snapshot of the cost accumulator (`JobCost.snapshot`), so a poll
advances the total from the new events only instead of recounting the whole log. Version 1
cursors (no snapshot) still work: their cost is recounted from the prefix once, then upgraded.
Like peek it never writes.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
import zlib
from typing import Any

from cli_subagents.records import object_or_empty
from cli_subagents import jobs, messages
from cli_subagents.account_names import job_record
from cli_subagents.follow import MESSAGE_CHARS, decode, describer_for, display_text, model_name
from cli_subagents.fsutil import read_json
from cli_subagents.identity import clean
from cli_subagents.job_cost import COST_EVENTS, JobCost, event_rows, valid_cost_snapshot
from cli_subagents.peek import PanelActivity, _liveness, pane_state

VERSION = 2
ITEM_CHARS = MESSAGE_CHARS  # one item's text, like any worker text csa shows
DEFAULT_LIMIT = 100
MAX_LIMIT = 500
CHECK_BYTES = 64
SEEN_KEEP = 64
_STEP_PREFIXES = ("tool: ", "$ ", "edited: ", "search: ", "step: ", "tool error: ", "plan: ", "  ")


def encode_cursor(state: dict[str, Any]) -> str:
    raw = json.dumps(state, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    """None for a first read ("", "0" or None); ValueError for anything that isn't csa's cursor."""

    if cursor is None or cursor.strip() in ("", "0"):
        return None
    try:
        text = cursor.strip()
        state = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise ValueError("invalid --since cursor: pass the cursor from the previous read, or 0") from None
    numbers = ("o", "n", "c", "m")
    if (not isinstance(state, dict) or state.get("v") not in (1, VERSION)
            or any(type(state.get(key)) is not int or state[key] < 0 for key in numbers)):
        raise ValueError("invalid --since cursor: pass the cursor from the previous read, or 0")
    return state


def _model(status: dict, spec: dict, runtime: str) -> str | None:
    init = object_or_empty(status.get("init"))
    model = clean(init.get("model")) or spec.get("model")
    if not model:
        try:
            from cli_subagents.config import load_config

            model = load_config().runtime(runtime).default_model
        except Exception:
            model = None
    return model


def _restore(runtime: str, describer: Any, activity: PanelActivity, state: dict[str, Any]) -> None:
    seen = state.get("s")
    if not isinstance(seen, list):
        seen = []
    if runtime == "antigravity":
        describer._seen = {index for index in seen if type(index) is int}
    elif runtime == "opencode":
        session = str(state.get("os") or "")
        describer._started, describer._session = bool(session), session
        pairs = [tuple(pair) for pair in seen if isinstance(pair, list) and len(pair) == 2]
        describer._tools = {(str(a), str(b)) for a, b in pairs}
        activity._seen = {str(b) for _, b in pairs}


def _save(runtime: str, describer: Any, previous: dict[str, Any]) -> dict[str, Any]:
    if runtime == "antigravity":
        return {"s": sorted(describer._seen)[-SEEN_KEEP:]}
    if runtime == "opencode":
        before = [list(pair) for pair in previous.get("s") or [] if isinstance(pair, list)]
        known = {tuple(pair) for pair in before}
        fresh = [list(pair) for pair in describer._tools if pair not in known]
        return {"s": (before + fresh)[-SEEN_KEEP:], "os": describer._session}
    return {}


class _Items:
    """Describer lines in, feed items out: thinking, message, step or notice."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None
        self.last_thought = -1  # index of the newest thinking item

    def event_done(self) -> None:
        if self.current is not None and self.current["kind"] != "step":
            self.current = None  # a step's exit line may follow in the next event

    def add(self, lines: list[str], offset: int) -> None:
        for line in lines:
            if line.startswith(("thinking: ", "says: ")):
                kind, _, text = line.partition(": ")
                self._new("thinking" if kind == "thinking" else "message", text, offset)
            elif self.current is not None and self.current["kind"] in ("thinking", "message") and (
                    not line or line.startswith("  ")):
                self.current["lines"].append(line[2:])
            elif line.startswith("  ") and self.current is not None and self.current["kind"] == "step":
                self.current["lines"].append(line)
            elif line.strip():
                self._new("step" if line.startswith(_STEP_PREFIXES) else "notice", line.strip(), offset)

    def _new(self, kind: str, text: str, offset: int) -> None:
        self.current = {"kind": kind, "lines": [text], "offset": offset}
        self.items.append(self.current)
        if kind == "thinking":
            self.last_thought = len(self.items) - 1

    def finish(self) -> list[dict[str, Any]]:
        out = []
        for item in self.items:
            text = display_text("\n".join(item["lines"]))
            if text.strip():
                out.append({"kind": item["kind"], "text": text, "offset": item["offset"]})
        return out


def feed(job_id: str, cursor: str | None, *, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """New items since `cursor` (None: from the start), the job's state and the next cursor."""

    folder = jobs.job_dir(job_id)
    if not folder.is_dir():
        raise ValueError(f"unknown job: {job_id}")
    previous = decode_cursor(cursor)
    spec = read_json(folder / "spec.json", {})
    spec = job_record(spec) if isinstance(spec, dict) else {}
    status = jobs.load_status(folder, repair=False) or {}
    if not status and not spec:
        raise ValueError(f"unknown job: {job_id}")
    runtime = str(spec.get("runtime") or status.get("runtime") or "")
    live = _liveness(job_id, status)
    running = bool(live["running"])
    state, _collapsed = pane_state(job_id, status, live["state"])
    outcome = status.get("outcome")  # verbatim (X-2/G2), like peek._job_row; "state" keeps the pane word

    path = folder / "events.jsonl"
    start = previous["o"] if previous else 0
    reset = False
    data = b""
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            if previous and (size < start or _checksum(stream, start) != previous["c"]):
                reset, start, previous = True, 0, None
            stream.seek(start)
            data = stream.read()
    except FileNotFoundError:
        if previous and start:
            reset, start, previous = True, 0, None
    except OSError:
        pass
    end = len(data) if not running else data.rfind(b"\n") + 1

    describer = describer_for(runtime)
    describer.full_thinking = True
    activity = PanelActivity(runtime, str(spec.get("cwd") or ""))
    if previous:
        _restore(runtime, describer, activity, previous)
    collected = _Items()
    last = None  # "step" or "thinking", whichever came last
    needles = COST_EVENTS.get(runtime, ())
    cost_changed = previous is None or not running
    cost_events: list[tuple[int, dict]] = []  # suffix cost records, collected before the describer can skip one
    position = 0
    while position < end:
        cut = data.find(b"\n", position, end)
        cut = end if cut < 0 else cut + 1
        raw = data[position:cut]
        offset = start + position
        position = cut
        event = decode(raw)
        if event is None:
            continue
        if any(needle in raw for needle in needles):
            cost_changed = True
            cost_events.append((offset, event))
        try:
            output = describer.describe(event, offset)
        except Exception:
            continue
        before_steps, before_thought = activity.total, collected.last_thought
        activity.observe(event, output)
        collected.add(output, offset)
        collected.event_done()
        if collected.last_thought != before_thought:
            last = "thinking"
        if activity.total != before_steps:
            last = "step"
    new_offset = start + end
    if describer.pending_offset is not None:
        if running:
            new_offset = describer.pending_offset  # a reply still streaming waits for the next read
        else:
            output = describer.flush()
            collected.add(output, describer.pending_offset or new_offset)
    items = collected.finish()

    notes_seen = previous["m"] if previous else 0
    outbox = messages.outbox(job_id)
    for record in outbox[notes_seen:]:
        text = display_text(str(record.get("text") or ""))
        if text.strip():
            items.append({"kind": "question" if record.get("kind") == "question" else "note", "text": text,
                          "id": record.get("id")})

    limit = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    skipped = max(0, len(items) - limit)
    model = _model(status, spec, runtime)
    name = model_name(model, runtime)
    if not running:
        heartbeat = None
    elif last == "thinking":
        heartbeat = f"{name}: thinking"
    elif last == "step":
        heartbeat = activity.title(name)
    else:
        heartbeat = previous.get("h") if previous else None
    try:
        heartbeat_at = int(path.stat().st_mtime)
    except OSError:
        heartbeat_at = None

    carried = previous.get("k") if previous else None
    if not valid_cost_snapshot(carried):
        carried = None
    next_cost_state = carried
    display_cost = None
    if cost_changed:
        # Only events before the new cursor advance the snapshot: a still-streaming
        # reply (pending_offset) is re-read next poll and must not count twice.
        fresh = [(offset, event) for offset, event in cost_events if offset < new_offset]
        cost = _advance_cost(job_id, runtime, status, spec, model, carried, start, fresh)
        next_cost_state = cost.snapshot()  # before finish(): a pending Codex turn stays pending
        display_cost = cost.finish()

    with_check = new_offset
    try:
        with path.open("rb") as stream:
            check = _checksum(stream, with_check)
    except OSError:
        check = 0
    steps = (previous["n"] if previous else 0) + activity.total
    next_state = {"v": VERSION, "o": new_offset, "n": steps, "c": check, "m": len(outbox),
                  **({"h": heartbeat} if heartbeat else {}),
                  **({"k": next_cost_state} if next_cost_state is not None else {}),
                  **_save(runtime, describer, previous or {})}

    started = status.get("started_at") or status.get("created_at") or spec.get("created")
    end_time = (status.get("paused_at") or status.get("finished_at")) if live["state"] not in jobs.ACTIVE_STATES else None
    result: dict[str, Any] = {
        "job_id": job_id,
        "cursor": encode_cursor(next_state),
        "reset": reset,
        "running": running,
        "state": state,
        "outcome": outcome,
        "heartbeat": heartbeat,
        "heartbeat_at": heartbeat_at,
        "steps": steps,
        "elapsed_seconds": round(float((end_time or time.time()) - float(started)), 1) if started else None,
        "items": items[skipped:],
        "skipped": skipped,
        "open_questions": [{"id": item.get("id"), "text": item.get("text")} for item in messages.open_questions(job_id)],
    }
    if cost_changed:
        result["cost"] = display_cost
    return result


def _checksum(stream: Any, offset: int) -> int:
    """CRC-32 of the bytes just before `offset`: a log that was cut or replaced no longer matches."""

    begin = max(0, offset - CHECK_BYTES)
    stream.seek(begin)
    return zlib.crc32(stream.read(offset - begin))


def _advance_cost(job_id: str, runtime: str, status: dict, spec: dict, model: str | None,
                  carried: dict[str, Any] | None, prefix_end: int,
                  fresh: list[tuple[int, dict]]) -> JobCost:
    """The accumulator behind the cost `csa jobs --json` shows, advanced incrementally.

    With a carried snapshot it observes only `fresh` (the cost records already read
    from the suffix). Without one — a first read needs no prefix (`prefix_end` is
    0), a truncated log was reset to 0, and a version 1 or damaged cursor falls
    back to recounting the prefix `[0, prefix_end)` from disk, once.
    """

    from cli_subagents.config import load_config

    config = load_config()
    account = status.get("account") or status.get("assigned_account") or spec.get("account")
    runtime_config = config.runtime(runtime) if runtime in config.runtimes else None
    cost = JobCost(runtime, account, model, status, spec, runtime_config)
    if carried is not None and cost.restore(carried):
        pass
    elif prefix_end:
        rows = event_rows(jobs.job_dir(job_id) / "events.jsonl", runtime)
        try:
            for offset, event in rows:
                if offset >= prefix_end:
                    break
                cost.observe(event)
        finally:
            rows.close()
    for _, event in fresh:
        cost.observe(event)
    return cost
