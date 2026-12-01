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

import time
from typing import Any

from cli_subagents import jobs, messages
from cli_subagents.config import load_config
from cli_subagents.follow import (
    RUNTIME_LABELS, Activity, decode, describer_for, duration, first_line, model_name, plural, read_lines, said,
    short,
)
from cli_subagents.fsutil import read_json, recorded_process_alive
from cli_subagents.identity import WorkerRecord, clean
from cli_subagents.limits import STALE_RUNNER_SECONDS

DEFAULT_TOOL_CALLS = 8
MAX_TOOL_CALLS = 50
MESSAGE_CHARS = 1500
RESULT_CHARS = 160
MAX_FILES = 30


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


def _chain(job_id: str) -> dict[str, Any]:
    """The continuation chain around a job, read without touching any status."""

    chain: dict[str, Any] = {}
    status = jobs.load_status(jobs.job_dir(job_id), repair=False) or {}
    if status.get("continues"):
        chain["continues"] = status["continues"]
    current, seen = job_id, {job_id}
    while True:
        try:
            nxt = (read_json(jobs.job_dir(current) / "continued-by.json", {}) or {}).get("job_id")
            if not isinstance(nxt, str) or not nxt or nxt in seen or not jobs.job_dir(nxt).is_dir():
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
    outcome = status.get("outcome")
    if live["state"] == "lost" or (outcome and outcome != "success"):
        return (f"Stopped ({outcome or 'lost'}): continue it with csa message {job_id} --watch \"<follow-up>\"; "
                "it keeps its conversation. Never start a new job for the same work.")
    if outcome == "success":
        return f"Finished: read the result with csa result {job_id}; csa message {job_id} --watch continues it."
    return f"State {live['state']}."


def snapshot(job_id: str, *, tool_calls: int = DEFAULT_TOOL_CALLS, text: bool = True) -> dict[str, Any]:
    """Everything peek shows, as data. Reads only; see the module docstring."""

    folder = jobs.job_dir(job_id)
    if not folder.is_dir():
        raise ValueError(f"unknown job: {job_id}")
    spec = read_json(folder / "spec.json", {})
    spec = spec if isinstance(spec, dict) else {}
    status = jobs.load_status(folder, repair=False) or {}
    if not status and not spec:
        raise ValueError(f"unknown job: {job_id}")
    runtime = str(spec.get("runtime") or status.get("runtime") or "")
    model = spec.get("model")
    if not model:
        try:
            model = load_config().runtime(runtime).default_model
        except Exception:
            model = None
    live = _liveness(job_id, status)
    chain = _chain(job_id)

    log = ToolLog(runtime, str(spec.get("cwd") or ""))
    describer = describer_for(runtime)
    record = WorkerRecord(runtime)
    last_text = ""
    lines_read, _ = read_lines(folder / "events.jsonl", 0, final=True)
    for offset, raw in lines_read:
        event = decode(raw)
        if event is None:
            continue
        try:
            record.observe(event)
            output = describer.describe(event, offset)
        except Exception:
            continue
        log.observe(event, output)
        texts, _ = said(output)
        if texts:
            last_text = texts[-1]
    texts, _ = said(describer.flush())
    if texts:
        last_text = texts[-1]

    init = status.get("init") if isinstance(status.get("init"), dict) else {}
    started = status.get("started_at") or status.get("created_at") or spec.get("created")
    end = status.get("finished_at") if live["state"] not in jobs.ACTIVE_STATES else None
    count = max(1, min(MAX_TOOL_CALLS, int(tool_calls or DEFAULT_TOOL_CALLS)))
    name = model_name(record.model or clean(init.get("model")) or model, runtime)
    data: dict[str, Any] = {
        "job_id": job_id,
        "runtime": runtime,
        "model": model,
        "worker_model": record.model or clean(init.get("model")),
        "effort": spec.get("effort"),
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
        "open_questions": [{"id": item.get("id"), "text": item.get("text")} for item in messages.open_questions(job_id)],
        "paths": {"job": str(folder), "events": str(folder / "events.jsonl")},
    }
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

    runtime = RUNTIME_LABELS.get(data["runtime"], data["runtime"])
    model = data.get("worker_model") or data.get("model") or "default model"
    head = [f"Job {data['job_id']}", runtime, model + (f" (effort {data['effort']})" if data.get("effort") else "")]
    if data.get("account"):
        head.append(f"account {data['account']}")
    if data.get("access"):
        head.append(f"access {data['access']}")
    lines = [" · ".join(head)]
    state = data["state"] + (f" · {data['outcome']}" if data.get("outcome") and data["state"] == "done" else "")
    if data.get("elapsed_seconds") is not None:
        state += f" · {duration(data['elapsed_seconds'])}"
    for key in ("runner", "worker"):
        process = data.get(key)
        if process:
            state += f" · {key} {process['pid']} {'alive' if process['alive'] else 'gone'}"
    lines.append("State: " + state)
    if data.get("damaged"):
        lines.append("Damaged: " + data["damaged"])
    if data.get("message") and data["state"] != "running":
        lines.append("Message: " + first_line(data["message"], 300))
    lines.append(data["verdict"])
    if data.get("queued"):
        lines.append("Queued: " + first_line(data["queued"], 300))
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

