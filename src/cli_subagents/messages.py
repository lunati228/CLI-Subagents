"""Two-way messages between the main session and a running subagent.

Each job's `channel` folder holds two append-only logs:

    outbox.jsonl   worker -> main session: progress notes and questions
    inbox.jsonl    main session -> worker: follow-ups and answers

plus small JSON files that remember which entries each side has already seen,
so every message is delivered once. The csa-parent tools run on the host, like
OpenCode and the review gate. Sandboxed shell commands cannot access the job
folder, including its channel, status, spec and review files.
Jobs created before the channel folder existed keep their files in the job folder.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from cli_subagents.fsutil import file_lock, make_private_dir, read_json, write_json
from cli_subagents.jobs import job_dir

CHANNEL = "channel"
LEGACY_FILES = ("inbox.jsonl", "outbox.jsonl")


def channel_dir(job_id: str) -> Path:
    """Where a job's message files live (created on first write)."""

    folder = job_dir(job_id)
    channel = folder / CHANNEL
    if not channel.is_dir() and any((folder / name).exists() for name in LEGACY_FILES):
        return folder
    return channel


def _write_line(path: Path, record: dict[str, Any]) -> None:
    """Append one record, on its own line even when an earlier write was cut short (a full disk)."""

    # A lone surrogate (half an emoji from a cut JSON string) has no UTF-8 form: "?" stands in.
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8", "replace")
    with path.open("ab+") as handle:
        if handle.seek(0, 2):
            handle.seek(-1, 2)
            if handle.read(1) != b"\n":
                line = b"\n" + line
        handle.write(line)


def _append(path: Path, record: dict[str, Any]) -> dict[str, Any]:
    with file_lock(path.with_suffix(".lock")):
        _write_line(path, record)
    return record


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records = []
    # Physical lines only: splitlines() would also split on U+2028/U+2029/U+0085 inside a record.
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and isinstance(value.get("id"), str):  # every record csa writes has an id
            records.append(value)
    return records


def _take_unseen(job_id: str, log: str, seen_file: str) -> list[dict[str, Any]]:
    folder = channel_dir(job_id)
    seen_path = folder / seen_file
    with file_lock(seen_path.with_suffix(".lock")):
        seen = set(read_json(seen_path, []) or [])
        fresh = [record for record in _read(folder / log) if record.get("id") not in seen]
        if fresh:
            write_json(seen_path, sorted(seen | {record["id"] for record in fresh}))
    return fresh


def _mark_seen(job_id: str, seen_file: str, ids: set[str]) -> None:
    seen_path = channel_dir(job_id) / seen_file
    with file_lock(seen_path.with_suffix(".lock")):
        seen = set(read_json(seen_path, []) or [])
        if not ids <= seen:
            write_json(seen_path, sorted(seen | ids))


def _record(kind: str, text: str, **extra: Any) -> dict[str, Any]:
    # Preserve the accepted payload exactly; strip() is only the emptiness test.
    text = str(text or "")
    if not text.strip():
        raise ValueError("message text is empty")
    return {"id": secrets.token_hex(4), "time": time.time(), "kind": kind, "text": text, **extra}


def _to_worker(text: str, reply_to: str | None) -> dict[str, Any]:
    record = _record("answer" if reply_to else "follow_up", text, reply_to=reply_to)
    # A message a worker sent (to its helper) isn't the main session's word: the review gate tells them apart.
    sender = os.environ.get("CLI_SUBAGENTS_JOB_ID")
    return {**record, "from_job": sender} if sender else record


# Worker side ------------------------------------------------------------------


def post_from_worker(job_id: str, text: str, kind: str = "message") -> dict[str, Any]:
    return _append(channel_dir(job_id) / "outbox.jsonl", _record(kind, text))


def take_for_worker(job_id: str) -> list[dict[str, Any]]:
    """Follow-ups and answers the worker hasn't read yet."""

    return _take_unseen(job_id, "inbox.jsonl", "inbox-read.json")


def unmark_read_for_worker(job_id: str, ids: set[str]) -> None:
    """Return claimed inbox entries to unread when no follow-up worker ever received them."""

    if not ids:
        return
    seen_path = channel_dir(job_id) / "inbox-read.json"
    with file_lock(seen_path.with_suffix(".lock")):
        seen = set(read_json(seen_path, []) or [])
        remaining = seen - ids
        if remaining != seen:
            write_json(seen_path, sorted(remaining))


def close_or_continue(job_id: str, session_id: str | None, account: str | None,
                      can_continue: bool = False, *, resume_model: str | None = None) -> list[dict[str, Any]]:
    """Atomically take a follow-up turn or close acceptance before the final drain."""

    folder = job_dir(job_id)
    with file_lock(folder / "inbox.lock"):
        if can_continue:
            pending = take_for_worker(job_id)
            if pending:
                return pending
        if not (folder / "inbox-closed.json").exists():
            closed = {"session_id": session_id, "account": account}
            if resume_model is not None:
                closed["resume_model"] = resume_model
            write_json(folder / "inbox-closed.json", closed)
    return []


def undelivered(job_id: str) -> list[dict[str, Any]]:
    """Inbox entries the worker never read: not taken by the runner or check_parent_messages and
    not matched to a question by ask_parent. Entries the inbox hook showed (only a hint to the
    model, which the runner's follow-up turn would have repeated) get `"hinted": True`.

    Call it after close_or_continue closed the inbox; then the list can't grow.
    """

    folder = channel_dir(job_id)
    read = set(read_json(folder / "inbox-read.json", []) or [])
    hinted = set(read_json(folder / "inbox-hooked.json", []) or [])
    return [{**record, "hinted": record.get("id") in hinted}
            for record in _read(folder / "inbox.jsonl") if record.get("id") not in read]


def queue_for_worker(job_id: str, text: str, reply_to: str | None = None) -> dict[str, Any] | None:
    """Accept a message only while the runner can still drain its inbox."""

    folder = job_dir(job_id)
    record = _to_worker(text, reply_to)
    with file_lock(folder / "inbox.lock"):
        if (folder / "inbox-closed.json").exists():
            return None
        inbox = channel_dir(job_id) / "inbox.jsonl"
        make_private_dir(inbox.parent)
        _write_line(inbox, record)
    return record


def take_for_hook(job_id: str) -> list[dict[str, Any]]:
    """Inbox entries the worker's message hook hasn't shown yet (doesn't mark them read)."""

    read = set(read_json(channel_dir(job_id) / "inbox-read.json", []) or [])
    return [item for item in _take_unseen(job_id, "inbox.jsonl", "inbox-hooked.json") if item.get("id") not in read]


def texts_for_hook(job_id: str) -> list[str]:
    """What the worker's message hook tells the model: one text per new inbox entry."""

    return [
        f"Answer from the main session to your question {item['reply_to']}: {item.get('text')}" if item.get("reply_to")
        else f"New instruction from the main session, apply it to your current task: {item.get('text')}"
        for item in take_for_hook(job_id)
    ]


def settle_shown(job_id: str, seen: int) -> list[dict[str, Any]]:
    """Mark the entries the message hook showed as read, once the worker's CLI reported adding that many.

    Returns them. With fewer reported, nothing changes and the runner's follow-up turn repeats them.
    """

    shown = [item for item in undelivered(job_id) if item["hinted"]]
    if not shown or seen < len(shown):
        return []
    _mark_seen(job_id, "inbox-read.json", {item["id"] for item in shown})
    return shown


def earlier_from_parent(job_id: str) -> list[dict[str, Any]]:
    """What the parent said in the jobs this one continues, oldest first: each job's prompt, then its messages.

    The review gate judges an action by it, so a permission given before a pause still counts after it.
    """

    from cli_subagents.agy_review import parent as review_parent  # deferred: read-only commands never need it

    chain: list[str] = []
    current = _json_object(job_dir(job_id) / "status.json").get("continues")
    while isinstance(current, str) and current and current not in chain and len(chain) < 20:
        chain.append(current)
        try:
            current = _json_object(job_dir(current) / "status.json").get("continues")
        except ValueError:  # not a job id
            break
    said: list[dict[str, Any]] = []
    for job in reversed(chain):
        try:
            spec = _json_object(job_dir(job) / "spec.json")
            if spec.get("prompt"):
                said.append({"text": str(spec["prompt"]), **({"from_job": "worker"} if (spec.get("depth") or 1) > 1 else {})})
            said += review_parent.read_messages(channel_dir(job))
        except (OSError, ValueError):
            continue
    # The reviewer reads less than this of each; the context file has a size limit.
    return [{**item, "text": review_parent.clip(item["text"], 2500)} for item in said[-40:]]


def review_context(job_id: str, depth: int) -> dict[str, Any]:
    """The review gate's context keys for what the parent says to this job."""

    return {"channel": str(job_dir(job_id) / CHANNEL), "earlier_messages": earlier_from_parent(job_id),
            "task_from_worker": depth > 1}


def _json_object(path: Path) -> dict[str, Any]:
    try:
        data = read_json(path, {})
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


WAIT_FOR_REPLY_POLL_SECONDS = 1.0
WAIT_FOR_REPLY_MAX_POLL_SECONDS = 2.0


def wait_for_reply(job_id: str, question_id: str, timeout: float) -> dict[str, Any] | None:
    """The answer to one question. Marks only that answer read: other inbox entries
    stay for check_parent_messages, the inbox hook and the runner's follow-up turn.

    The poll backs off (1s, then 2s) while the inbox is unchanged and drops back
    to 1s when it changes, so an answer is still seen within
    WAIT_FOR_REPLY_MAX_POLL_SECONDS and the sleep never overshoots the deadline.
    """

    deadline = time.monotonic() + timeout
    delay = WAIT_FOR_REPLY_POLL_SECONDS
    previous: tuple[Any, ...] | None = None
    while True:
        records = _read(channel_dir(job_id) / "inbox.jsonl")
        for record in records:
            if record.get("reply_to") == question_id:
                _mark_seen(job_id, "inbox-read.json", {record["id"]})
                return record
        now = time.monotonic()
        if now >= deadline:
            return None
        signature = tuple(record.get("id") for record in records)
        if previous is not None:
            delay = WAIT_FOR_REPLY_POLL_SECONDS if signature != previous else min(
                delay * 2, WAIT_FOR_REPLY_MAX_POLL_SECONDS)
        previous = signature
        # Trimmed to the deadline; the loop polls once more after this sleep, so an
        # answer landing inside the final sleep is still seen (as in jobs.wait_for).
        time.sleep(min(delay, max(0.0, deadline - now)))


# Main-session side --------------------------------------------------------------


def post_to_worker(job_id: str, text: str, reply_to: str | None = None) -> dict[str, Any]:
    return _append(channel_dir(job_id) / "inbox.jsonl", _to_worker(text, reply_to))


def take_for_host(job_id: str) -> list[dict[str, Any]]:
    """Worker messages the main session hasn't been shown yet."""

    return _take_unseen(job_id, "outbox.jsonl", "outbox-delivered.json")


def delivered(job_id: str) -> set[str]:
    """Outbox entries the main session was already shown (read-only)."""

    return set(read_json(channel_dir(job_id) / "outbox-delivered.json", []) or [])


def mark_delivered(job_id: str, ids: set[str]) -> None:
    """The main session was shown exactly these outbox entries."""

    if ids:
        _mark_seen(job_id, "outbox-delivered.json", ids)


def has_new_for_host(job_id: str) -> bool:
    folder = channel_dir(job_id)
    seen = set(read_json(folder / "outbox-delivered.json", []) or [])
    return any(record.get("id") not in seen for record in _read(folder / "outbox.jsonl"))


def outbox(job_id: str) -> list[dict[str, Any]]:
    """Every worker message, oldest first."""

    return _read(channel_dir(job_id) / "outbox.jsonl")


def answers(job_id: str) -> dict[str, str]:
    """Answers the main session sent, by question id."""

    return {
        str(record["reply_to"]): str(record.get("text") or "")
        for record in _read(channel_dir(job_id) / "inbox.jsonl")
        if record.get("reply_to")
    }


def followed(job_id: str) -> set[str]:
    """Outbox entries a `csa follow` already printed (its own cursor, beside the host's)."""

    return set(read_json(channel_dir(job_id) / "outbox-followed.json", []) or [])


def mark_followed(job_id: str, ids: set[str]) -> None:
    """A follower printed these entries: the host has them now, so they count as delivered too."""

    if ids:
        _mark_seen(job_id, "outbox-followed.json", ids)
        _mark_seen(job_id, "outbox-delivered.json", ids)


def open_questions(job_id: str) -> list[dict[str, Any]]:
    folder = channel_dir(job_id)
    answered = {record.get("reply_to") for record in _read(folder / "inbox.jsonl")}
    return [record for record in _read(folder / "outbox.jsonl") if record.get("kind") == "question" and record["id"] not in answered]
