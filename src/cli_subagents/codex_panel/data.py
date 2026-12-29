"""A narrow, read-only view over the same feeds as jobs, peek and usage."""

from __future__ import annotations

import math
import os
import re
import threading
from typing import Any

from cli_subagents import jobs, peek, usage_view
from cli_subagents.config import load_config

Row = dict[str, Any]
JOB_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# Do not display raw commands from an activity headline.
ACTIVITY = re.compile(r"^(?:[^:]{1,48}: )?(running tests|running a PowerShell command|running a shell command|"
                      r"running|editing|reading|searching the web|searching|using|messaging the manager|"
                      r"asking the manager|checking for messages from the manager|starting a helper|"
                      r"waiting for a helper|messaging a helper|checking a helper's progress|working)\b")
PRIVATE = re.compile(r"(?i)(?:[A-Z]:[\\/]|[/\\]{2}|/[\w.-]+/|[\w.+-]+@[\w.-]+|"
                     r"sk-[\w-]{8}|gh[pousr]_|github_pat_|bearer\s|(?:password|token|key|secret)\s*[:=])")


def _text(value: Any, limit: int = 96) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value[:512].split())
    if not text or PRIVATE.search(text) or re.search(r"[\u202a-\u202e\u2066-\u2069]", text):
        return None
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _fields(row: Row, strings: str, numbers: str = "") -> Row:
    result: Row = {key: _text(row.get(key)) for key in strings.split()}
    for key in numbers.split():
        value = row.get(key)
        number = isinstance(value, (float, int)) and not isinstance(value, bool)
        result[key] = value if number and value is not None and 0 <= value <= 1e15 and math.isfinite(value) else None
    return result


def _usage() -> Row:
    data = usage_view.json_snapshot(load_config, cached=True)
    accounts = []
    for row in data["accounts"]:
        account = _fields(row, "account runtime label plan state", "running_jobs max_jobs updated_at cooldown_until")
        account["stale"] = bool(row.get("usage_stale") or row.get("check_failed"))
        account["windows"] = [_fields(w, "name group", "left_percent resets_at") for w in row["windows"]]
        accounts.append(account)
    return {
        **_fields(data, "", "generated_at"), "pending": bool(data.get("refresh_pending")),
        "accounts": accounts,
        "spend": [_fields(s, "account label period", "used_usd cap_usd") for s in data["spend"]],
    }


def _row(job: Row) -> Row:
    data = _fields(job, "job_id runtime account account_plan model effort access state outcome backend continues",
                   "duration_seconds started_at")
    if not JOB_ID.fullmatch(data["job_id"] or "") or not data["state"]:
        raise ValueError("Invalid job")
    data["title"] = _text(job.get("title"), 120)
    data["cost"] = _fields(job.get("cost") or {}, "kind", "usd")
    activity = ACTIVITY.match(job.get("heartbeat") or "")
    if job.get("read_only"):
        data["activity"] = _text(job.get("heartbeat"))
    elif activity:
        verb = activity[1]
        data["activity"] = {
            "running": "running a command", "using": "using a tool", "editing": "editing files",
            "reading": "reading files",
        }.get(verb, verb)
    return data


def _detail(job_id: str) -> Row:
    entry = peek.snapshot(job_id, text=False)
    if entry["job_id"] != job_id:
        raise ValueError("Job changed")
    data = _fields(entry, "state outcome worker_model model_check worker_effort effort_check", "elapsed_seconds steps")
    if entry.get("read_only"):
        data["activity"] = _text(entry.get("heartbeat"))
        data["thread"] = _text(entry.get("thread_id"))
    if entry.get("open_questions") and data["state"] in ("starting", "running", "queued"):
        data["state"] = "waiting"
    data["tools"] = [_fields(call, "tool status") for call in entry.get("tool_calls", [])[-8:]]
    return data


class Feed:
    """One view. A detail read must refer to a job already listed in its scope."""

    def __init__(self, session: str | None = None):
        if os.environ.get("CLI_SUBAGENTS_JOB_ID") or os.getenv("CLI_SUBAGENTS_DEPTH") not in (None, "", "0"):
            raise ValueError("Open the panel from the manager session.")
        self.session = session if session is not None else jobs.caller_owner()
        if self.session is not None and (not self.session.strip() or len(self.session) > 256):
            raise ValueError("Invalid session id.")
        self._visible: dict[str, set[str]] = {}
        self._lock = threading.Lock()

    def read(self, request: Row) -> Row:
        if request == {"view": "init"}:
            return {"session": bool(self.session)}
        if not self._lock.acquire(blocking=False):
            raise ValueError("A read is in progress")
        try:
            if request == {"view": "usage"}:
                return _usage()
            scope = request.get("scope")
            if scope not in ("session", "all") or (scope == "session" and not self.session):
                raise ValueError("Choose a scope")
            if request == {"view": "jobs", "scope": scope}:
                session = self.session if scope == "session" else None
                feed = peek.job_feed(20 if session is None else None, include_finished=True,
                                     session_id=session, include_chain_history=session is None,
                                     include_remote=True)
                # Ancestors from another session inform chain totals in the CLI.
                # They don't belong in this session's list or spend.
                rows = [_row(j) for j in feed["jobs"] if not j.get("chain_context")]
                self._visible[scope] = {j["job_id"] for j in rows}
                return {"jobs": rows}
            job_id = request.get("job")
            if (request == {"view": "detail", "scope": scope, "job": job_id}
                    and isinstance(job_id, str) and job_id in self._visible.get(scope, set())):
                return _detail(job_id)
            raise ValueError("Unknown panel request")
        finally:
            self._lock.release()
