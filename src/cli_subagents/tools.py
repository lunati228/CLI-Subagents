"""Tool definitions and handlers shared by the MCP server and the CLI."""

from __future__ import annotations

import copy
import importlib
import os
import re
import threading
import time
import types
from typing import Any

from cli_subagents.constants import OVERRIDES
from cli_subagents.launch_options import ACCESS_LEVELS, require_local_execution
from cli_subagents.errors import ToolError  # noqa: F401  (re-exported)


def get_runtime(*args: Any, **kwargs: Any):
    from cli_subagents.runtimes import get_runtime as _get_runtime

    return _get_runtime(*args, **kwargs)


def offered_runtimes(*args: Any, **kwargs: Any):
    from cli_subagents.runtimes import offered_runtimes as _offered_runtimes

    return _offered_runtimes(*args, **kwargs)


class _LazyModule(types.ModuleType):
    """A real module object that imports its target on first attribute access.

    Importing this file (the MCP server's cold start) must not pay for the
    heavy modules below; each loads the first time a tool actually uses it.
    Being a ModuleType keeps isinstance, deepcopy (modules are atomic) and
    pickle (by __name__, resolving to the loaded module) working; identity
    with sys.modules[name] is the one thing a proxy cannot give.
    """

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.__dict__["_loaded"] = None

    def __getattr__(self, item: str):
        loaded = self.__dict__.get("_loaded")
        if loaded is None:
            loaded = importlib.import_module(self.__name__)
            self.__dict__["_loaded"] = loaded
        return getattr(loaded, item)

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self

    def __reduce__(self):
        return (importlib.import_module, (self.__name__,))


def __getattr__(name: str):
    # PEP 562: keep the old tools.RUNTIMES export lazy.
    if name == "RUNTIMES":
        from cli_subagents.runtimes import AVAILABLE

        return AVAILABLE
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


accounts = _LazyModule("cli_subagents.accounts")
jobs = _LazyModule("cli_subagents.jobs")
limits = _LazyModule("cli_subagents.limits")
messages = _LazyModule("cli_subagents.messages")
pins = _LazyModule("cli_subagents.pins")
plans = _LazyModule("cli_subagents.plans")
quota = _LazyModule("cli_subagents.quota")
ran_model = _LazyModule("cli_subagents.ran_model")
spend = _LazyModule("cli_subagents.spend")
usage_view = _LazyModule("cli_subagents.usage_view")


def load_config(*args: Any, **kwargs: Any):
    from cli_subagents.config import load_config as _load_config

    return _load_config(*args, **kwargs)


def detect_host(*args: Any, **kwargs: Any):
    from cli_subagents.hosts import detect_host as _detect_host

    return _detect_host(*args, **kwargs)

MAX_WAIT_SECONDS = 600
MAX_LONG_WAIT_SECONDS = 3600
# Codex ends an MCP tool call after its tool timeout (300 s in its source, 60 s in
# its docs), so a Codex host never blocks longer than this.
CODEX_MAX_WAIT_SECONDS = 240
MAX_RESULT_CHARS = 80000
PING_SECONDS = 15
WAIT_PING_SECONDS = 3


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


JOB_ID = {"type": "string", "description": "Job ID returned by subagent_start."}
WAIT = {
    "type": "integer",
    "minimum": 0,
    "maximum": MAX_WAIT_SECONDS,
    "description": "Wait up to this many seconds for the job to finish before returning.",
}
ON_START = ("Never set it on your own judgment: only when the user asked for it in this conversation, or confirmed after you "
            "warned them and told them how much of the 5-hour window is left.")
ON_CONTINUE = ("Only when continuing a stopped job; replaces the original job's. Same rules as on subagent_start; "
               "never on your own judgment.")


def _overrides(when: str) -> dict[str, Any]:
    return {name: {"type": "string", "minLength": 1, "pattern": "\\S",
                   "description": f"The user's own words {lifts}. Lifts no other limit. {when}"}
            for name, lifts in OVERRIDES.items()}


PIN = {"type": "string", "description": "Only when a refusal names it: the id of the user's account pin for this session."}


def _words(arguments: dict[str, Any]) -> dict[str, Any]:
    return {name: arguments[name] for name in OVERRIDES if arguments.get(name) is not None}


DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "subagent_start",
        "description": (
            "Start a background subagent in an installed agent CLI, with your shared MCP servers, plugins, skills and settings. "
            "From a main session, use the host's native subagent tool for work on your current account. "
            "CLI Subagents workers use subagent_start to start their helpers. "
            "Returns a job_id at once (or the result, if it finishes within wait_seconds). "
            "Give it a complete, self-contained task: goal, scope, files, and how to check the result. "
            "csa enforces the account limits itself: if a start is refused, follow the suggestion in the message. "
            "In Claude Code, the cli-subagents skill explains how to start and watch these jobs from Bash."
        ),
        "inputSchema": _schema(
            {
                "prompt": {"type": "string", "description": "The full task for the subagent."},
                "cwd": {"type": "string", "description": "Absolute path of the project folder to work in."},
                "runtime": {"type": "string", "default": "claude"},
                "account": {"type": "string", "description": "Run on this account only. Omit to let the pool pick."},
                "model": {"type": "string", "description": "Model alias or ID, e.g. 'sonnet', 'opus', 'haiku'."},
                "effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", "max"]},
                "strict_pins": {"type": "boolean", "description": "Set true for explicit user choices. Keep a "
                                "named account, model and effort through retries and continuations. Refuse downgrades."},
                "allow_same_account": {
                    "type": "string", "minLength": 1, "pattern": "\\S",
                    "description": "No longer starts anything: a seat signed in to the calling session's own "
                    "account is always refused, because it is not a separate seat. Accepted for older callers.",
                },
                **_overrides(ON_START),
                "access": {
                    "type": "string",
                    "description": "Default: edit for a new job, previous access on resume. read: no edits (read-only tools and commands only). edit: edits with the CLI's own safety checks (auto mode). full: skip all permission checks; only when the user asked for it.",
                },
                "max_turns": {"type": "integer", "minimum": 1},
                "timeout_seconds": {"type": "integer", "minimum": 30, "maximum": 21600, "default": 1800},
                "add_dirs": {"type": "array", "items": {"type": "string"}, "description": "Extra absolute folders the subagent may use."},
                "read_first": {"type": "array", "items": {"type": "string"},
                               "description": "Required project Markdown files relative to cwd. Retained on resume."},
                "pin": PIN,
                "resume_job": {"type": "string", "description": "Continue the session of an earlier job. With account, the continuation can move to another account keeping the conversation where the runtime supports it (Claude/Antigravity)."},
                "wait_seconds": WAIT,
            },
            ["prompt", "cwd"],
        ),
    },
    {
        "name": "subagent_wait",
        "description": (
            "Wait until a job finishes, reports a wrong model, or sends a message or question, then "
            "return what happened. In Claude Code a long wait moves to the background on its own and you "
            "get a notification when it returns, so call this after starting jobs instead of polling."
        ),
        "inputSchema": _schema(
            {
                "job_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": MAX_LONG_WAIT_SECONDS, "default": 1800},
            },
            ["job_ids"],
        ),
    },
    {
        "name": "subagent_message",
        "description": (
            "Send a message to a subagent. While it runs: a follow-up or an answer to its question "
            "(set reply_to to the question's id). After it stopped for any reason (finished, usage limit, cancel, "
            "timeout, error, or lost when the PC or its runner died): continues the same worker conversation as a "
            "new job and returns that job. Use a fresh worker instead when local rules require one. "
            "A continuation keeps the original job's overrides and waits for a free slot when a cap is full. "
            "To switch the job's access, folder, extra folders or account, pass access, cwd, add_dirs or account: a stopped job "
            "continues with the new values; a running job first pauses (its worker stops, its conversation is kept), "
            "then continues with them. The worker is told what changed."
        ),
        "inputSchema": _schema(
            {
                "job_id": JOB_ID,
                "text": {"type": "string"},
                "reply_to": {"type": "string", "description": "Id of the question you are answering."},
                "pin": PIN,
                **_overrides(ON_CONTINUE),
                "access": {
                    "type": "string",
                    "description": "Continue with this access instead of the job's own (up or down). Same rules as "
                    "on subagent_start: full only when the user asked for it; a helper never above its parent.",
                },
                "cwd": {"type": "string", "description": "Continue in this absolute project folder instead "
                        "(Claude Code and Codex jobs only)."},
                "add_dirs": {"type": "array", "items": {"type": "string"},
                             "description": "Replace the job's extra absolute folders; [] drops them all."},
                "account": {"type": "string", "description": "Continue on this account instead of the job's own, "
                            "keeping the conversation where the runtime supports moving it (Claude/Antigravity). "
                            "Naming the current account still counts as a change: a running job is paused first."},
            },
            ["job_id", "text"],
        ),
    },
    {
        "name": "subagent_status",
        "description": (
            "State and progress, requested_model, worker.model when reported, and model_check (match, mismatch "
            "or unverified). Check effort_check separately when effort matters. Also hands you the job's new messages "
            "once. Use wait_seconds instead "
            "of polling in a tight loop. For a closer look that changes nothing, use subagent_peek."
        ),
        "inputSchema": _schema({"job_id": JOB_ID, "wait_seconds": WAIT}, ["job_id"]),
    },
    {
        "name": "subagent_peek",
        "description": (
            "Read-only look at a job: state, whether its runner and worker processes still run (and the newest job "
            "of its continuation chain), model, account, elapsed time, current step, the last tool calls with short "
            "results, files it edited, open questions, its last message and the path of its full event log. It never "
            "disturbs the job: no inbox writes, nothing marked delivered or claimed, no locks. Peek before you "
            "resume a stopped job: a job that still runs is watched or messaged, never resumed."
        ),
        "inputSchema": _schema({
            "job_id": JOB_ID,
            "tool_calls": {"type": "integer", "minimum": 1, "maximum": 50, "default": 8,
                           "description": "How many recent tool calls to include."},
            "include_text": {"type": "boolean", "default": True,
                             "description": "false leaves out the worker's own words (its last message and notes)."},
        }, ["job_id"]),
    },
    {
        "name": "subagent_result",
        "description": "Final answer, outcome, account, session and cost of a finished job.",
        "inputSchema": _schema(
            {"job_id": JOB_ID, "max_chars": {"type": "integer", "minimum": 500, "maximum": MAX_RESULT_CHARS, "default": 20000}},
            ["job_id"],
        ),
    },
    {
        "name": "subagent_cancel",
        "description": "Stop a running job and every process it started. A paused job can also be cancelled this way.",
        "inputSchema": _schema({"job_id": JOB_ID}, ["job_id"]),
    },
    {
        "name": "subagent_pause",
        "description": (
            "Pause a running job: stop its worker but keep its conversation. The job stops counting against "
            "the limits. Resume it later with subagent_resume, which continues the same conversation as a new job."
        ),
        "inputSchema": _schema({"job_id": JOB_ID}, ["job_id"]),
    },
    {
        "name": "subagent_resume",
        "description": (
            "Resume a stopped job (paused, cancelled, or stopped for a usage limit, timeout or error): continue "
            "its conversation as a new job and return that job. With account, the continuation can move to another "
            "account keeping the conversation where the runtime supports it (Claude/Antigravity). "
            "A job that still runs is refused; watch or message those instead."
        ),
        "inputSchema": _schema({
            "job_id": JOB_ID,
            "text": {"type": "string", "description": "Optional follow-up for the resumed worker."},
            "pin": PIN,
            "account": {"type": "string", "description": "Continue on this account instead of the job's own, "
                        "keeping the conversation where the runtime supports moving it (Claude/Antigravity)."},
            **_overrides(ON_CONTINUE),
        }, ["job_id"]),
    },
    {
        "name": "subagent_list",
        "description": (
            "Your own recent jobs, newest first: the jobs this session started and their helpers (a worker sees "
            "its own helpers). Each has its task, whether it can be continued (resumable), and the continuation "
            "chain (continues, continued_by). To pick up a stopped job, continue the newest job of its chain with "
            "subagent_message. resumable_only lists only stopped jobs nobody continued yet. all_sessions lists "
            "every session's jobs; you rarely need it."
        ),
        "inputSchema": _schema({
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            "resumable_only": {"type": "boolean", "default": False},
            "all_sessions": {"type": "boolean", "default": False},
        }, []),
    },
    {
        "name": "subagent_accounts",
        "description": "Installed runtimes, their accounts, login state, last known usage and cooldowns. Makes no model calls.",
        "inputSchema": _schema({"runtime": {"type": "string"}}, []),
    },
]


WORKER_DEFINITIONS = [
    {
        "name": "message_parent",
        "description": "Send a short progress note or an early finding to the main session that started you. It doesn't wait for a reply.",
        "inputSchema": _schema({"text": {"type": "string"}}, ["text"]),
    },
    {
        "name": "ask_parent",
        "description": (
            "Ask the main session a question and wait for the answer. Only for decisions you can't make "
            "from the task and the files; otherwise keep working."
        ),
        "inputSchema": _schema(
            {"question": {"type": "string"}, "timeout_seconds": {"type": "integer", "minimum": 10, "maximum": 1800, "default": 600}},
            ["question"],
        ),
    },
    {
        "name": "check_parent_messages",
        "description": "Read follow-up instructions the main session sent while you were working. Check between major steps.",
        "inputSchema": _schema({}, []),
    },
]


def definitions(worker_job: str | None = None, *, neutral: bool = False) -> list[dict[str, Any]]:
    if worker_job:
        return WORKER_DEFINITIONS
    result = copy.deepcopy(DEFINITIONS)
    offered = list(offered_runtimes())
    for definition in result:
        properties = definition["inputSchema"]["properties"]
        runtime = properties.get("runtime")
        if runtime:
            runtime["enum"] = offered
        access = properties.get("access")
        if access and "enum" not in access:
            access["enum"] = list(ACCESS_LEVELS)
        if neutral:
            # A worker has no use for advice on starting jobs from Claude Code's Bash tool.
            definition["description"] = _CLAUDE_CODE_ADVICE.sub("", definition["description"]).strip()
    return neutralize(result) if neutral else result


# Workers that must not see the product name (Antigravity's) get the job tools from a server
# started with --neutral: its descriptions, errors and results pass through neutralize().
# Command hints become the matching tool; the name itself becomes a plain description. Paths
# and identifiers (a folder named CLI-Subagents, cli_subagents.jobs) are left alone.
_COMMAND_TOOLS = {
    "watch": "subagent_wait", "wait": "subagent_wait", "follow": "subagent_wait", "peek": "subagent_peek",
    "message": "subagent_message", "result": "subagent_result", "cancel": "subagent_cancel",
    "pause": "subagent_pause", "resume": "subagent_resume",
    "status": "subagent_status", "run": "subagent_start", "start": "subagent_start", "jobs": "subagent_list",
    "accounts": "subagent_accounts",
}
_CLAUDE_CODE_ADVICE = re.compile(r"\s*In Claude Code\b[^.]*\.")
_QUOTED_COMMAND = re.compile(r"`csa (\w+)[^`]*`")
_BARE_COMMAND = re.compile(r"(?<![\w\\/.-])csa (" + "|".join(_COMMAND_TOOLS) + r")\b")
_EDGE_BEFORE, _EDGE_AFTER = r"(?<![\w\\/.-])", r"(?![\w\\/-]|\.\w)"
_NAME = re.compile(
    r"\[csa\]|(?:\b(?:an?|the) )?" + _EDGE_BEFORE + r"(?:CLI[ -]Subagents|csa)('s?)?" + _EDGE_AFTER, re.IGNORECASE
)


def _plain_name(match: re.Match[str]) -> str:
    if match.group(0) == "[csa]":
        return "[note]"
    word = "the subagent service" + ("'s" if match.group(1) else "")
    before = match.string[:match.start()].rstrip(" ")
    return word[0].upper() + word[1:] if not before or before[-1] in ".:!?\n" else word


_SHELL_FLAG = re.compile(r"(\bsubagent_\w+(?: \d{8}-\d{6}-[0-9a-f]{6})?) --watch\b")
# "`csa message J`, or subagent_message" names the same tool twice once the command is replaced.
_TWICE = re.compile(r"\b(subagent_\w+)(?: in the background)?(?:,? or |, )\1\b")


def neutral_text(text: str) -> str:
    text = _QUOTED_COMMAND.sub(lambda match: _COMMAND_TOOLS.get(match.group(1), "the subagent tools"), text)
    text = _BARE_COMMAND.sub(lambda match: _COMMAND_TOOLS[match.group(1)], text)
    text = _TWICE.sub(r"\1", _SHELL_FLAG.sub(r"\1", text))
    return _NAME.sub(_plain_name, text)


def neutralize(value: Any) -> Any:
    """`value` with the product name taken out of every string in it (keys stay as they are)."""

    if isinstance(value, str):
        return neutral_text(value)
    if isinstance(value, dict):
        return {key: neutralize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [neutralize(item) for item in value]
    return value


_startup_lock = threading.Lock()
_startup_thread: threading.Thread | None = None


def _cleanup_old_jobs() -> None:
    try:
        jobs.clean_old_jobs(load_config().job_retention_days)
    except Exception:
        pass


def startup() -> threading.Thread:
    """Run the retention cleanup on a daemon thread, never on the caller's path.

    The MCP server calls this before serving; scanning every job there delayed
    the first response. The cleanup is idempotent, so if the process exits
    before the thread runs, the next startup simply does it then.
    """

    global _startup_thread
    with _startup_lock:
        if _startup_thread is not None and _startup_thread.is_alive():
            return _startup_thread
        _startup_thread = threading.Thread(target=_cleanup_old_jobs, daemon=True,
                                           name="csa-startup-cleanup")
        _startup_thread.start()
        return _startup_thread


def summarize(status: dict[str, Any], *, helper_root: str | None = None) -> dict[str, Any]:
    """The parts of a job status a host needs, without internal noise."""

    keys = (
        "job_id", "runtime", "state", "outcome", "message", "account", "session_id",
        "cwd", "progress", "cost_usd", "cost_note", "warnings", *OVERRIDES, "continues",
        "requested_model", "mismatched_model", "strict_pins", "requested_effort", "worker_effort", "effort_check",
    )
    summary = {key: status.get(key) for key in keys if status.get(key) not in (None, [], {})}
    if "continues" in summary and not jobs.job_visible(summary["continues"], helper_root):
        del summary["continues"]
    if status.get("model_check") == "mismatch":
        summary["note"] = "Wrong model. Don't use this result. Tell your user."
    elif hint := resume_hint(status):
        summary["resume"] = hint
    notes = [*(status.get("warnings") or []), *(status.get("limit_notes") or [])]
    if status.get("effort_note") and not status.get("attempts"):  # the runner's warnings have it from then on
        notes.append(status["effort_note"])
    if notes:
        summary["warnings"] = notes
    init = status.get("init") or {}
    model = ran_model.model_id(status.get("worker_model", init.get("model")))
    summary["model_check"] = status.get("model_check", "unverified")
    if init or model:
        summary["worker"] = {
            "model": model,
            "permission_mode": init.get("permission_mode"),
            "mcp_servers": len(init.get("mcp_servers") or []),
            "plugins": len(init.get("plugins") or []),
            "skills": len(init.get("skills") or []),
        }
    attempts = status.get("attempts") or []
    if len(attempts) > 1:
        summary["attempts"] = [
            {key: attempt.get(key) for key in ("account", "outcome", "message")} for attempt in attempts
        ]
    started = status.get("started_at") or status.get("created_at")
    if started:
        end = status.get("finished_at") or time.time()
        summary["elapsed_seconds"] = round(float(end) - float(started), 1)
    job_id = status.get("job_id")
    if job_id:
        new = messages.take_for_host(job_id)
        if new:
            summary["messages"] = [{key: item.get(key) for key in ("id", "kind", "text")} for item in new]
        questions = messages.open_questions(job_id)
        if questions:
            summary["open_questions"] = [{"id": item["id"], "text": item["text"]} for item in questions]
    return summary


def _is_codex(client: str | None) -> bool:
    """Hosts whose MCP calls time out after a few minutes (Codex, Antigravity)."""

    return detect_host(client, {}) in ("codex", "antigravity")


def _wait(arguments: dict[str, Any], client: str | None = None) -> float:
    limit = CODEX_MAX_WAIT_SECONDS if _is_codex(client) else MAX_WAIT_SECONDS
    return float(min(limit, max(0, int(arguments.get("wait_seconds") or 0))))


def _was_cancelled(cancelled) -> bool:
    return bool(cancelled and cancelled())


def call(name: str, arguments: dict[str, Any], progress=None, worker_job: str | None = None,
         client: str | None = None, *, helper_root: str | None = None, cancelled=None) -> Any:
    try:
        if worker_job:
            return _call_worker(worker_job, name, arguments, progress, cancelled=cancelled)
        return _call(name, arguments, progress, client, helper_root=helper_root, cancelled=cancelled)
    except ToolError:
        raise
    except (ValueError, RuntimeError, TimeoutError, OSError) as exc:
        raise ToolError(str(exc)) from exc
    except Exception as exc:  # bad argument types and the like
        raise ToolError(f"{type(exc).__name__}: {exc}") from exc


def _ping(progress, count: int, message: str) -> None:
    if progress:
        try:
            progress(count, message)
        except Exception:
            pass


def progress_message(job_ids: list[str]) -> str:
    """One line per job for a progress ping: state, last tool and the start of its last text."""

    lines = []
    for job_id in job_ids:
        try:
            status = jobs.read_status(job_id)
        except ValueError:
            continue
        progress = status.get("progress") or {}
        parts = [str(status.get("state") or "?")]
        if status.get("account"):
            parts.append(f"on {status['account']}")
        if progress.get("tool_uses"):
            parts.append(f"{progress['tool_uses']} tool calls")
        if progress.get("last_tool"):
            parts.append(f"last tool {progress['last_tool']}")
        text = " ".join(str(progress.get("last_text") or "").split())
        if text:
            parts.append(f'"{text[:120]}{"..." if len(text) > 120 else ""}"')
        lines.append(f"{job_id}: " + ", ".join(parts))
    return "\n".join(lines) or f"waiting for {len(job_ids)} subagent job(s)"


WAIT_ANY_POLL_SECONDS = 1.0
WAIT_ANY_MAX_POLL_SECONDS = 2.0


def wait_any(job_ids: list[str], timeout: float, progress=None, *,
             helper_root: str | None = None, cancelled=None) -> dict[str, Any]:
    """Block until a job finishes or sends a message; report every job's state.

    The poll backs off (1s, then 2s) while nothing changes and drops back to 1s
    on any change (a status field other than `updated_at`, or new host messages),
    so a finish is still seen within WAIT_ANY_MAX_POLL_SECONDS and the sleep
    never overshoots the deadline.
    """

    ids = [str(job_id) for job_id in job_ids if job_id]
    if not ids:
        raise ToolError("job_ids is empty")
    for job_id in ids:
        jobs.require_visible_job(job_id, helper_root)
    for job_id in ids:
        jobs.read_status(job_id)  # fail fast on unknown ids
    deadline = time.monotonic() + max(1.0, float(timeout))
    pings = 0
    last_ping = float("-inf")  # the first ping goes out right away
    was_cancelled = False
    delay = WAIT_ANY_POLL_SECONDS
    previous: tuple[Any, ...] | None = None
    while True:
        if _was_cancelled(cancelled):
            was_cancelled = True
            break
        statuses = {job_id: jobs.read_status(job_id) for job_id in ids}
        done = [job_id for job_id in ids if statuses[job_id].get("state") in ("done", "paused")]
        # Wake once per job independently of the CLI watcher's own notification.
        wrong = {job_id for job_id in ids if statuses[job_id].get("model_check") == "mismatch"
                 and job_id not in done and not (jobs.job_dir(job_id) / "wrong-model-wait-shown").exists()}
        talking = [job_id for job_id in ids if job_id in wrong or messages.has_new_for_host(job_id)]
        if done or talking or time.monotonic() >= deadline:
            break
        signature = (
            tuple(
                (job_id, repr(sorted(
                    ((key, value) for key, value in statuses[job_id].items() if key != "updated_at"),
                    key=lambda item: item[0],
                )))
                for job_id in ids
            ),
            tuple(talking),
        )
        if previous is not None:
            delay = WAIT_ANY_POLL_SECONDS if signature != previous else min(
                delay * 2, WAIT_ANY_MAX_POLL_SECONDS)
        previous = signature
        if time.monotonic() - last_ping >= WAIT_PING_SECONDS:
            pings += 1
            last_ping = time.monotonic()
            _ping(progress, pings, progress_message(ids))
        time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
    if was_cancelled or _was_cancelled(cancelled):
        # The client gave up: claim nothing and take no messages for it, so the
        # finished result's delivery stays pending instead of silently consumed.
        return {"finished": [], "updates": [], "still_running": list(ids),
                "note": "The request was cancelled before its result was delivered."}
    report: dict[str, Any] = {"finished": [], "updates": [], "still_running": []}
    for job_id in ids:
        if job_id in done:
            extra = {"cancelled": cancelled} if cancelled is not None else {}
            report["finished"].append(_result(job_id, 20000, helper_root=helper_root, **extra))
        elif job_id in talking:
            report["updates"].append(summarize(jobs.read_status(job_id), helper_root=helper_root))
            if job_id in wrong:
                try:
                    (jobs.job_dir(job_id) / "wrong-model-wait-shown").touch(exist_ok=False)
                except OSError:
                    pass  # a warning may repeat if the folder became unwritable
        else:
            report["still_running"].append(job_id)
    if not done and not talking:
        report["note"] = "Nothing finished before the timeout; call subagent_wait again to keep waiting."
    return report


def _call(name: str, arguments: dict[str, Any], progress=None, client: str | None = None, *,
          helper_root: str | None = None, cancelled=None) -> Any:
    if name in ("subagent_start", "subagent_resume", "subagent_message"):
        require_local_execution(arguments)
    if name == "subagent_wait":
        job_ids = arguments.get("job_ids") or ([arguments["job_id"]] if arguments.get("job_id") else [])
        limit = CODEX_MAX_WAIT_SECONDS if _is_codex(client) else MAX_LONG_WAIT_SECONDS
        timeout = min(limit, max(1, int(arguments.get("timeout_seconds") or 1800)))
        extra = {"cancelled": cancelled} if cancelled is not None else {}
        return wait_any(list(job_ids), timeout, progress, helper_root=helper_root, **extra)
    if name == "subagent_message":
        add_dirs = arguments.get("add_dirs")
        return continue_job(
            _job_id(arguments), str(arguments.get("text") or ""), reply_to=arguments.get("reply_to") or None,
            host=detect_host(client), helper_root=helper_root, **_words(arguments),
            access=arguments.get("access") or None, cwd=arguments.get("cwd") or None,
            add_dirs=None if add_dirs is None else list(add_dirs), account=arguments.get("account") or None,
            pin=arguments.get("pin") or None,
        )
    if name == "subagent_start":
        earlier_job = arguments.get("resume_job")
        if earlier_job:
            jobs.require_visible_job(earlier_job, helper_root)
        status = jobs.create_job(
            runtime=str(arguments.get("runtime") or "claude"),
            prompt=str(arguments.get("prompt") or ""),
            cwd=str(arguments.get("cwd") or ""),
            account=arguments.get("account"),
            model=arguments.get("model"),
            effort=arguments.get("effort"),
            strict_pins=arguments.get("strict_pins", False),
            **_words(arguments),
            allow_same_account=arguments.get("allow_same_account"),
            access=arguments.get("access"),
            max_turns=arguments.get("max_turns"),
            timeout_seconds=int(arguments.get("timeout_seconds") or 1800),
            add_dirs=list(arguments.get("add_dirs") or []),
            resume_job=earlier_job,
            read_first=arguments.get("read_first"),
            host=detect_host(client),
            helper_root=helper_root,
            pin=arguments.get("pin") or None,
        )
        wait = _wait(arguments, client)
        if wait:
            status = jobs.wait_for(status["job_id"], wait)
            if status.get("state") in ("done", "paused"):
                return _result(status["job_id"], 20000, helper_root=helper_root, cancelled=cancelled)
        started = summarize(jobs.read_status(status["job_id"]), helper_root=helper_root)
        if room := room_note(model=arguments.get("model") or None,
                             model_runtime=str(arguments.get("runtime") or "claude")):
            started["room"] = room
        return started
    if name == "subagent_status":
        return summarize(jobs.wait_for(_job_id(arguments, helper_root), _wait(arguments, client)),
                         helper_root=helper_root)
    if name == "subagent_result":
        return _result(_job_id(arguments, helper_root), int(arguments.get("max_chars") or 20000),
                       helper_root=helper_root, cancelled=cancelled)
    if name == "subagent_peek":
        from cli_subagents import peek

        include = arguments.get("include_text")
        return peek.snapshot(_job_id(arguments, helper_root), tool_calls=int(arguments.get("tool_calls") or 8),
                             text=True if include is None else bool(include), helper_root=helper_root)
    if name == "subagent_cancel":
        return summarize(jobs.cancel(_job_id(arguments, helper_root)), helper_root=helper_root)
    if name == "subagent_pause":
        return summarize(jobs.pause(_job_id(arguments, helper_root)), helper_root=helper_root)
    if name == "subagent_resume":
        return resume_job(_job_id(arguments, helper_root), arguments.get("text") or None,
                          helper_root=helper_root, account=arguments.get("account") or None,
                          pin=arguments.get("pin") or None, **_words(arguments))
    if name == "subagent_list":
        owner = None if helper_root is not None or arguments.get("all_sessions") else jobs.caller_owner()
        listed = jobs.list_jobs(int(arguments.get("limit") or 20), resumable_only=bool(arguments.get("resumable_only")),
                                helper_root=helper_root, owner=owner,
                                legacy_session=os.environ.get("CLAUDE_CODE_SESSION_ID") or None)
        reply: dict[str, Any] = {"jobs": listed}
        if owner:
            reply["scope"] = "this session's jobs and their helpers; all_sessions=true lists every session's"
        return reply
    if name == "subagent_accounts":
        selected = arguments.get("runtime")
        reports: dict[str, Any] = {
            "runtimes": [account_report(runtime) for runtime in offered_runtimes() if not selected or runtime == selected]
        }
        if room := room_note(model=arguments.get("model") or None, model_runtime=selected or None):
            reports["room"] = room
        return reports
    raise ToolError(f"unknown tool: {name}")


def continue_job(job_id: str, text: str, *, reply_to: str | None = None, override: str | None = None,
                 override_spend: str | None = None, override_model: str | None = None,
                 timeout_seconds: int | None = None, host: str | None = None,
                 model: str | None = None, helper_root: str | None = None, access: str | None = None,
                 cwd: str | None = None, add_dirs: list[str] | None = None,
                 account: str | None = None, pin: str | None = None) -> dict[str, Any]:
    """Deliver a message to a running job, or continue a stopped job's conversation as a new job.

    The continuation keeps everything the original job was started with (runtime, folder,
    account pin, model, effort, access) and its overrides. A stopped Antigravity job can take an explicit model.
    `access`, `cwd`, `add_dirs` and `account` replace the job's own values, checked as for a new job; a job that
    still runs is paused first (its worker stops, its conversation is kept), then continued with them.
    Naming an account counts as a change even when it is the conversation's current owner.
    """

    target = jobs.latest_continuation(job_id, helper_root=helper_root)
    status = jobs.read_status(target)
    if model is not None and (status.get("runtime") != "antigravity" or status.get("state") in jobs.ACTIVE_STATES):
        raise ValueError("a model change requires a stopped Antigravity job")
    spec = jobs.read_spec(target)
    if account is not None:
        named = load_config().runtime(spec.runtime).find(account)
        if named is None:
            raise ValueError(f"no {spec.runtime} account named '{account}'")
        account = named.name
    if spec.strict_pins and account and spec.account and account != spec.account:
        raise ValueError(f"account is pinned to {spec.account}")
    point = jobs.resume_point(target)
    owner = (point[1] if point else None) or status.get("account") or spec.account or spec.resume_account
    if account is not None and point is not None and not owner \
            and not hasattr(get_runtime(spec.runtime), "transfer_session"):
        raise ValueError(f"job {target} has a conversation but no record of which account holds it, "
                         f"so it cannot be continued on '{account}'")
    if status.get("state") not in jobs.ACTIVE_STATES or (access, cwd, add_dirs, account) != (None, None, None, None):
        # Checked before a running job is paused for the change. A plain message to it starts nothing.
        pinned = jobs._session_pin(load_config().runtime(spec.runtime), account or spec.account, pin, target)[1]
        if pinned:
            pins.check_conversation(spec.runtime, pinned, target, owner, named=account is not None,
                                    movable=hasattr(get_runtime(spec.runtime), "transfer_session"))
    transfer_notice = jobs.transfer_session_notice(spec.runtime, account, owner)
    if transfer_notice and spec.strict_pins:
        raise ValueError(f"cannot honor the pinned account: {transfer_notice}")
    effective_account = (owner or account) if transfer_notice else account
    changed = _switch(spec, access, cwd, add_dirs, effective_account) \
        if (access, cwd, add_dirs, account) != (None, None, None, None) else {}
    paused = False
    if changed:
        if reply_to:
            raise ValueError("reply_to answers a question of the running job and can't be combined with a change of "
                             "access, folder, extra folders or account; answer first, or put the answer in the message text")
        if status.get("state") in jobs.ACTIVE_STATES:
            if jobs.resume_point(target) is None:
                raise ValueError(
                    f"job {target} has no session yet, so it can't be paused and continued with other settings. "
                    f"Wait until it has started (`csa peek {target}`), or cancel it and start the task again.")
            # The safest pause csa has: the runner stops the worker and records its session.
            status = jobs.pause(target)
            paused = status.get("state") == "paused" and status.get("outcome") == "paused"
        note = _switch_note(spec, changed)
        if transfer_notice:
            note = f"{note} {transfer_notice}"
        text = f"{neutral_text(note) if spec.runtime == 'antigravity' else note}\n\n{text}"
    elif status.get("state") in jobs.ACTIVE_STATES:
        record = messages.queue_for_worker(target, text, reply_to)
        if record is not None:
            return {"job_id": target, "delivered": "queued for the running subagent", "message_id": record["id"]}
    # A job pinned to an account (explicit-only ones must be) continues on that account,
    # unless the caller named another: that name goes through so jobs can move the
    # conversation there, or keep it on the owner (with its notice) where it can't move.
    try:
        follow_up = jobs.create_job(
            runtime=spec.runtime, prompt=text, cwd=changed.get("cwd", spec.cwd),
            account=account if account is not None else spec.account,
            model=model if spec.runtime == "antigravity" else spec.model, effort=spec.effort,
            override=override, override_spend=override_spend, override_model=override_model,
            access=changed.get("access", spec.access), max_turns=spec.max_turns,
            timeout_seconds=int(timeout_seconds or spec.timeout_seconds),
            add_dirs=changed.get("add_dirs", spec.add_dirs), resume_job=target, host=host, helper_root=helper_root,
            pin=pin,
        )
    except ValueError as exc:
        if not paused:
            raise
        raise ValueError(f"{exc} (job {target} was paused first and keeps its conversation: continue it later with "
                         f"`csa resume {target}`, `csa message {target} ...` or subagent_message)") from None
    reply: dict[str, Any] = {"job_id": target, "new_job": summarize(follow_up, helper_root=helper_root)}
    if changed:
        reply["changed"] = changed
    if transfer_notice:
        reply["note"] = transfer_notice
    if paused:
        jobs.update_status(target, message=f"paused to continue as job {follow_up['job_id']} with "
                                           f"{_describe(changed)}")
        jobs.claim_delivery(target)  # the caller paused it: no wake-up for its "paused" result
        reply.update(paused=True, delivered=f"paused the running job and continued it as a new job with "
                                            f"{_describe(changed)}" + (f" {transfer_notice}" if transfer_notice else ""))
    else:
        reply["delivered"] = "continued the stopped conversation as a new job" + (
            f" with {_describe(changed)}" if changed else "") + (f" {transfer_notice}" if transfer_notice else "")
    return reply


def resume_job(job_id: str, text: str | None = None, *, override: str | None = None,
               override_spend: str | None = None, override_model: str | None = None,
               host: str | None = None, helper_root: str | None = None,
               account: str | None = None, pin: str | None = None) -> dict[str, Any]:
    """Continue a stopped job's conversation as a new job, with an optional follow-up text.

    Works on paused, cancelled and otherwise stopped jobs, like subagent_message on a stopped
    job: a paused job stops counting against the caps, so a resume at a full cap queues for a
    free slot instead of being refused. A job that still runs, or whose worker process survived
    its runner, is refused: watch or message those instead.
    """

    target = jobs.latest_continuation(job_id, helper_root=helper_root)
    status = jobs.read_status(target)
    if status.get("state") in jobs.ACTIVE_STATES:
        raise ValueError(jobs.still_running(target))
    if jobs.worker_alive(status):
        raise ValueError(jobs.still_running(target, f"its worker process {status.get('child_pid')} is still alive"))
    reply = continue_job(target, text or "Continue the task from where you stopped.",
                         override=override, override_spend=override_spend, override_model=override_model,
                         host=host, helper_root=helper_root, account=account, pin=pin)
    jobs.claim_delivery(target)  # the caller resumed it: no SessionStart pending listing for the old job
    return reply


def _switch(spec: Any, access: str | None, cwd: str | None, add_dirs: list[str] | None,
            account: str | None = None) -> dict[str, Any]:
    """The settings that differ from the job's own, checked as a new job from this session would be.

    `account` is the effective account the caller named (the owner, where the runtime cannot
    move the conversation): naming one always counts as a change, even naming the current
    owner, so the caller passes it whenever an account was named at all.
    """

    new_access = access or spec.access
    new_cwd, new_dirs = jobs.check_access(new_access, cwd or spec.cwd, spec.add_dirs if add_dirs is None else add_dirs)
    changed: dict[str, Any] = {}
    if new_access != spec.access:
        changed["access"] = new_access
    if new_cwd != spec.cwd:
        fixed = getattr(get_runtime(spec.runtime), "resume_folder_fixed", None)
        if fixed:
            raise ValueError(f"{fixed}. Continue it in {spec.cwd}, or start a new job in the other folder.")
        changed["cwd"] = new_cwd
    if new_dirs != list(spec.add_dirs):
        changed["add_dirs"] = new_dirs
    if account is not None:
        changed["account"] = account
    return changed


def _changes(changed: dict[str, Any]) -> list[tuple[str, str]]:
    labels = {"access": "access", "cwd": "folder", "add_dirs": "extra folders", "account": "account"}
    return [(labels[key], (", ".join(value) or "none") if key == "add_dirs" else value)
            for key, value in changed.items()]


def _describe(changed: dict[str, Any]) -> str:
    return ", ".join(f"{label} {value}" for label, value in _changes(changed))


def _switch_note(spec: Any, changed: dict[str, Any]) -> str:
    """One line for the resumed worker, so it doesn't keep acting under its earlier limits."""

    joined = " and ".join(f"your {label} {'are' if label == 'extra folders' else 'is'} now {value}"
                          for label, value in _changes(changed))
    sentence = f"[csa] {joined[0].upper()}{joined[1:]}"
    old, new = spec.access, changed.get("access", spec.access)
    levels = ACCESS_LEVELS
    if levels.index(new) > levels.index(old):
        sentence += f"; earlier {'read-only' if old == 'read' else 'permission'} limits no longer apply"
    elif levels.index(new) < levels.index(old):
        sentence += "; make no edits from now on" if new == "read" else "; edits go through the safety checks again"
    if "cwd" in changed:
        sentence += f"; work there, not in {spec.cwd}"
    return sentence + "."


def resume_hint(status: dict[str, Any]) -> str | None:
    """For a job that stopped before finishing: how to continue it instead of starting anew."""

    job_id = status.get("job_id")
    if not job_id or status.get("state") not in ("done", "paused") or status.get("outcome") == "success":
        return None
    try:
        if jobs.resume_point(str(job_id)) is None:
            return None
    except ValueError:
        return None
    return (f"Continue job {job_id} (it keeps its conversation): `csa resume {job_id}`, or "
            f"`csa message {job_id} --watch \"<follow-up>\"` in the background, or subagent_message. "
            f"Peek first (`csa peek {job_id}`, subagent_peek): a job that still runs "
            "is watched or messaged, never resumed. If local rules require a fresh worker, follow them instead.")


def _call_worker(job_id: str, name: str, arguments: dict[str, Any], progress=None, *, cancelled=None) -> Any:
    if name == "message_parent":
        record = messages.post_from_worker(job_id, str(arguments.get("text") or ""))
        return {"sent": True, "id": record["id"]}
    if name == "ask_parent":
        cancelled_note = {"answer": None, "note": "The request was cancelled while waiting for an answer."}
        if _was_cancelled(cancelled):
            return cancelled_note
        record = messages.post_from_worker(job_id, str(arguments.get("question") or ""), kind="question")
        timeout = min(1800, max(10, int(arguments.get("timeout_seconds") or 600)))
        deadline = time.monotonic() + timeout
        pings = 0
        last_ping = float("-inf")
        while time.monotonic() < deadline:
            if _was_cancelled(cancelled):
                return cancelled_note  # claim nothing: the answer, if any, stays undelivered
            # Short slices when a cancellation can arrive, so the wait stops
            # promptly instead of only at the next 15-second ping.
            slice_seconds = 1.0 if cancelled is not None else PING_SECONDS
            reply = messages.wait_for_reply(
                job_id, record["id"], min(slice_seconds, deadline - time.monotonic()))
            if _was_cancelled(cancelled):
                if reply:  # wait_for_reply marked it read; give the claim back
                    messages.unmark_read_for_worker(job_id, {reply["id"]})
                return cancelled_note
            if reply:
                return {"answer": reply["text"]}
            if time.monotonic() - last_ping >= PING_SECONDS:
                pings += 1
                last_ping = time.monotonic()
                _ping(progress, pings, "waiting for the main session to answer")
        return {"answer": None, "note": f"No answer within {timeout} seconds. Continue with your best judgment and say what you assumed."}
    if name == "check_parent_messages":
        new = messages.take_for_worker(job_id)
        return {"messages": [{"kind": item.get("kind"), "text": item.get("text")} for item in new]}
    raise ToolError(f"unknown tool: {name}")


def _job_id(arguments: dict[str, Any], helper_root: str | None = None) -> str:
    job_id = str(arguments.get("job_id") or "")
    if not job_id:
        raise ToolError("job_id is required")
    jobs.require_visible_job(job_id, helper_root)
    return job_id


def _result(job_id: str, max_chars: int, *, helper_root: str | None = None, cancelled=None) -> dict[str, Any]:
    data = jobs.read_result(job_id, max(500, min(MAX_RESULT_CHARS, max_chars)))
    summary = summarize(data, helper_root=helper_root)
    if data.get("state") not in ("done", "paused"):
        summary.setdefault("note", "The job is still running; this is not a final result.")
    elif not _was_cancelled(cancelled):
        jobs.claim_delivery(job_id)  # the model has the result now: the wake-up hook stays silent
    summary["result"] = data.get("result")
    if data.get("result_truncated"):
        summary["result_truncated"] = True
        summary["result_path"] = data.get("result_path")
    return summary


def account_limit_report(config: Any, account: Any) -> dict[str, Any]:
    """An account's effective caps and where each one comes from."""

    data = plans.account_limits(config, account).describe()
    plan, _auto = plans.effective_plan(config, account)
    if account.plan:
        data["plan"] = plan or account.plan
        if not plans.preset_for(config.runtime, plan):
            data["plan_note"] = "no preset for this plan name; only explicit keys apply"
    elif config.runtime == "claude":
        detected = plans.detect_claude_plan(account.home)
        if detected:
            data["suggested_plan"] = f'{detected} (not applied; set plan = "{detected}" or plan = "auto" to use its preset)'
    return data


def runtime_limits(config: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"usage_ceiling": config.usage_ceiling, "when_full": config.when_full}
    if config.max_jobs:
        data["max_jobs"] = config.max_jobs
    if config.max_jobs_by_room:
        cap, left = quota.room_cap(config, time.time())
        data.update(max_jobs_by_room=config.max_jobs_by_room, room_cap=cap, remaining_percent=left)
        data["effective_max_jobs"] = min(cap, config.max_jobs) if config.max_jobs is not None else cap
    return data


def account_report(runtime_name: str) -> dict[str, Any]:
    from cli_subagents import openrouter

    config = load_config().runtime(runtime_name)
    runtime = get_runtime(runtime_name)
    binary = runtime.find_binary(config)
    report: dict[str, Any] = {
        "runtime": runtime_name,
        "binary": binary[-1] if binary else None,
        "version": runtime.version(config) if binary else None,
        "primary_setup": str(config.primary),
        "failover": config.failover,
        "limits": runtime_limits(config),
        "accounts": [],
    }
    if runtime_name == "codex":
        usage_view.refresh_codex(load_config())
    elif runtime_name == "antigravity":
        usage_view.refresh_antigravity(config)
    report["limits"] = runtime_limits(config)
    counts = limits.count_active()
    usage = accounts.load_usage(runtime_name)
    now = time.time()
    pool_state = quota.pool_state(config, counts, now)
    for account in config.listed_accounts():
        record = usage.get(account.name) or {}
        entry: dict[str, Any] = {
            "name": account.name, "home": str(account.home), "enabled": account.enabled,
            "explicit_only": account.explicit_only,
        }
        if account.aliases:
            entry["aliases"] = account.aliases
        if openrouter.api_key(account) and not spend.configured(account):
            # The ledger here would hold Claude Code's estimates, which are far off for OpenRouter models.
            entry["openrouter_key_week_usd"] = openrouter.weekly_usage(account, now)
            entry["openrouter_weekly_cap_usd"] = account.openrouter_weekly_cap_usd
        else:
            entry.update(spend.snapshot(config, account, now=now))
        if binary:
            entry["auth"] = runtime.auth_status(config, account)
        until = accounts.cooldown_until(record, now)
        if until:
            entry["cooldown_until"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(until))
        observed = record.get("observed_at")
        observed = float(observed) if isinstance(observed, (int, float)) and not isinstance(observed, bool) else None
        if record.get("check_failed") or isinstance(record.get("checked_at"), (int, float)) or observed is not None:
            entry["check_failed"] = bool(record.get("check_failed"))
            entry["usage_stale"] = bool(record.get("check_failed")) or (
                observed is not None and now - observed > usage_view.STALE_AFTER_SECONDS)
            if isinstance(record.get("checked_at"), (int, float)):
                entry["usage_checked_at"] = int(record["checked_at"])
            if observed is not None:
                entry["usage_observed_at"] = int(observed)
            if record.get("check_error"):
                entry["check_error"] = record["check_error"]
        windows = {
            f"{group} / {name}" if group else name: window
            for group, name, window in usage_view.recorded_windows(record)
        }
        if windows:
            entry["usage"] = {
                name: round(float(window["utilization"]) * 100)
                for name, window in windows.items()
                if isinstance(window, dict) and isinstance(window.get("utilization"), (int, float))
            }
            resets = {
                name: usage_view.reset_text(float(window["resets_at"]), now)
                for name, window in windows.items()
                if isinstance(window, dict) and isinstance(window.get("resets_at"), (int, float))
            }
            if resets:
                entry["usage_resets"] = resets
        entry["busy_slots"] = accounts.busy_slots(config, account)
        entry["running_jobs"] = counts.on_account(runtime_name, account.name)
        entry["limits"] = account_limit_report(config, account)
        if config.pools:
            entry["pools"] = quota.pool_report(config, account.name, pool_state, record, now)
        report["accounts"].append(entry)
    return report


def room_note(runtimes: list[str] | None = None, model: str | None = None,
              model_runtime: str | None = None) -> str:
    """The one-line "Room: ..." summary, or "" (it never fails a call)."""

    try:
        config = load_config()
        usage_view.refresh_codex(config)
        return usage_view.room_line(config, runtimes, model=model, model_runtime=model_runtime)
    except Exception:
        return ""
