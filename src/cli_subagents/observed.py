"""Read-only panel rows. Observations never enter the job store or its admission counts."""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import re
import stat
import time
from typing import Any

from . import jobs, ran_model
from .config import home
from .fsutil import file_lock, is_link, write_json

BRIDGE_TTL = 120
JOB = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
LABELS = {"bridge": "PC bridge", "cloud": "Codex Cloud", "ssh": "SSH", "codespace": "Codespace"}
ACTIVE = ("queued", "running", "waiting")
OUTCOMES = {"done": "success", "failed": "failed", "cancelled": "cancelled"}
MESSAGES = {
    "queued": "Queued on the bridge",
    "running": "Bridge worker active",
    "waiting": "Reservation pending. Check the original job.",
    "done": "Worker finished",
    "failed": "Worker failed",
    "cancelled": "Job cancelled",
    "stale": "Status unknown. Check the original job before starting more work.",
}


def manager_identity() -> dict[str, str | None]:
    """Capture the local caller at dispatch. Never infer ownership from a checkout."""
    owner = jobs.caller_owner()
    session = (os.environ.get("CLAUDE_CODE_SESSION_ID") or owner) if owner else None
    return {"session_id": session, "owner_session": owner}


def _require(ok: object) -> None:
    if not ok:
        raise ValueError("Invalid remote observation")


def _check_name(value: Any) -> None:
    _require(isinstance(value, str) and NAME.fullmatch(value))


def _read(path: Path, limit: int = 8192) -> dict:
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and not getattr(info, "st_reparse_tag", 0) and info.st_size <= limit)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(len(raw) <= limit)
    data = json.loads(raw)
    _require(isinstance(data, dict))
    return data


def _folder(bridge: bool) -> Path:
    folder = home() / ("observed/bridge" if bridge else "cloud/jobs")
    _require(not is_link(folder.parent) and not is_link(folder))
    return folder


def _metadata(data: dict, now: float) -> dict:
    for key in ("session_id", "owner_session", "worker_model"):
        if data.get(key) is not None:
            _check_name(data[key])
    for key in ("account", "model"):
        _check_name(data[key])
    _require(data["runtime"] in ("claude", "codex") and data["access"] in ("read", "edit"))
    efforts = ("low", "medium", "high", "xhigh", "max")
    _require(data["effort"] in efforts)
    _require(data.get("worker_effort") is None or data["worker_effort"] in efforts)
    _require(data["state"] in (*ACTIVE, *OUTCOMES, "stale"))
    start, update = data["started_at"], data["updated_at"]
    _require(type(start) in (float, int) and type(update) in (float, int) and 0 < start <= update <= now + 5)
    return data


def _bridge(data: dict, job: str, now: float) -> dict:
    _require(type(data["schema"]) is int and data["schema"] == 1 and data["job_id"] == job)
    _require(data["state"] != "waiting")
    if data.get("thread_id") is not None:
        _require(re.fullmatch(r"[a-f0-9]{12}", data["thread_id"]))
    # Project onto the fixed schema on both write and read. No task, cwd, notes, errors or commands.
    keys = ("schema", "job_id", "runtime", "model", "worker_model", "account", "access", "effort", "state",
            "started_at", "updated_at", "session_id", "owner_session", "thread_id")
    return _metadata({key: data.get(key) for key in keys}, now)


def publish_bridge(record: dict) -> None:
    """Atomically publish a local manager's observation. Never call this from the worker."""
    job = record["job_id"]
    _require(isinstance(job, str) and JOB.fullmatch(job) and not os.getenv("CLI_SUBAGENTS_JOB_ID"))
    now = time.time()
    data = _bridge(record, job, now)
    _require(all(data[key] == value for key, value in manager_identity().items()))
    folder = _folder(True)
    path = folder / f"{job}.json"
    lock = folder / "publish.lock"
    _require(not is_link(lock))
    with file_lock(lock):
        if path.exists():
            previous = _bridge(_read(path), job, now)
            fixed = ("started_at", "runtime", "account", "model", "access", "effort", "session_id", "owner_session")
            _require(all(data[k] == previous[k] for k in fixed))
            if previous["thread_id"]:
                _require(data["thread_id"] in (None, previous["thread_id"]))
                data["thread_id"] = previous["thread_id"]
            if previous["state"] in OUTCOMES or previous["updated_at"] > data["updated_at"]:
                return
        write_json(path, data)


def _ledger(folder: Path, job: str, now: float) -> tuple[str, dict, str]:
    _require(not is_link(folder))
    record = _read(folder / "status.json", 65536)
    stage = record["state"]
    _require(stage in ("unresolved", "review", "discarded", "refused", "failed"))
    spec = _read(folder / "plan.json", 262144)
    _require(spec["job"] == job and isinstance(spec["paths"], list))
    backend = "cloud"
    if spec.get("backend") is not None:
        _require(spec["backend"] == "codespace")
        backend = "ssh" if spec["host"].get("ssh") is True else "codespace"
    started = record.get("started", spec["created"])
    updated = record.get("collected_at", record.get("client_ended", started))
    state = "failed"
    message = "Request refused" if stage == "refused" else "Worker failed"
    if stage == "review":
        state, message = "done", "Ready for local review"
    elif stage == "discarded":
        state, message = "cancelled", "Result discarded"
    elif stage == "unresolved":
        # A reservation is not proof of execution. A disconnected launcher has no fresh heartbeat.
        state = "waiting" if record.get("remote_pending") is True and not record.get("client_ended") else "stale"
        message = MESSAGES[state]
    data = dict(runtime="codex", model=spec["model"], account=spec["account"], effort=spec["effort"],
                access="edit" if spec["paths"] else "read", started_at=started, updated_at=updated,
                session_id=record.get("session_id"), owner_session=record.get("owner_session"), state=state,
                worker_model=record.get("model") if stage == "review" else None,
                worker_effort=record.get("effort") if stage == "review" else None)
    return backend, _metadata(data, now), message


def _row(folder: Path, job: str, *, bridge: bool, now: float, session: str | None = None,
         detail: bool = False) -> dict | None:
    try:
        if bridge:
            data = _bridge(_read(folder / f"{job}.json"), job, now)
            backend, message = "bridge", MESSAGES[data["state"]]
        else:
            backend, data, message = _ledger(folder / job, job, now)
        if session is not None and session not in (data["session_id"], data["owner_session"]):
            return None
        identifier = f"{backend}-{job}"
        state = data["state"]
        started, updated = data["started_at"], data["updated_at"]
        if state in ACTIVE and now - updated > BRIDGE_TTL:
            state, message = "stale", MESSAGES["stale"]
        elapsed = round(max(0, (now if state in ACTIVE else updated) - started), 1)
        actual = data.get("worker_effort")
        fields = ran_model.ModelReport(
            data["model"], data["worker_model"], requested_effort=data["effort"], worker_effort=actual,
            effort_mismatch=actual if actual != data["effort"] else None,
        ).fields()
        row = dict(job_id=identifier, source_job_id=job, backend=backend, read_only=True,
                   runtime=data["runtime"], account=data["account"], account_plan=None, model=data["model"],
                   effort=data["effort"], access=data["access"], state=state, outcome=OUTCOMES.get(state),
                   title=f"{LABELS[backend]} · {data['access']} · {job[-6:]}", cwd="",
                   session_id=data["session_id"], parent_job=None, continues=None, continued_by=None,
                   started_at=int(started), updated_at=int(updated), duration_seconds=elapsed, cost=None,
                   heartbeat=message, heartbeat_at=int(updated), message=message, **fields)
        if detail and bridge and data["thread_id"]:
            row["thread_id"] = data["thread_id"]
        return row
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        # One corrupt or half-replaced record cannot take down either panel.
        return None


def add_rows(feed: dict, *, local_ids: set[str], now: float, session: str | None, finished: bool, limit: int | None) -> None:
    """Keep local history intact. Each external source has its own finished-row budget."""
    for row in feed["jobs"]:
        row.update(backend="local", read_only=False)
    counts: Counter[tuple[str, str, str]] = Counter()
    if not os.getenv("CLI_SUBAGENTS_JOB_ID"):
        for bridge in (True, False):
            try:
                folder = _folder(bridge)
                entries = sorted(folder.iterdir(), reverse=True)
            except (OSError, ValueError):
                continue
            remaining = limit
            for entry in entries:
                job = entry.name.removesuffix(".json") if bridge else entry.name
                if not JOB.fullmatch(job) or (bridge and entry.suffix != ".json"):
                    continue
                row = _row(folder, job, bridge=bridge, now=now, session=session)
                # Local folders win even if filtered out of this session or history page.
                if not row or row["job_id"] in local_ids:
                    continue
                if row["state"] in ACTIVE:
                    counts[row["backend"], row["runtime"], row["account"]] += 1
                elif not finished or (remaining is not None and remaining <= 0):
                    continue
                elif remaining is not None:
                    remaining -= 1
                feed["jobs"].append(row)
    feed["jobs"].sort(key=lambda row: row.get("source_job_id", row["job_id"]), reverse=True)
    feed["remote_active"] = [dict(backend=backend, runtime=runtime, account=account, count=value)
                             for (backend, runtime, account), value in sorted(counts.items())]


def detail(job_id: str, *, since: str | None = None) -> dict[str, Any] | None:
    """A remote detail has a single status notice, no transcript or local controls."""
    backend, _, job = job_id.partition("-")
    if backend not in LABELS or not JOB.fullmatch(job) or jobs.job_dir(job_id).exists():
        return None
    if os.getenv("CLI_SUBAGENTS_JOB_ID"):
        raise ValueError("Remote observations are manager-only")
    bridge = backend == "bridge"
    row = _row(_folder(bridge), job, bridge=bridge, now=time.time(), detail=True)
    if not row or row["job_id"] != job_id:
        raise ValueError(f"Unknown remote observation: {job_id}")
    row.update(running=row["state"] in ACTIVE, elapsed_seconds=row["duration_seconds"], verdict=row["message"],
               now=row["message"], tool_calls=[], steps=0, files_edited=[], open_questions=[], paths={})
    if since is not None:
        # Keep the cursor stable across heartbeats so refreshes don't repeat the same notice.
        cursor = job_id + "-" + row["state"]
        notices = [] if cursor == since else [{"kind": "notice", "text": row["message"]}]
        row.update(items=notices, cursor=cursor, reset=since not in ("0", cursor), skipped=0)
    return row
