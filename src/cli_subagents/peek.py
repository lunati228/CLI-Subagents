"""`csa peek` and the subagent_peek tool: a read-only look at one job.

A manager peeks to see what a job is doing without disturbing it: its state,
whether its runner and worker processes still run, the model and account, the
current step, the last tool calls with short results, the files it edited, the
worker's last message, open questions and where the full event log is.

Peek never writes. It takes no lock, marks no message as delivered, claims no
result and does not record a dead runner as lost (`csa status` and `csa watch`
do that); it only reads the job's files and asks the OS whether its processes
run. A torn status.json is reported, not repaired.
"""

from __future__ import annotations

import re
import time
from collections import defaultdict
from ntpath import basename
from pathlib import Path
from typing import Any

from cli_subagents.records import object_or_empty
from cli_subagents import jobs, messages, observed, ran_model
from cli_subagents.account_names import job_record
from cli_subagents.accounts import account_text, paid_by
from cli_subagents.config import RuntimeConfig, jobs_dir, load_config
from cli_subagents.follow import (
    RUNTIME_LABELS, _SHELL_TOOLS, Activity, decode, describer_for, duration, first_line, model_name, plural, said,
    short,
)
from cli_subagents.fsutil import read_json, recorded_process_alive
from cli_subagents.identity import WorkerRecord, clean
from cli_subagents.job_cost import COST_EVENTS, JobCost, event_rows
from cli_subagents.limits import STALE_RUNNER_SECONDS
from cli_subagents.runtimes.base import CANCELLED, EFFORT_SUFFIX_RE, PAUSED, SUCCESS, USAGE_LIMIT

DEFAULT_TOOL_CALLS = 8
MAX_TOOL_CALLS = 50
MESSAGE_CHARS = 1500
RESULT_CHARS = 160
MAX_FILES = 30
_PROGRAM = re.compile(r"""^(?:"([^"]+)"|'([^']+)'|(\S+))(?:\s+(.*))?$""", re.DOTALL)
_SHELL_WRAPPERS = {
    "powershell": (r"-(?:command|c)", "PowerShell"),
    "pwsh": (r"-(?:command|c)", "PowerShell"),
    "cmd": (r"/[ck]", "Command Prompt"),
    "sh": (r"-[lc]*c", "shell"),
    "bash": (r"-[lc]*c", "shell"),
    "zsh": (r"-[lc]*c", "shell"),
}
_COMPLEX_COMMAND = re.compile(r"""[\r\n;&`|]|(?:^|\s)(?:\$|[a-zA-Z]:[\\/]|\\\\|/)""")
_CSA_TOOL_PREFIX = re.compile(r"^(?:mcp__)?(?:csa[-_]parent|cli[-_]subagents|plugin_cli-subagents_cli-subagents)(?:/|__)")
_CSA_ACTIVITY = {
    "message_parent": "messaging the manager",
    "ask_parent": "asking the manager",
    "check_parent_messages": "checking for messages from the manager",
    "subagent_start": "starting a helper",
    "subagent_wait": "waiting for a helper",
    "subagent_message": "messaging a helper",
    "subagent_peek": "checking a helper's progress",
    "subagent_result": "reading a helper's result",
    "subagent_status": "checking a helper's status",
    "subagent_list": "listing helpers",
    "subagent_cancel": "stopping a helper",
    "subagent_pause": "pausing a helper",
    "subagent_resume": "resuming a helper",
}


def _shell_detail(command: str) -> str:
    launch = _PROGRAM.fullmatch(command.strip())
    if not launch:
        return "a command"
    executable = next(part for part in launch.groups()[:3] if part)
    program = basename(executable)
    wrapper = _SHELL_WRAPPERS.get(program.lower().removesuffix(".exe"))
    shell_name = "shell"
    if wrapper:
        flag, shell_name = wrapper
        match = re.search(rf"(?:^|\s){flag}\s+(.+)$", launch[4] or "", re.IGNORECASE | re.DOTALL)
        command = match[1].strip() if match else ""
        if len(command) >= 2 and command[0] in ("'", '"') and command[0] == command[-1]:
            command = command[1:-1].strip()
    elif program != executable:
        command = f"{program} {launch[4] or ''}".rstrip()
    if not command or _COMPLEX_COMMAND.search(command) or command[0] in ("'", '"'):
        return f"a {shell_name} command"
    return short(command, 68)


class PanelActivity(Activity):
    def add(self, name: str, detail: str = "", call_id: str = "") -> dict[str, Any] | None:
        if name.strip().lower().rsplit("/", 1)[-1] in _SHELL_TOOLS:
            detail = _shell_detail(detail)
        step = super().add(name, detail, call_id)
        action = _CSA_ACTIVITY.get(_CSA_TOOL_PREFIX.sub("", name.strip().lower()))
        if step is not None and action:
            step["action"] = action
        return step

    def title(self, name: str) -> str:
        action = (self.latest or {}).get("action")
        return f"{name}: {action}" if action else super().title(name)


class ToolLog(Activity):
    """Activity that also keeps every tool call with a short summary and result, for the manager."""

    def __init__(self, runtime: str, cwd: str = "") -> None:
        super().__init__(runtime, cwd)
        self.log: list[dict[str, Any]] = []
        self.files: list[str] = []

    def add(self, name: str, detail: str = "", call_id: str = "") -> dict[str, Any] | None:
        step = super().add(name, detail, call_id)
        if step is None:
            return None
        step["tool"] = short(name, 40)
        step["summary"] = short(detail, 120)
        self.log.append(step)
        del self.log[:-MAX_TOOL_CALLS]
        if step["kind"] == "edit" and step["detail"] and step["detail"] not in self.files:
            self.files.append(step["detail"])
        self.steps.clear()  # Activity's per-report list is not used here
        return step

    def result(self, call_id: str, error: bool, text: str, exit_code: Any = None) -> None:
        step = self._calls.get(call_id)
        super().result(call_id, error, text, exit_code)
        if step is not None:
            step["result"] = first_line(text, RESULT_CHARS)
            if error:
                step["error"] = True


def _chain(job_id: str, helper_root: str | None = None, status: dict[str, Any] | None = None) -> dict[str, Any]:
    """The continuation chain around a job, read without touching any status.

    `status` lets a caller that already loaded this job's status (snapshot)
    pass it in instead of opening status.json a second time.
    """

    chain: dict[str, Any] = {}
    if status is None:
        status = jobs.load_status(jobs.job_dir(job_id), repair=False) or {}
    previous = status.get("continues")
    if previous and jobs.job_visible(previous, helper_root):
        chain["continues"] = previous
    current, seen = job_id, {job_id}
    while True:
        try:
            nxt = jobs.next_continuation(current)
            if (not isinstance(nxt, str) or not nxt or nxt in seen
                    or not jobs.job_visible(nxt, helper_root) or not jobs.job_dir(nxt).is_dir()):
                break
        except ValueError:
            break
        seen.add(nxt)
        current = nxt
    if current != job_id:
        latest = _liveness(current, jobs.load_status(jobs.job_dir(current), repair=False) or {})
        chain["latest"] = {"job_id": current, "state": latest["state"], "running": latest["running"]}
    return chain


def _liveness(job_id: str, status: dict[str, Any]) -> dict[str, Any]:
    folder = jobs.job_dir(job_id)
    state = str(status.get("state") or "unknown")
    pid = status.get("runner_pid") or jobs._runner_pid(folder)
    runner = bool(pid) and recorded_process_alive(pid, status.get("runner_started") if pid == status.get("runner_pid") else None)
    worker = bool(status.get("child_pid")) and recorded_process_alive(status.get("child_pid"), status.get("child_started"))
    if status.get("damaged"):
        runner = jobs._runner_pid_alive(folder)
    stale = time.time() - float(status.get("updated_at") or 0) > STALE_RUNNER_SECONDS
    active = state in jobs.ACTIVE_STATES
    if active and not runner and stale and pid:
        state = "lost"  # csa records it as lost on the next status read; peek itself never writes
    return {
        "state": state,
        "runner": {"pid": pid, "alive": runner} if pid else None,
        "worker": {"pid": status.get("child_pid"), "alive": worker} if status.get("child_pid") else None,
        "running": (active and state != "lost") or worker,
    }


def _active_helpers(status: dict[str, Any]) -> list[dict[str, Any]]:
    """The helpers recorded at this job's last automatic continue that are still active, read-only.

    Only those recorded job ids are checked, never every job folder: the pane's live view reads
    this on every poll. A child whose runner died collapses to `lost` under `_liveness` (its
    stored state may still say running) and is not listed.
    """

    helpers = []
    for item in status.get("auto_continue_helpers") or []:
        child = item.get("job_id") if isinstance(item, dict) else None
        if not isinstance(child, str):
            continue
        try:
            child_status = jobs.load_status(jobs.job_dir(child), repair=False) or {}
        except (OSError, ValueError):
            continue
        state = child_status.get("state")
        if state in jobs.ACTIVE_STATES and _liveness(child, child_status)["state"] in jobs.ACTIVE_STATES:
            helpers.append({"job_id": child, "state": state})
    return helpers


def _effective_state(job_id: str, status: dict[str, Any]) -> Any:
    """The state a feed row shows: an active raw state may collapse to `lost`."""

    state = status.get("state")
    if state in jobs.ACTIVE_STATES:
        return _liveness(job_id, status)["state"]
    return state


def verdict(job_id: str, live: dict[str, Any], status: dict[str, Any], chain: dict[str, Any]) -> str:
    """One sentence on what the manager may do next, resume included."""

    latest = chain.get("latest")
    if latest and latest["job_id"] != job_id:
        other = latest["job_id"]
        if latest["running"]:
            return f"Continued by {other}, which is still running: watch or message {other}, never resume this one."
        return f"Continued by {other} ({latest['state']}): peek or continue {other}, not this one."
    if live["running"]:
        if live["state"] not in jobs.ACTIVE_STATES:
            return (f"Its worker process is still alive although the job stopped: don't resume it yet; "
                    f"cancel it (csa cancel {job_id}) or wait.")
        return (f"Still running: watch it (csa watch {job_id}) or message it (csa message {job_id} <text>); "
                "don't resume it.")
    if live["state"] == "paused" or status.get("outcome") == PAUSED:
        return (f"Paused: resume it with csa resume {job_id} (it keeps its conversation), "
                f"or csa message {job_id} --watch \"<text>\"; csa cancel {job_id} stops it for good.")
    outcome = status.get("outcome")
    if live["state"] == "lost" or (outcome and outcome != "success"):
        return (f"Stopped ({outcome or 'lost'}): continue it with csa message {job_id} --watch \"<follow-up>\"; "
                "it keeps its conversation. Follow local rules if they require a fresh worker.")
    if outcome == "success":
        return f"Finished: read the result with csa result {job_id}. If local rules allow a follow-up in the same conversation, use csa message {job_id} --watch."
    return f"State {live['state']}."


def _read_activity(path: Path, log: Activity, *, include_text: bool = True,
                   cost: JobCost | None = None, models: ran_model.ModelReport | None = None) -> tuple[WorkerRecord, str]:
    describer = describer_for(log.runtime)
    record = WorkerRecord(log.runtime)
    last_text = ""
    for offset, event in event_rows(path, log.runtime, activity=True):
        if models:
            models.observe(event)
        if cost:
            cost.observe(event)
        try:
            record.observe(event)
            output = describer.describe(event, offset)
            log.observe(event, output)
        except Exception:
            continue
        if include_text:
            texts, _ = said(output)
            if texts:
                last_text = texts[-1]
    if include_text:
        texts, _ = said(describer.flush())
        if texts:
            last_text = texts[-1]
    return record, last_text


def _stream_activity(path: Path, activity: Activity, cost: JobCost | None = None) -> WorkerRecord:
    """One streaming pass over a job log for an active row (X-1).

    Every decoded event still feeds the cost account and the describer exactly
    as `_read_activity` feeds them, so heartbeat and cost are unchanged; but
    only the latest step is kept, so the step list stays flat however long the
    log grows. `title()` reads the latest step and `_lines` touches only the
    last one, so superseded steps are safe to drop. Pending calls are NOT
    pruned with them: a call can still be in flight when a later one starts
    (parallel tool calls), and its result must still attach (test counts,
    errors) exactly as in `_read_activity`. `_calls` entries remove
    themselves as results arrive, so the map holds only calls in flight.
    """

    describer = describer_for(activity.runtime)
    record = WorkerRecord(activity.runtime)
    offset = 0
    try:
        stream = path.open("rb")
    except OSError:
        return record
    with stream:
        for raw in stream:
            line_offset, offset = offset, offset + len(raw)
            event = decode(raw)
            if event is None:
                continue
            if cost:
                cost.observe(event)
            try:
                record.observe(event)
                activity.observe(event, describer.describe(event, line_offset))
            except Exception:
                continue
            del activity.steps[:-1]
    return record


def _feed_spec(folder: Path) -> dict:
    spec = read_json(folder / "spec.json", {})
    return job_record(spec) if isinstance(spec, dict) else {}


def _session_jobs(folders: list[Path], session_id: str, *, match_owner: bool = False) -> tuple[dict[str, tuple[dict, dict]], set[str]]:
    """The session's jobs plus the parent/continuation links the feed follows.

    Which jobs those are comes from the session index (see jobs.session_index),
    so once it exists only the matched folders' status+spec are opened. The
    links are then re-derived from those freshly read records, exactly as the
    old full scan did, so a matched job with no readable status drops out and
    takes its followers with it. Folders the index marks "unknown" (torn or
    unreadable when it was built) seed the candidate closure, so a restored
    record rejoins the feed — with everything downstream of it — without
    waiting for folder churn. A missing/torn/stale
    index rebuilds from one full scan inside `session_index`; job folders are
    never written here.
    """

    index = jobs.session_index(folders)
    children = defaultdict(list)
    continuations = defaultdict(list)
    for job_id, entry in index.items():
        parent = entry.get("parent")
        if isinstance(parent, str):
            children[parent].append(job_id)
        previous = entry.get("continues")
        if isinstance(previous, str):
            continuations[previous].append(job_id)
            continuations[job_id].append(previous)

    def reachable(pending: list[str], known: Any, *,
                  follow_continuations: bool = False) -> set[str]:
        seen = set()
        while pending:
            job_id = pending.pop()
            if job_id in known and job_id not in seen:
                seen.add(job_id)
                pending.extend(children[job_id])
                if follow_continuations:
                    pending.extend(continuations[job_id])
        return seen

    members = [job_id for job_id, entry in index.items() if entry.get("session") == session_id
               or (match_owner and entry.get("owner") == session_id)]
    # Seed both passes with the "unknown" jobs, not just the indexed members:
    # a restored unknown rejoins on its fresh record, and everything downstream
    # of it (helpers, continuations, transitively) must already be a candidate.
    # Downstream jobs reached only through the unknown's own stale links are
    # themselves unknown (a scan-time unreadable record is what froze those
    # links), so they are seeded directly; jobs with valid index entries are
    # reached through the link maps built from those entries.
    unknowns = [job_id for job_id, entry in index.items() if entry.get("unknown") is True]
    candidates = reachable([*members, *unknowns], index)
    candidates = reachable(list(candidates), index, follow_continuations=True)

    by_name = {folder.name: folder for folder in folders}
    entries = {}
    for job_id in candidates:
        folder = by_name.get(job_id)
        if folder is None:
            continue
        try:
            jobs.job_dir(job_id)
            status = jobs.load_status(folder, repair=False)
            if not status:
                continue
            spec = _feed_spec(folder)
        except (OSError, ValueError):
            continue
        entries[job_id] = spec, status

    # Re-derive the links from the records just read, restricted to jobs that
    # have one: the same walk the full scan made, over the matched subset only.
    children = defaultdict(list)
    continuations = defaultdict(list)
    members = []
    for job_id, (spec, status) in entries.items():
        parent = spec.get("parent_job")
        if isinstance(parent, str):
            children[parent].append(job_id)
        previous = status.get("continues")
        if isinstance(previous, str):
            continuations[previous].append(job_id)
            continuations[job_id].append(previous)
        if spec.get("host_session_id") == session_id or (match_owner and spec.get("owner_session") == session_id):
            members.append(job_id)

    own = reachable(members, entries)
    matched = reachable(list(own), entries, follow_continuations=True)
    return {job_id: entries[job_id] for job_id in matched}, own


def job_feed(limit: int | None, *, include_finished: bool = False, session_id: str | None = None,
             include_chain_history: bool = False, include_remote: bool = False) -> dict[str, Any]:
    """Read the job feed without recovering jobs or marking any messages seen."""

    now = time.time()
    root = jobs_dir()
    rows = []
    config = load_config()
    folders = sorted((path for path in root.iterdir() if path.is_dir()), reverse=True) if root.is_dir() else []
    selected, own = (_session_jobs(folders, session_id, match_owner=include_remote)
                     if session_id is not None else (None, set()))

    def read_row(job_id: str) -> dict[str, Any] | None:
        try:
            folder = jobs.job_dir(job_id)
            if selected is None:
                status = jobs.load_status(folder, repair=False)
                if not status:
                    return None
            else:
                if job_id not in selected:
                    return None
                spec, status = selected[job_id]
            state = _effective_state(folder.name, status)
            if state not in jobs.ACTIVE_STATES and not include_finished:
                return None
            if selected is None:
                spec = _feed_spec(folder)
            runtime = status.get("runtime") or spec.get("runtime")
            runtime_config = config.runtime(runtime) if runtime in config.runtimes else None
            row = _job_row(folder, status, spec, state, runtime, runtime_config, now)
            if selected is not None and job_id not in own:
                # The pane needs these runs for chain totals. Their spend belongs to another session.
                row["chain_context"] = True
            return row
        except (OSError, ValueError):
            return None

    # The limit caps finished rows only: every active job always appears,
    # however far back it sits. Past the cap, a job gets only a cheap
    # status.json check (no spec or cost-event pass) unless it proves live.
    finished = 0
    for folder in folders:
        job_id = folder.name
        if limit is not None and finished >= limit:
            try:
                if selected is None:
                    probe = jobs.load_status(jobs.job_dir(job_id), repair=False)
                    if not probe:
                        continue
                elif job_id in selected:
                    probe = selected[job_id][1]
                else:
                    continue
            except (OSError, ValueError):
                continue
            if probe.get("state") not in jobs.ACTIVE_STATES:
                continue
            if _effective_state(job_id, probe) not in jobs.ACTIVE_STATES:
                continue
        if (row := read_row(job_id)) is not None:
            rows.append(row)
            if row["state"] not in ("queued", "running", "waiting"):
                finished += 1

    if include_chain_history:
        # Older runs contribute to a recent continuation's card even across the default cutoff.
        seen = {row["job_id"] for row in rows}
        for row in rows:
            previous = row["continues"]
            if previous and previous not in seen:
                seen.add(previous)
                if (ancestor := read_row(previous)) is not None:
                    rows.append(ancestor)
        rows.sort(key=lambda row: row["job_id"], reverse=True)

    continued_by = {}
    for row in rows:  # newest first, like the plain jobs list
        if row["continues"]:
            continued_by.setdefault(row["continues"], row["job_id"])
    plans: dict[tuple, str | None] = {}
    for row in rows:
        row["continued_by"] = continued_by.get(row["job_id"])
        seat = (row["runtime"], row["account"])
        if seat not in plans:
            plans[seat] = paid_by(config.runtimes.get(row["runtime"]), row["account"])
        row["account_plan"] = plans[seat]
    feed = {"generated_at": int(now), "jobs": rows}
    if include_remote:
        observed.add_rows(feed, local_ids={folder.name for folder in folders}, now=now, session=session_id,
                          finished=include_finished, limit=limit)
    return feed


def pane_state(job_id: str, status: dict, state: str) -> tuple[str, str | None]:
    """The pane's state words: running, waiting, queued; done, failed, cancelled with an outcome."""

    if state in jobs.ACTIVE_STATES:
        if messages.open_questions(job_id):
            return "waiting", None
        return ("running" if state == "starting" else state), None
    outcome = status.get("outcome")
    if state == "paused" or outcome == PAUSED:
        return "paused", PAUSED
    state = "cancelled" if outcome == CANCELLED else "done" if outcome == SUCCESS else "failed"
    if outcome not in (CANCELLED, SUCCESS, USAGE_LIMIT):
        outcome = "failed"
    return state, outcome


def _job_row(folder: Path, status: dict, spec: dict, state: str, runtime: str | None,
             config: RuntimeConfig | None, now: float) -> dict[str, Any]:
    job_id = folder.name
    active = state in jobs.ACTIVE_STATES
    state, _collapsed = pane_state(job_id, status, state)
    outcome = status.get("outcome")  # verbatim (X-2); the pane word stays in "state"

    heartbeat = heartbeat_at = None
    events = folder / "events.jsonl"
    account = status.get("account") or status.get("assigned_account") or spec.get("account")
    model = spec.get("model") or (config.default_model if config else None)
    effort = status.get("assigned_effort") or spec.get("effort")
    if runtime == "antigravity" and isinstance(model, str) and (suffix := EFFORT_SUFFIX_RE.search(model)):
        effort = suffix.group()[1:]
    init = object_or_empty(status.get("init"))
    reported_model = clean(init.get("model")) or model
    cost = JobCost(runtime or "", account, reported_model, status, spec, config)
    if active:
        activity = PanelActivity(runtime or "", spec.get("cwd") or "")
        worker = _stream_activity(events, activity, cost)
        if activity.total:
            heartbeat = activity.title(model_name(worker.model or reported_model, runtime or ""))
            try:
                heartbeat_at = int(events.stat().st_mtime)
            except OSError:
                pass
    elif (runtime or "") in COST_EVENTS:
        # Other runtimes have no cost events and JobCost.observe ignores them,
        # so streaming the whole log would only burn IO for a zero result.
        for _, event in event_rows(events, runtime or ""):
            cost.observe(event)
    started_at = status.get("started_at") or status.get("created_at") or spec.get("created")
    updated_at = status.get("updated_at")
    ended_at = now if active else status.get("paused_at") or status.get("finished_at") or updated_at
    elapsed = round(max(0, float(ended_at) - float(started_at)), 1) if started_at and ended_at else None
    previous = status.get("continues")
    row = {
        "job_id": job_id, "runtime": runtime,
        "account": account,
        "model": model, "effort": effort, "access": spec.get("access"),
        "state": state, "title": jobs.job_title(spec, status),
        "cwd": spec.get("cwd") or status.get("cwd"),
        "parent_job": spec.get("parent_job"), "session_id": spec.get("host_session_id"),
        "continues": previous if isinstance(previous, str) else None,
        "started_at": int(started_at) if started_at is not None else None,
        "updated_at": int(updated_at) if updated_at is not None else None,
        "heartbeat": heartbeat, "heartbeat_at": heartbeat_at,
        "outcome": outcome, "duration_seconds": elapsed, "cost": cost.finish(),
    }
    message = next((status[key] for key in ("message", "error", "reason")
                    if isinstance(status.get(key), str) and status[key]), None)
    if message:
        row["message"] = message
    return row


def snapshot(job_id: str, *, tool_calls: int = DEFAULT_TOOL_CALLS, text: bool = True,
             helper_root: str | None = None) -> dict[str, Any]:
    """Everything peek shows, as data. Reads only; see the module docstring."""

    if helper_root is None and (remote := observed.detail(job_id)) is not None:
        return remote
    folder = jobs.job_dir(job_id)
    if not folder.is_dir():
        raise ValueError(f"unknown job: {job_id}")
    spec = _feed_spec(folder)
    status = jobs.load_status(folder, repair=False) or {}
    if not status and not spec:
        raise ValueError(f"unknown job: {job_id}")
    runtime = str(spec.get("runtime") or status.get("runtime") or "")
    # A default in today's config is not evidence of what an earlier job requested.
    model = spec.get("model") or status.get("requested_model")
    live = _liveness(job_id, status)
    chain = _chain(job_id, helper_root, status)

    log = ToolLog(runtime, str(spec.get("cwd") or ""))
    init = object_or_empty(status.get("init"))
    models = ran_model.ModelReport(model, ran_model.model_id(status.get("worker_model", init.get("model"))),
                                   status.get("mismatched_model"))
    _, last_text = _read_activity(folder / "events.jsonl", log, models=models)
    if "worker_model" in status and len(status.get("attempts") or []) > 1:
        # A retry may not have reported anything yet. Don't reuse the previous attempt's ID.
        models.worker = status["worker_model"]
    started = status.get("started_at") or status.get("created_at") or spec.get("created")
    end = (status.get("paused_at") or status.get("finished_at")) if live["state"] not in jobs.ACTIVE_STATES else None
    count = max(1, min(MAX_TOOL_CALLS, int(tool_calls or DEFAULT_TOOL_CALLS)))
    name = model_name(models.worker or model, runtime)
    data: dict[str, Any] = {
        "job_id": job_id,
        "runtime": runtime,
        "model": model,
        **models.fields(),
        "effort": status.get("assigned_effort") or spec.get("effort"),
        "access": spec.get("access"),
        "account": status.get("account") or status.get("assigned_account") or spec.get("account"),
        "cwd": spec.get("cwd") or status.get("cwd"),
        **live,
        "outcome": status.get("outcome"),
        "message": status.get("message"),
        "elapsed_seconds": round(float((end or time.time()) - float(started)), 1) if started else None,
        "verdict": verdict(job_id, live, status, chain),
        "steps": log.total,
        "now": log.title(name) if live["running"] and log.total else None,
        "tool_calls": [{key: step[key] for key in ("tool", "summary", "status", "result", "error") if step.get(key)}
                       for step in log.log[-count:]],
        "files_edited": log.files[:MAX_FILES],
        "auto_continue_turns": status.get("auto_continue_turns") if type(status.get("auto_continue_turns")) is int else 0,
        "auto_continue_helpers": [item for item in status.get("auto_continue_helpers") or []
                                  if isinstance(item, dict)] if isinstance(status.get("auto_continue_helpers"), list) else [],
        "active_helpers": _active_helpers(status) if isinstance(status.get("auto_continue_helpers"), list) else [],
        "open_questions": [{"id": item.get("id"), "text": item.get("text")} for item in messages.open_questions(job_id)],
        "paths": {"job": str(folder), "events": str(folder / "events.jsonl")},
    }
    if data["model_check"] == "mismatch":
        data["verdict"] = (f"Cancel it with csa cancel {job_id}." if live["running"] else
                           "This job has stopped. Don't use its result.")
    if status.get("effort_note"):
        data["effort_note"] = status["effort_note"]
    if live["state"] == "queued" and status.get("message"):
        data["queued"] = status["message"]
    if len(log.files) > MAX_FILES:
        data["files_edited_more"] = len(log.files) - MAX_FILES
    if chain:
        data["chain"] = chain
    if status.get("damaged"):
        data["damaged"] = "status.json can't be parsed (an unclean shutdown); csa rebuilds it on the next status read"
    notes = [item for item in messages.outbox(job_id) if item.get("kind") != "question"]
    if notes:
        data["notes"] = len(notes)
    if text:
        if last_text.strip():
            data["last_message"] = last_text if len(last_text) <= MESSAGE_CHARS else last_text[: MESSAGE_CHARS - 3] + "..."
        if notes:
            data["last_note"] = short(notes[-1].get("text"), MESSAGE_CHARS)
    if (folder / "result.md").exists():
        data["paths"]["result"] = str(folder / "result.md")
    return data


def render(data: dict[str, Any]) -> str:
    """The snapshot as a few plain lines for `csa peek`."""

    if data.get("read_only"):
        return f"{data['job_id']} · {data['runtime']} · {data['model']} · {data['state']} (read-only)\n{data['message']}"
    runtime = RUNTIME_LABELS.get(data["runtime"], data["runtime"])
    model = "reported " + data["worker_model"] if data.get("worker_model") else (
        "requested " + (data.get("model") or "default model"))
    if data.get("model_check") == "unverified":
        model += " (unverified)"
    head = [f"Job {data['job_id']}", runtime, model + (f" (effort {data['effort']})" if data.get("effort") else "")]
    if data.get("account"):
        head.append(account_text(data["runtime"], data["account"]))
    if data.get("access"):
        head.append(f"access {data['access']}")
    lines = [" · ".join(head)]
    state = data["state"] + (f" · {data['outcome']}" if data.get("outcome") and data["state"] in ("done", "paused") else "")
    if data.get("elapsed_seconds") is not None:
        state += f" · {duration(data['elapsed_seconds'])}"
    for key in ("runner", "worker"):
        process = data.get(key)
        if process:
            state += f" · {key} {process['pid']} {'alive' if process['alive'] else 'gone'}"
    lines.append("State: " + state)
    if wrong := ran_model.problem(data.get("model"), data.get("mismatched_model") or data.get("worker_model"),
                                  stopped=not data.get("running")):
        lines.append(wrong + ".")
    if data.get("effort_note"):
        lines.append("Note: " + data["effort_note"])
    if data.get("damaged"):
        lines.append("Damaged: " + data["damaged"])
    if data.get("message") and data["state"] != "running":
        lines.append("Message: " + first_line(data["message"], 300))
    lines.append(data["verdict"])
    if data.get("queued"):
        lines.append("Queued: " + first_line(data["queued"], 300))
    if data.get("auto_continue_turns"):
        helpers = data.get("active_helpers") or []
        listing = ", ".join(f"{item['job_id']} ({item['state']})" for item in helpers)
        lines.append(f"Auto-continued {plural(data['auto_continue_turns'], 'time')}"
                     + (f" for helper(s) still running: {listing}" if listing else ""))
    if data.get("now"):
        lines.append(f"Now: {data['now']} ({plural(data['steps'], 'step')} so far)")
    elif data.get("steps"):
        lines.append(plural(data["steps"], "step") + " in all")
    if data["tool_calls"]:
        lines.append(f"Last {plural(len(data['tool_calls']), 'tool call')}:")
        for call in data["tool_calls"]:
            line = "  " + call.get("tool", "tool") + (f" · {call['summary']}" if call.get("summary") else "")
            if call.get("status"):
                line += f" ({call['status']})"
            if call.get("result"):
                line += f" -> {call['result']}"
            lines.append(line)
    if data["files_edited"]:
        more = f" and {data['files_edited_more']} more" if data.get("files_edited_more") else ""
        lines.append("Files edited: " + ", ".join(data["files_edited"]) + more)
    for question in data["open_questions"]:
        lines.append(f"Open question [{question['id']}]: {short(question['text'], 600)}")
        lines.append(f"  Answer: csa message {data['job_id']} --reply-to {question['id']} --watch \"<answer>\"")
    if data.get("last_note"):
        lines.append("Last note for you: " + data["last_note"])
    if data.get("last_message"):
        lines.append("Last message:")
        lines += ["  " + line for line in data["last_message"].splitlines()]
    chain = data.get("chain") or {}
    if chain.get("continues"):
        lines.append(f"Continues: {chain['continues']}")
    if chain.get("latest"):
        latest = chain["latest"]
        lines.append(f"Continued by: {latest['job_id']} ({latest['state']}{', running' if latest['running'] else ''})")
    paths = data["paths"]
    lines.append("Event log: " + paths["events"] + (f" · result: {paths['result']}" if paths.get("result") else ""))
    return "\n".join(lines)


def peek(job_id: str, *, tool_calls: int = DEFAULT_TOOL_CALLS, text: bool = True) -> str:
    return render(snapshot(job_id, tool_calls=tool_calls, text=text))

