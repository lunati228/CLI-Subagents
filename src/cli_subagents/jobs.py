"""Job records on disk: create, start, inspect, wait, cancel, list, clean up.

One folder per job under `~/.cli-subagents/jobs/<job_id>/`:

    spec.json      what to run (written once)
    status.json    live state, written atomically by the runner
    events.jsonl   raw events from the worker CLI
    result.md      final answer text
    runner.log     runner stdout/stderr (diagnostics)
    cancel         marker file; its presence asks the runner to stop
    pause          marker file; its presence asks the runner to stop and keep the conversation
    notify.pending the result waits for delivery; renamed to notify.claimed
                   by whoever delivers it first (hook, subagent_wait, subagent_result)
    notify.lock    held while either marker changes
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time
from typing import Any

from cli_subagents import accounts, limits, model_rules, pins, plans, quota
from cli_subagents.account_names import job_record
from cli_subagents.config import RUNTIMES, jobs_dir, load_config, state_dir
from cli_subagents.constants import OVERRIDES
from cli_subagents.launch_options import require_local_execution
from cli_subagents.fsutil import (
    ADMISSION_STALL_TIMEOUT_S,
    file_lock,
    progress_file_lock,
    kill_tree,
    make_private_dir,
    pid_alive,
    process_started_at,
    python_executable,
    read_json,
    read_text,
    recorded_process_alive,
    same_process,
    spawn_detached,
    write_json,
    write_private,
    write_text,
)
from cli_subagents import context as shared_context
from cli_subagents.hosts import NATIVE_SUBAGENTS, detect_host, host_context
from cli_subagents.runtimes import get_runtime
from cli_subagents.runtimes.base import ACCESS_LEVELS, CANCELLED, ERROR, LOST, PAUSED, SUCCESS, JobSpec
from cli_subagents.worktrees import repository_checkouts

ACTIVE_STATES = ("queued", "starting", "running")
# A queued job with no runner pid is a launcher that died between writing status.json
# and recording the spawned runner's pid, an immediate next step; a runner waiting for
# a slot already has its pid. 120s is far past that immediate spawn, so older pid-less
# queued jobs are recovered as lost instead of staying queued forever.
QUEUED_LAUNCH_GRACE_SECONDS = 120
JOB_ID_CHARS = set("0123456789abcdefghijklmnopqrstuvwxyz-")
NOTIFY_PENDING = "notify.pending"
NOTIFY_CLAIMED = "notify.claimed"
NOTIFY_LOCK = "notify.lock"
_TASK_HEADING = re.compile(r"^task\s*:\s*(.*)$", re.IGNORECASE)
_TITLE_LIMIT = 240


def job_dir(job_id: str) -> Path:
    if not job_id or set(job_id) - JOB_ID_CHARS or len(job_id) > 64:
        raise ValueError(f"invalid job id: {job_id!r}")
    return jobs_dir() / job_id


def job_visible(job_id: str, helper_root: str | None) -> bool:
    """Workers can see strict descendants linked by the recorded parent jobs."""
    if helper_root is None:
        return True
    seen = {helper_root}
    while isinstance(job_id, str) and job_id not in seen:
        seen.add(job_id)
        try:
            spec = read_json(job_dir(job_id) / "spec.json")
        except (ValueError, OSError):
            return False
        if not isinstance(spec, dict):
            return False
        parent = spec.get("parent_job")
        if parent == helper_root:
            return True
        job_id = parent
    return False


def require_visible_job(job_id: str, helper_root: str | None) -> None:
    if not job_visible(job_id, helper_root):
        raise ValueError(f"Job {job_id!r} is not one of your helpers.")


def _read_record(path: Path) -> dict[str, Any]:
    """A JSON object from a job folder; empty when the file is missing, torn or holds something else."""

    data = read_json(path)
    return data if isinstance(data, dict) else {}


def new_job_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


def _prompt_title(prompt: Any) -> str:
    """Prefer an explicit task heading over the routing instructions around it."""

    title = ""
    next_line_is_task = False
    for raw in str(prompt or "").splitlines():
        line = " ".join(raw.strip().lstrip("#").replace("**", "").split())
        if not line or line.lower().startswith("[depth "):
            continue
        heading = _TASK_HEADING.fullmatch(line)
        if heading or (raw.lstrip().startswith("#") and line.lower() == "task"):
            if heading and heading[1]:
                title = heading[1]
                break
            next_line_is_task = True
        elif next_line_is_task:
            title = line
            break
        elif not title:
            title = line
    if len(title) > _TITLE_LIMIT:
        prefix = title[:_TITLE_LIMIT - 1]
        title = (prefix.rsplit(" ", 1)[0] if " " in prefix else prefix) + "…"
    return title


def job_title(spec: dict[str, Any], status: dict[str, Any]) -> str:
    """Get the original task for both current and pre-title continuation specs."""

    seen: set[str] = set()
    while not isinstance(spec.get("title"), str):
        previous = status.get("continues")
        if not isinstance(previous, str) or previous in seen:
            break
        seen.add(previous)
        try:
            folder = job_dir(previous)
        except ValueError:
            break
        ancestor = read_json(folder / "spec.json")
        if not isinstance(ancestor, dict):
            break
        spec = ancestor
        parent_status = read_json(folder / "status.json")
        status = parent_status if isinstance(parent_status, dict) else {}
    title = spec.get("title")
    return title if isinstance(title, str) else _prompt_title(spec.get("prompt"))


# Session index: one small derived file (state/session-jobs.json) mapping each
# job to the host session, parent job and continuation it was created with.
# Those three fields are written once at creation (spec.json is write-once and
# status's `continues` is set there), so the session feed can follow the same
# parent/continuation links from this file instead of opening status+spec for
# every job folder on every poll. It lives in the state folder, never among
# the job folders, so folder scans and cleanup never see it as a job. A job
# whose record was unreadable at scan time is marked "unknown" and re-read
# fresh on every session poll (see _scan_session_index).
SESSION_INDEX_NAME = "session-jobs.json"


# Environment variables naming the calling session, most stable first. The desktop app's
# session id survives restarts, rewinds and compactions; Claude Code's own session id
# changes on each of those; Codex names its thread.
OWNER_SESSION_VARS = ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")


def caller_owner(env: dict[str, str] | None = None) -> str | None:
    """The id of the session calling csa, or None outside a known host session.

    Inside a csa job (a worker or its helpers) there is no owner: those callers see
    their own helpers through helper_root instead.
    """

    env = os.environ if env is None else env
    if env.get("CLI_SUBAGENTS_JOB_ID"):
        return None
    return next((env[name] for name in OWNER_SESSION_VARS if env.get(name)), None)


def _session_index_path() -> Path:
    return state_dir() / SESSION_INDEX_NAME


def _session_index_entry(session: Any, parent: Any, continues: Any, owner: Any = None) -> dict[str, str | None]:
    # Empty strings normalize to None (a genuine link is a job/session id,
    # never ""), so the writer never emits a value the reader rejects. `owner`
    # is optional in the file (indexes written before it existed lack it).
    entry = {
        field: value if isinstance(value, str) and value else None
        for field, value in (("session", session), ("parent", parent), ("continues", continues))
    }
    if isinstance(owner, str) and owner:
        entry["owner"] = owner
    return entry


def _read_session_index() -> dict[str, dict[str, Any]] | None:
    """The session index, or None when it is missing, torn, misshapen or unreadable.

    An unreadable index (a permission error read_json does not swallow) is just
    a cache miss: the caller falls back to a full scan, never a crash — the old
    unindexed read had no such failure mode to add.
    """

    try:
        data = read_json(_session_index_path(), None)
    except (OSError, ValueError):
        return None
    # Reject anything malformed rather than coercing it: a parseable index with
    # wrong-typed or missing link fields would otherwise read as a valid
    # all-None index and return an empty feed until the folder set churns.
    if not isinstance(data, dict) or set(data) != {"version", "jobs"} \
            or type(data.get("version")) is not int or data.get("version") != 1 \
            or not isinstance(data.get("jobs"), dict):
        return None
    index = {}
    for job_id, entry in data["jobs"].items():
        if not isinstance(job_id, str) or not job_id or not isinstance(entry, dict):
            return None
        fields = ("session", "parent", "continues")
        if set(entry) - {*fields, "owner", "unknown"} or set(fields) - set(entry):
            return None
        if any(entry[field] is not None and (not isinstance(entry[field], str) or not entry[field])
               for field in fields):
            return None
        if "owner" in entry and (not isinstance(entry["owner"], str) or not entry["owner"]):
            return None
        if "unknown" in entry and entry["unknown"] is not True:
            return None
        indexed = _session_index_entry(entry.get("session"), entry.get("parent"), entry.get("continues"),
                                       entry.get("owner"))
        if entry.get("unknown") is True:
            indexed["unknown"] = True
        index[job_id] = indexed
    return index


def _write_session_index(index: dict[str, dict[str, Any]]) -> None:
    write_json(_session_index_path(), {"version": 1, "jobs": index})


def record_session_index(job_id: str, *, session: str | None, parent: str | None,
                         continues: str | None, owner: str | None = None) -> None:
    """Index a new job once its spec and status are durable.

    A failed write never fails the job start: the next session read sees a
    folder set the index does not cover and rebuilds it in one scan.
    """

    try:
        with file_lock(_session_index_path().with_suffix(".lock")):
            index = _read_session_index() or {}
            index[job_id] = _session_index_entry(session, parent, continues, owner)
            _write_session_index(index)
    except (OSError, ValueError):
        pass


def _scan_session_index(folders: list[Path]) -> dict[str, dict[str, Any]]:
    """One full status+spec scan building the index the old session read did per folder.

    A folder whose record could not be read whole — no spec dict, no status
    dict, a torn status (load_status's rebuilt stand-in, whose `continues`
    is always absent), or a sparse-but-valid record missing one of the three
    indexed fields (`continues` in status, `host_session_id`/`parent_job` in
    spec; genuine records always carry all three, wrong-typed values included
    in the same check) — is marked "unknown" instead of freezing its links as
    None. The session read then always opens such folders fresh, so a restored
    record is picked up with no folder churn; valid folders keep the fast path.
    """

    scanned = {}
    for folder in folders:
        try:
            status = load_status(folder, repair=False)
            spec = read_json(folder / "spec.json", None)
        except (OSError, ValueError):
            status, spec = None, None
        unknown = not isinstance(spec, dict) or not isinstance(status, dict)
        if isinstance(spec, dict):
            unknown |= any(field not in spec
                           or (spec[field] is not None and not isinstance(spec[field], str))
                           for field in ("host_session_id", "parent_job"))
        if isinstance(status, dict):
            unknown |= (bool(status.get("damaged")) or "continues" not in status
                        or (status["continues"] is not None and not isinstance(status["continues"], str)))
        spec = spec if isinstance(spec, dict) else {}
        entry = _session_index_entry(
            spec.get("host_session_id"), spec.get("parent_job"),
            status.get("continues") if isinstance(status, dict) else None, spec.get("owner_session"))
        if unknown:
            entry["unknown"] = True
        scanned[folder.name] = entry
    return scanned


def session_index(folders: list[Path]) -> dict[str, dict[str, Any]]:
    """The index for `folders`, rebuilt in one scan when missing, torn or stale.

    Stale means the folder set differs from the indexed jobs: a job created
    before the index existed, a create that died between its folder and its
    index append, or a folder cleaned up since. The rebuild holds the index
    lock so a concurrent create cannot append into a half-scanned index. A
    folder marked "unknown" (unreadable at scan time) stays a valid index
    member by folder set; the reader re-reads it fresh on every poll.
    """

    wanted = []
    for folder in folders:
        try:
            job_dir(folder.name)
        except ValueError:
            continue
        wanted.append(folder)
    names = {folder.name for folder in wanted}
    index = _read_session_index()
    if index is not None and set(index) == names:
        return index
    try:
        with file_lock(_session_index_path().with_suffix(".lock"), timeout=30.0):
            index = _read_session_index()
            if index is not None and set(index) == names:
                return index
            rebuilt = _scan_session_index(wanted)
            try:
                _write_session_index(rebuilt)
            except OSError:
                pass
            return rebuilt
    except (OSError, ValueError):
        return _scan_session_index(wanted)


def transfer_session_notice(runtime: str, requested_account: str | None, owner: str | None) -> str | None:
    """Why a named account cannot take a conversation over: this runtime cannot move it.

    None when there is nothing to say: no account was named, the named account is the
    conversation's owner, or the runtime can copy the session to the named account.
    """

    if not requested_account or not owner or requested_account == owner:
        return None
    if hasattr(get_runtime(runtime), "transfer_session"):
        return None
    return (f"{runtime.capitalize()} cannot move a conversation between accounts, so this "
            f"continuation stays on '{owner}' instead of '{requested_account}'.")


def create_job(**kwargs: Any) -> dict[str, Any]:
    """Validate a request, check the limits, write the job record and start its runner.

    Raises limits.LimitError (a ValueError) when a limit says the job can't start now.
    Counting and starting happen under one lock, so two callers can't both take the last slot.
    """

    if not kwargs.get("start", True):
        status = _create_job(**kwargs)
    else:
        with progress_file_lock(state_dir() / "admission.lock", stall_timeout=ADMISSION_STALL_TIMEOUT_S):
            status = _create_job(**kwargs)
    # After the admission lock: the index write (and any wait behind a session read
    # rebuilding it) never holds up other starts. A read in between just sees a folder
    # the index lacks and rebuilds it.
    _index_new_job(status)
    return status


def _index_new_job(status: dict[str, Any]) -> None:
    try:
        spec = read_json(job_dir(status["job_id"]) / "spec.json", None)
    except (OSError, ValueError):
        return
    if isinstance(spec, dict):
        record_session_index(status["job_id"], session=spec.get("host_session_id"),
                             parent=spec.get("parent_job"), continues=status.get("continues"),
                             owner=spec.get("owner_session"))


def _create_job(
    *,
    runtime: str,
    prompt: str,
    cwd: str,
    account: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    strict_pins: bool = False,
    read_first: list[str] | None = None,
    override: str | None = None,
    override_spend: str | None = None,
    override_model: str | None = None,
    allow_same_account: str | None = None,
    access: str | None = None,
    max_turns: int | None = None,
    timeout_seconds: int = 1800,
    add_dirs: list[str] | None = None,
    resume_job: str | None = None,
    host: str | None = None,
    start: bool = True,
    helper_root: str | None = None,
    pin: str | None = None,
) -> dict[str, Any]:
    limits.validate_overrides(override=override, override_spend=override_spend, override_model=override_model)
    if allow_same_account is not None and (not isinstance(allow_same_account, str) or not allow_same_account.strip()):
        raise ValueError("allow_same_account must be a non-empty string containing the user's own words")
    config = load_config()
    runtime_config = config.runtime(runtime)
    if runtime == "opencode" and not get_runtime(runtime).find_binary(runtime_config):
        raise ValueError("OpenCode is disabled or not installed; install OpenCode v2 (@opencode/cli) to use this worker")
    depth = int(os.environ.get("CLI_SUBAGENTS_DEPTH", "0") or 0)
    parent_job = os.environ.get("CLI_SUBAGENTS_JOB_ID") if depth else None
    if depth >= config.max_depth:
        raise ValueError(
            "this session is itself a CLI Subagents worker; nested delegation is disabled "
            f"(max_depth = {config.max_depth}). No override lifts this."
        )
    if not prompt or not prompt.strip():
        raise ValueError("prompt is empty")
    timeout_seconds = int(timeout_seconds)
    if not 30 <= timeout_seconds <= 6 * 3600:
        raise ValueError("timeout_seconds must be between 30 and 21600")
    if max_turns is not None and (type(max_turns) is not int or max_turns < 1):
        raise ValueError("max_turns must be a positive integer")
    if type(strict_pins) is not bool:
        raise ValueError("strict_pins must be a boolean")
    if parent_job:
        strict_pins = strict_pins or bool(_read_record(job_dir(parent_job) / "spec.json").get("strict_pins"))

    named = runtime_config.find(account) if account else None
    account = named.name if named else account  # the job's records hold own names, whichever name the caller used

    pin_scope, pin_account = _session_pin(runtime_config, account, pin, resume_job)
    resume_session = None
    resume_account = None
    resume_activity_at = None
    resume_from_model = None
    previous_host_session = None
    previous_owner = None
    previous_pair = None
    transfer_notice = None
    inherited_model_words = None
    title = _prompt_title(prompt)
    if resume_job:
        resume_job = latest_continuation(resume_job, helper_root=helper_root)
        previous = read_status(resume_job)
        closed = _read_record(job_dir(resume_job) / "inbox-closed.json")
        if previous.get("state") in ACTIVE_STATES:
            if not closed.get("session_id"):
                raise ValueError(still_running(resume_job))
        elif worker_alive(previous):
            # A worker can outlive its runner (a restart killed only the runner): a second
            # conversation turn on the same session would race it.
            raise ValueError(still_running(resume_job, f"its worker process {previous.get('child_pid')} is still alive"))
        if previous.get("runtime") != runtime:
            raise ValueError("resume_job belongs to a different runtime")
        point = resume_point(resume_job)
        if point is None:
            if _never_ran(previous):
                raise ValueError(
                    f"job {resume_job} never started its worker, so there is no conversation to continue. "
                    "Start the same task again as a new job: nothing ran, so nothing is redone."
                )
            raise ValueError(
                f"job {resume_job} has no session to continue: its worker stopped before it reported one. "
                "Start the task again as a new job."
            )
        resume_session, resume_account = point
        if pin_account:
            pins.check_conversation(runtime, pin_account, resume_job, resume_account, named=account is not None,
                                    movable=hasattr(get_runtime(runtime), "transfer_session"))
            account = pin_account
            named = runtime_config.find(pin_account)
        previous_spec = job_record(_read_record(job_dir(resume_job) / "spec.json"))
        require_local_execution(previous_spec)
        if access is None:
            access = previous_spec.get("access") or "read"
        strict_pins = strict_pins or bool(previous_spec.get("strict_pins"))
        if strict_pins:
            model, effort = plans.normalize_model(runtime, model, effort)
            for key, value in (("account", account), ("model", model), ("effort", effort)):
                pinned = previous_spec.get(key)
                if value and pinned and value != pinned:
                    raise ValueError(f"{key} is pinned to {pinned}")
            account = account or previous_spec.get("account")
            model = model or previous_spec.get("model")
            effort = effort or previous_spec.get("effort")
            named = runtime_config.find(account) if account else None
        # A pane-spawned `csa resume` may lack CLAUDE_CODE_SESSION_ID: the continuation
        # keeps the previous job's host session then, or the pane files it under another
        # session (chain_context) with no controls. The env var still wins when present.
        previous_host_session = previous_spec.get("host_session_id") or None
        previous_owner = previous_spec.get("owner_session") or None
        title = job_title(previous_spec, previous)
        previous_pair = plans.normalize_model(runtime, previous_spec.get("model"), previous_spec.get("effort"))
        # The user authorized this work when it started; continuing it is the same work.
        if override is None:
            override = previous_spec.get("override") or None
        if override_spend is None:
            override_spend = previous_spec.get("override_spend") or None
        if override_model is None:
            inherited_model_words = previous_spec.get("override_model") or None
        if account is not None and named is None:
            raise ValueError(f"no {runtime} account named '{account}'")
        requested_account = account
        resume_config = runtime_config.find(resume_account) if resume_account else None
        if resume_config and resume_config.explicit_only and account != resume_account:
            # An explicit-only conversation may move to a named other account (the runner
            # copies the session there); unnamed, it may only stay where it was started by
            # naming that account. Naming the explicit-only account itself stays above.
            # The account's limits, spend caps and cooldowns still apply below and in the runner.
            started_there = previous_spec.get("account") == resume_account
            if account is None and not started_there:
                raise ValueError(f"Resuming explicit-only account '{resume_account}' requires account='{resume_account}'")
            if account is None:
                account = resume_account
        if not hasattr(get_runtime(runtime), "transfer_session"):
            # The session lives in one account's folder and can't be moved: stay there. With
            # no record of that folder at all, refuse a named account plainly instead of
            # silently leasing the named one and resuming a conversation that isn't there.
            if requested_account is not None and not resume_account:
                raise ValueError(
                    f"job {resume_job} has a conversation but no record of which account holds it, "
                    f"so it cannot be continued on '{requested_account}'")
            transfer_notice = transfer_session_notice(runtime, requested_account, resume_account)
            if transfer_notice and strict_pins:
                raise ValueError(f"cannot honor the pinned account: {transfer_notice}")
            account = resume_account or account
        if runtime == "antigravity":
            if "resume_model" in closed:
                previous_model = closed["resume_model"] or None
                resume_activity_at = previous_spec.get("resume_activity_at")
            else:
                previous_model = previous_spec.get("model") or (previous.get("init") or {}).get("model")
                resume_activity_at = _resume_activity(previous, previous_spec, resume_session, resume_account)
            if model and model != previous_model:
                resume_from_model = previous_model or ""
            model = model or previous_model
            previous_pair = plans.normalize_model(runtime, previous_model, previous_spec.get("effort"))
            if runtime_config.failover == "off" and not account:
                account = resume_account

    account = pin_account or account
    if access is None:
        access = "edit"
    path, directories = _checked_access(access, cwd, add_dirs, depth, parent_job)
    resolved_cwd = path.resolve()
    if read_first is None:
        read_first = []
    if not isinstance(read_first, list) or not all(isinstance(item, str) and item for item in read_first):
        raise ValueError("read_first must be a list of relative Markdown filenames")
    if resume_job:
        read_first = list(dict.fromkeys([*(previous_spec.get("read_first") or []), *read_first]))
    if read_first:
        if runtime not in ("claude", "codex", "antigravity"):
            raise ValueError("read_first is supported for Claude, Codex and Antigravity only")
        shared_context.required_context(str(resolved_cwd), read_first)
    caller_host = host or detect_host()
    excluded_accounts: set[str] = set()
    native_tool = NATIVE_SUBAGENTS.get(caller_host) if caller_host == runtime else None
    if start and depth == 0 and not resume_job and native_tool:
        # A seat signed in to this session's own account is not a second seat: a job there spends
        # this session's quota while it looks like another account's. No override starts it there.
        if account:
            pinned = runtime_config.find(account)
            candidates = [pinned] if pinned else []
        else:
            candidates = runtime_config.worker_accounts()
        excluded_accounts = accounts.caller_accounts(runtime_config, candidates)
        if excluded_accounts and len(excluded_accounts) == len(candidates):
            raise ValueError(accounts.same_account_refusal(runtime_config, sorted(excluded_accounts), native_tool,
                                                           overridden=bool(allow_same_account)))

    if resume_job and account:
        # A continuation explicitly moved (or kept) on this account must not be excluded
        # from it, even onto the caller's own account: excluded is a fresh-start guard.
        excluded_accounts.discard(account)

    model, effort = plans.normalize_model(runtime, model, effort)
    if previous_pair and (config.model_rules or inherited_model_words):
        # A conversation goes on with the model and effort it has, also when a rule came later.
        model = model or previous_pair[0]
        if model == previous_pair[0]:
            effort = effort or previous_pair[1]
    if inherited_model_words and (model, effort) == previous_pair:
        override_model = inherited_model_words  # it covers the pair the user asked for and no other
    rule_note = None
    if not (config.model_rules and (model, effort) == previous_pair):
        candidates = [runtime_config.find(account)] if account else runtime_config.worker_accounts()
        candidates = [item for item in candidates if item is not None and item.name not in excluded_accounts]
        model, effort = model_rules.fill(config.model_rules, runtime_config, candidates, model, effort)
        rule_note = model_rules.check(config.model_rules, runtime_config, candidates, model, effort, override_model,
                                      helper=depth > 0)
    try:
        admission = limits.admit(config, runtime, account=account, model=model, effort=effort, override=override,
                                 override_spend=override_spend, override_model=override_model,
                                 continuation=resume_job, exclude=excluded_accounts) if start else None
    except limits.LimitError as exc:
        text = limits.continuation_refusal(str(exc), resume_job) if resume_job else str(exc)
        if pin_account:
            text = pins.limit_refusal(runtime, pin_account, text)
        elif not resume_job:
            raise
        raise limits.LimitError(text) from None
    # ACCT-22: admission's capped effort is a prediction for one account; the runner
    # re-derives the effective effort from the account it actually leases, so the spec
    # keeps the requested effort (and its lowered-note is regenerated there).

    if not model and runtime_config.default_model:
        model, default_effort = plans.normalize_model(runtime, runtime_config.default_model, effort)
        effort = effort or default_effort
    # What the job will run at on the account it is predicted to get, for the first line and for peek
    # before the runner has settled both.
    assigned_effort = (admission.effort if admission else None) or effort
    effort_notes = [note for note in admission.warnings if note.startswith("effort lowered from")] if admission else []
    fit_effort = getattr(get_runtime(runtime), "fit_effort", None)
    if fit_effort and assigned_effort:
        seat = runtime_config.find((admission.account if admission else None) or account or "primary")
        assigned_effort, note = fit_effort(runtime_config, seat or runtime_config.primary_account(), assigned_effort,
                                           model, str(path.resolve()))
        if note:
            effort_notes.append(note)
            lowered = None if override_model or resume_job else model_rules.lowered_problem(
                config.model_rules, runtime, model, effort, assigned_effort, "what it offers")
            if lowered:
                raise model_rules.ModelRuleError(lowered)
    if strict_pins and effort:
        if assigned_effort != effort:
            raise ValueError(f"effort is pinned to {effort}, but only {assigned_effort} is available")
        if runtime == "antigravity":
            from cli_subagents.runtimes.antigravity import takes_effort

            if not takes_effort(model) and plans.effort_suffix(model) != effort:
                raise ValueError(f"model {model} cannot accept the pinned effort {effort}")
    pool = quota.pool_for(runtime_config, model)
    # Keep the shared-context block in Codex's and Antigravity's own files current before the
    # runner links them into the account folder (an existing block only; nothing is added).
    shared_context.refresh_quietly(config)
    spec = JobSpec(
        job_id=new_job_id(),
        runtime=runtime,
        prompt=prompt,
        title=title,
        cwd=str(path.resolve()),
        account=account or None,
        model=model or None,
        effort=effort or None,
        strict_pins=strict_pins,
        read_first=read_first,
        override=override,
        override_spend=override_spend,
        override_model=override_model,
        access=access,
        max_turns=int(max_turns) if max_turns is not None else None,
        timeout_seconds=timeout_seconds,
        add_dirs=directories,
        resume_session=resume_session,
        resume_account=resume_account,
        resume_activity_at=resume_activity_at,
        resume_from_model=resume_from_model,
        parent=host_context(caller_host, str(resolved_cwd)),
        excluded_accounts=sorted(excluded_accounts),
        parent_job=parent_job,
        host_session_id=os.environ.get("CLAUDE_CODE_SESSION_ID") or previous_host_session or None,
        owner_session=(caller_owner() or previous_owner) if depth == 0 else None,
        account_pinned=bool(pin_account),
        pin_scope=pin_scope,
        depth=depth + 1,
        can_delegate=depth + 1 < config.max_depth,
        created=time.time(),
    )
    folder = job_dir(spec.job_id)
    make_private_dir(folder.parent)
    folder.mkdir(mode=0o700)
    write_json(folder / "spec.json", spec.to_dict())
    status = {
        "job_id": spec.job_id,
        "runtime": runtime,
        "requested_model": spec.model,
        "requested_effort": spec.effort,
        "strict_pins": strict_pins,
        "override": override,
        "override_spend": override_spend,
        "override_model": override_model,
        "continues": resume_job or None,
        "state": "queued",
        "outcome": None,
        "cwd": spec.cwd,
        "account": None,
        "assigned_account": admission.account if admission else account,
        "assigned_effort": assigned_effort or None,
        "effort_note": "; ".join(effort_notes) or None,
        "pool": pool.name if pool else None,
        "created_at": spec.created,
        "updated_at": spec.created,
        "attempts": [],
        "warnings": [],
        # The runner rewrites "warnings"; this key survives, and summarize() shows it with them.
        "limit_notes": ([note for note in admission.warnings if not note.startswith("effort lowered from")]
                        if admission else []) + ([transfer_notice] if transfer_notice else [])
                       + ([rule_note] if rule_note else []),
    }
    if not start:
        # An unstarted stub (start=False) never had a runner to lose: mark it so the
        # queued-launch grace in read_status() never reaps it as lost. Production
        # (start=True) records carry no marker and keep the grace recovery.
        status["stub"] = True
    write_json(folder / "status.json", status, errors="replace")
    if start:
        try:
            entry = str(Path(__file__).resolve().with_name("__main__.py"))
            pid = spawn_detached(
                [python_executable(), "-I", entry, "_runner", spec.job_id],
                folder / "runner.log",
                env=_runner_env(),
                cwd=folder,
            )
        except OSError as exc:
            mark_pending(spec.job_id)
            return update_status(
                spec.job_id, state="done", outcome=ERROR, message=f"could not start the runner: {exc}", finished_at=time.time()
            )
        # The runner owns status.json; the launcher only leaves its PID beside it.
        write_text(folder / "runner.pid", str(pid))
        status["runner_pid"] = pid
        if resume_job:
            record_continuation(resume_job, spec.job_id)
    return status


def _session_pin(runtime: Any, account: str | None, pin: str | None, resume_job: str | None) -> tuple[str | None, str | None]:
    """(the session key helpers look the pin up by, the account the user pinned this runtime to)."""

    keys = pins.scope_keys(pin)
    if not keys and resume_job:
        # A resume from the pane or a plain terminal names no session: the job's own still counts.
        keys = pins._job_keys(resume_job)
    found = pins.find(keys)
    return (found.key if found else keys[0] if keys else None), (found.check(runtime, account) if found else None)


def check_access(access: str, cwd: str, add_dirs: list[str] | None) -> tuple[str, list[str]]:
    """Check access and folders as a start from this session would: (resolved cwd, resolved add_dirs).

    For a caller that must refuse before it acts, e.g. before pausing a running job to continue
    it with other access. Raises ValueError with the message create_job would give.
    """

    depth = int(os.environ.get("CLI_SUBAGENTS_DEPTH", "0") or 0)
    parent_job = os.environ.get("CLI_SUBAGENTS_JOB_ID") if depth else None
    path, directories = _checked_access(access, cwd, add_dirs, depth, parent_job)
    return str(path.resolve()), directories


def _checked_access(access: str, cwd: str, add_dirs: list[str] | None, depth: int,
                    parent_job: str | None) -> tuple[Path, list[str]]:
    """The job folder and the resolved extra folders; refuses what this caller may not grant."""

    if access not in ACCESS_LEVELS:
        raise ValueError(f"access must be one of {ACCESS_LEVELS}")
    path = Path(cwd).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("cwd must be an existing absolute directory")
    resolved_cwd = path.resolve()
    if resolved_cwd == Path(resolved_cwd.anchor).resolve() or resolved_cwd == Path.home().resolve():
        raise ValueError("cwd cannot be a drive root or your home folder; use a project folder")
    directories = []
    resolved_dirs: list[Path] = []
    for item in add_dirs or []:
        directory = Path(item).expanduser()
        if not directory.is_absolute() or not directory.is_dir():
            raise ValueError(f"add_dirs entry is not an existing absolute folder: {item}")
        resolved_dir = directory.resolve()
        directories.append(str(resolved_dir))
        resolved_dirs.append(resolved_dir)
    if depth:
        if not parent_job:
            raise ValueError("nested helper cannot start without a parent job specification")
        parent_spec = read_json(job_dir(parent_job) / "spec.json")
        if not isinstance(parent_spec, dict):
            raise ValueError("nested helper cannot start: parent job specification is unavailable")
        parent_access = parent_spec.get("access")
        parent_cwd = parent_spec.get("cwd")
        if parent_access not in ACCESS_LEVELS or not isinstance(parent_cwd, str) or not parent_cwd:
            raise ValueError("nested helper cannot start: parent job specification is incomplete")
        if ACCESS_LEVELS.index(access) > ACCESS_LEVELS.index(parent_access):
            raise ValueError(f"a worker with access={parent_access} can't start a helper with access={access}")
        parent_raw_roots = [parent_cwd, *(parent_spec.get("add_dirs") or [])]
        parent_roots: list[Path] = []
        for entry in parent_raw_roots:
            if not isinstance(entry, str) or not entry:
                raise ValueError("nested helper cannot start: parent job roots are invalid")
            parent_roots.append(Path(entry).expanduser().resolve())
        if parent_access != "full":
            # Other checkouts of a parent root's repository (registered linked worktrees, and the main
            # checkout when the parent runs in a linked one) share its git metadata, so they count too.
            parent_roots += [checkout for root in list(parent_roots) for checkout in repository_checkouts(root)]
            for requested in (resolved_cwd, *resolved_dirs):
                if not any(requested == root or requested.is_relative_to(root) for root in parent_roots):
                    raise ValueError(
                        f"a nested helper cannot access {requested}: it is outside the parent job's authorized folders"
                    )
    return path, directories


def still_running(job_id: str, why: str = "") -> str:
    """The refusal for resuming a job that still runs: watch it or message it instead."""

    return (f"job {job_id} is still running{f' ({why})' if why else ''}: watch it (`csa watch {job_id}`) or message "
            f"it (`csa message {job_id} <text>`, subagent_message) instead of resuming it. "
            f"`csa peek {job_id}` shows what it is doing.")


def worker_alive(status: dict[str, Any]) -> bool:
    """The worker process a status names is still the same running process (positive identity match)."""

    try:
        pid, started = status.get("child_pid"), status.get("child_started")
        return bool(pid and started is not None and same_process(int(pid), int(started), require_match=True))
    except (TypeError, ValueError, OverflowError):
        return False


def record_continuation(parent_job_id: str, child_job_id: str) -> None:
    """Link a superseded job to its latest continuation so later resumes follow the chain."""

    try:
        parent_folder = job_dir(parent_job_id)
        if parent_folder.is_dir():
            write_json(parent_folder / "continued-by.json", {"job_id": child_job_id})
    except (ValueError, OSError):
        pass


def next_continuation(job_id: str) -> Any:
    """The job recorded as continuing this one, or None.

    With an unreadable link the newest job that names this one as its predecessor counts:
    otherwise a resume would start a second turn on the same conversation.
    """

    link = job_dir(job_id) / "continued-by.json"
    record = read_json(link)
    if isinstance(record, dict):
        return record.get("job_id")
    if not link.exists():
        return None
    root = jobs_dir()
    later = [path.name for path in root.iterdir() if _read_record(path / "status.json").get("continues") == job_id]
    return max(later, key=lambda name: _job_created_at(root, name), default=None)


def latest_continuation(job_id: str, *, helper_root: str | None = None) -> str:
    """Follow recorded continuations to the latest started or completed job for this conversation."""

    require_visible_job(job_id, helper_root)
    current = job_id
    seen = {current}
    while True:
        try:
            nxt = next_continuation(current)
        except ValueError:
            return current
        if not isinstance(nxt, str) or not nxt or nxt in seen:
            return current
        if not job_visible(nxt, helper_root):
            raise ValueError(f"Job {job_id!r} has a continuation that is not one of your helpers.")
        try:
            nxt_status = read_status(nxt)
        except ValueError:
            return current
        # Ignore an unstarted stub (start=False) that never acquired a runner or ran.
        if nxt_status.get("state") == "queued" and not (nxt_status.get("runner_pid") or _runner_pid(job_dir(nxt))):
            return current
        seen.add(nxt)
        current = nxt


def _runner_env() -> dict[str, str]:
    env = dict(os.environ)
    package_root = str(Path(__file__).resolve().parents[1])
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = package_root + (os.pathsep + existing if existing else "")
    return env


def resume_point(job_id: str) -> tuple[str, str | None] | None:
    """The worker conversation a finished or lost job left behind: (session id, account folder).

    Looked up in order: the runner's final record (inbox-closed.json), the status, the
    event log (a runner that died before it saved the id, e.g. the PC was switched off),
    the job's own account pin, and, for a continuation that never ran, the conversation
    it was meant to continue.
    None when the job never had a conversation.
    """

    return _resume_point(job_id)


def _resume_point(job_id: str, status: dict[str, Any] | None = None,
                  spec: dict[str, Any] | None = None) -> tuple[str, str | None] | None:
    """resume_point over already-read records; None means read them from disk.

    list_jobs passes the status/spec from its single scan (a parsed status.json
    is exactly what load_status would return), so listed jobs do not re-open
    both files here. inbox-closed.json is still read: only listed jobs need it.
    """

    folder = job_dir(job_id)
    if status is None:
        status = load_status(folder) or {}
    closed = job_record(_read_record(folder / "inbox-closed.json"), status.get("runtime"))
    if spec is None:
        spec = _read_record(folder / "spec.json")
    spec = job_record(spec, status.get("runtime"))
    inherited = spec.get("resume_session")
    attempts = [item for item in status.get("attempts") or [] if isinstance(item, dict)]

    def usable(item: dict[str, Any]) -> bool:
        # A worker that never started may carry an id allocated for it before launch
        # (Claude allocates one before Popen); that conversation was never created.
        # An id inherited from this job's own spec is genuine and stays usable.
        session_id = item.get("session_id")
        return bool(session_id) and not (item.get("before_start") is True and session_id != inherited)

    phantom = {item["session_id"] for item in attempts
               if item.get("before_start") is True and item.get("session_id") and item.get("session_id") != inherited}
    last_account = next((item.get("account") for item in reversed(attempts) if item.get("account")), None)
    account = closed.get("account") or status.get("account") or last_account or spec.get("account")
    closed_session = closed.get("session_id")
    session = closed_session or status.get("session_id")
    if session in phantom:
        session = None
    if not session:
        for item in reversed(attempts):
            if usable(item):
                session, account = item["session_id"], item.get("account") or account
                break
    if not closed_session or closed_session in phantom:
        # No final inbox-closed record: the runner may have died after the latest
        # worker announced its session but before the next heartbeat persisted it.
        # Prefer that announcement over an older attempt's stored session. A closed
        # record stays authoritative (it also preserves a resume point on purpose).
        event_session = _session_from_events(folder, str(status.get("runtime") or ""))
        if event_session and event_session != session:
            stored = {item["session_id"] for item in attempts if usable(item)}
            if event_session not in stored:
                session = event_session
                account = last_account or account
            else:
                latest_usable = max((i for i, item in enumerate(attempts) if usable(item)), default=None)
                event_attempt = max((i for i, item in enumerate(attempts)
                                       if usable(item) and item.get("session_id") == event_session), default=None)
                current_attempt = max((i for i, item in enumerate(attempts)
                                         if usable(item) and item.get("session_id") == session), default=-1)
                if (event_attempt is not None and event_attempt >= (latest_usable or 0)
                        and event_attempt > current_attempt):
                    session = event_session
                    account = attempts[event_attempt].get("account") or account
    if not session:
        if inherited:
            return str(inherited), spec.get("resume_account") or account
        return None
    return str(session), account


def _resume_activity(status: dict, spec: dict, session: str, account: str | None) -> float | None:
    for attempt in reversed(status.get("attempts") or []):
        if (isinstance(attempt, dict) and not attempt.get("before_start") and attempt.get("session_id") == session
                and attempt.get("account") == account and attempt.get("ended_at")):
            return attempt["ended_at"]
    if spec.get("resume_session") == session and spec.get("resume_account") == account and spec.get("resume_activity_at"):
        return spec.get("resume_activity_at")
    if status.get("session_id") == session and status.get("account") == account and status.get("started_at"):
        return status.get("finished_at")
    return None


def _session_from_events(folder: Path, runtime: str) -> str | None:
    """The session id the worker announced in its event log, read with the runtime's own parser."""

    path = folder / "events.jsonl"
    if not path.exists() or not runtime:
        return None
    try:
        parser = get_runtime(runtime).new_parser()
        with path.open("rb") as handle:
            for raw in handle:
                try:
                    event = json.loads(raw.decode("utf-8", errors="replace"))
                    if isinstance(event, dict):
                        parser.feed(event)
                except Exception:
                    continue  # one malformed line must not hide the rest
    except Exception:
        return None
    session = getattr(parser, "session_id", None)
    return str(session) if session else None


def _never_ran(status: dict[str, Any]) -> bool:
    """No attempt ever started a worker process (queued, cancelled or refused before it ran)."""

    attempts = [item for item in status.get("attempts") or [] if isinstance(item, dict)]
    for item in attempts:
        if item.get("exit_code") is not None or item.get("before_start") is False or item.get("started_at"):
            return False  # a worker process ran: it exited, started, or is marked started
        if "before_start" not in item:
            return False  # legacy record without explicit evidence: stay neutral, claim nothing
    return True


def active_children(job_id: str, *, recover: bool = True) -> list[dict[str, Any]]:
    """Jobs started by this job that are still active: [{"job_id": ..., "state": ...}], newest last.

    A child is active while its stored state is queued/starting/running; "waiting" is only a
    derived view (an active job with an open question), so a waiting child still counts here.
    With `recover` the scan goes through read_status (a dead runner's child reads lost, not
    active); read-only callers (peek) pass recover=False and see the stored states untouched.
    """

    folder = jobs_dir()
    if not folder.is_dir():
        return []
    children = []
    for path in sorted(folder.iterdir()):
        if not path.is_dir() or path.name == job_id:
            continue
        try:
            spec = read_json(path / "spec.json", {}) or {}
            if not isinstance(spec, dict) or spec.get("parent_job") != job_id:
                continue
            status = read_status(path.name) if recover else (load_status(path, repair=False) or {})
        except (ValueError, OSError):
            continue
        if isinstance(status, dict) and status.get("state") in ACTIVE_STATES:
            children.append({"job_id": path.name, "state": status.get("state")})
    return children


def read_spec(job_id: str) -> JobSpec:
    data = read_json(job_dir(job_id) / "spec.json")
    if not isinstance(data, dict):
        raise ValueError(f"unknown job: {job_id}")
    return JobSpec.from_dict(job_record(data))


DAMAGED_NOTE = ("status.json was unreadable (torn by an unclean shutdown); csa rebuilt it from spec.json and the "
                "event log and marked the job lost")
DAMAGED_COPY = "status.damaged"


def load_status(folder: Path, *, repair: bool = True) -> dict[str, Any] | None:
    """A job folder's status.json; None when there is none.

    A file that exists but can't be parsed (a hard restart can keep a rename without its
    data) never blocks other jobs: while the runner named in runner.pid still runs, this
    returns a stand-in it overwrites on its next update; once it is gone, the record is
    rebuilt from spec.json and events.jsonl as a lost job and, with `repair`, saved.
    """

    path = folder / "status.json"
    try:
        text = read_text(path)  # retries a file held open for a moment; other errors propagate
    except FileNotFoundError:
        return None
    except UnicodeDecodeError:
        text = ""  # torn bytes that aren't even UTF-8
    try:
        status = json.loads(text.removeprefix("\ufeff"))
    except ValueError:
        status = None
    if isinstance(status, dict):
        return job_record(status)
    if not path.exists():
        return None
    return job_record(_rebuilt_status(folder, repair))


def _rebuilt_status(folder: Path, repair: bool) -> dict[str, Any]:
    spec = read_json(folder / "spec.json", {})
    spec = spec if isinstance(spec, dict) else {}
    runtime = str(spec.get("runtime") or "")
    now = time.time()
    status: dict[str, Any] = {
        "job_id": folder.name, "runtime": runtime or None, **{key: spec.get(key) for key in OVERRIDES}, "continues": None,
        "state": "done", "outcome": LOST, "cwd": spec.get("cwd"), "account": spec.get("account"),
        "assigned_account": spec.get("account"), "created_at": spec.get("created"), "updated_at": now,
        "attempts": [], "warnings": [DAMAGED_NOTE], "damaged": True,
        "message": "the job record was damaged (torn status.json after an unclean shutdown) and its runner is gone",
    }
    if _runner_pid_alive(folder):
        status.update(state="running", outcome=None, warnings=[],
                      message="status.json is unreadable; its runner is still alive and rewrites it on its next update")
        return status
    events = folder / "events.jsonl"
    try:
        status["finished_at"] = events.stat().st_mtime
    except OSError:
        status["finished_at"] = now
    session = _session_from_events(folder, runtime)
    if session:
        status["session_id"] = session
    if repair:
        try:
            if not (folder / DAMAGED_COPY).exists():
                write_private(folder / DAMAGED_COPY, (folder / "status.json").read_bytes())
            write_json(folder / "status.json", status, errors="replace")
        except OSError:
            pass  # rebuilt again on the next read
    return status


def _runner_pid_alive(folder: Path) -> bool:
    """For a job without a readable status: does the runner named in runner.pid still run?

    With no start stamp to compare, a process counts only if it started before the PID
    file was written; a PID reused after a restart belongs to a later process.
    """

    pid = _runner_pid(folder)
    if not pid or not pid_alive(pid):
        return False
    try:
        written = (folder / "runner.pid").stat().st_mtime
    except OSError:
        return False
    started = process_started_at(pid)
    if started is None:
        return time.time() - written < 7 * 3600  # no start time on this OS: trust it while a job could still run
    return started <= written + 2


def _mark_dead_runner(job_id: str, status: dict[str, Any]) -> dict[str, Any]:
    """Mark an active job lost when its runner is gone (read_status's recovery step).

    Shared with list_jobs, which passes the status it already read in its single
    scan instead of opening status.json again through read_status.
    """

    folder = job_dir(job_id)
    if status.get("state") in ACTIVE_STATES:
        pid = status.get("runner_pid") or _runner_pid(folder)
        stale = time.time() - float(status.get("updated_at") or 0) > 15
        message = None
        if pid and stale and not _runner_alive(status, pid):
            message = "the runner process stopped unexpectedly"
        elif status.get("state") == "queued" and not pid and not status.get("stub"):
            # The launcher died after writing the queued record but before recording
            # the runner's pid (or the spawn itself never happened): no runner exists
            # to ever move this job on. Fresh records are left alone (the spawn is the
            # launcher's immediate next step); past the grace period it is lost.
            # Marked stubs (start=False) are exempt: no runner was ever meant to exist.
            try:
                created = float(status.get("created_at") or 0)
            except (TypeError, ValueError):
                created = 0.0
            if created and time.time() - created > QUEUED_LAUNCH_GRACE_SECONDS:
                message = "the runner never started: no runner pid was recorded within the launch grace period"
        if message:
            _stop_orphan(status)
            finished = time.time()
            recovery = {
                "state": "done",
                "outcome": LOST,
                "message": message,
                "finished_at": finished,
                "child_pid": None,
                "child_started": None,
            }
            status.update(recovery)
            try:
                update_status(job_id, **recovery)
            except OSError:
                pass
    return status


def read_status(job_id: str) -> dict[str, Any]:
    status = load_status(job_dir(job_id))
    if not isinstance(status, dict):
        raise ValueError(f"unknown job: {job_id}")
    return _mark_dead_runner(job_id, status)


def _stop_orphan(status: dict[str, Any]) -> None:
    """Kill the worker a dead runner left behind, only with a positive identity match."""

    pid = status.get("child_pid")
    started = status.get("child_started")
    try:
        if pid and started is not None and same_process(int(pid), int(started), require_match=True):
            kill_tree(int(pid))
    except (TypeError, ValueError, OSError, subprocess.SubprocessError):
        pass


def _runner_alive(status: dict[str, Any], pid: Any) -> bool:
    """The job's runner still runs. A PID another process took over (after a crash
    or a reboot) doesn't count: the runner records its start time beside its PID."""

    started = status.get("runner_started") if pid == status.get("runner_pid") else None
    return recorded_process_alive(pid, started)


def _runner_pid(folder: Path) -> int | None:
    try:
        return int((folder / "runner.pid").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def update_status(job_id: str, **fields: Any) -> dict[str, Any]:
    folder = job_dir(job_id)
    status = load_status(folder, repair=False) or {}
    if status.get("damaged") and status.get("state") in ACTIVE_STATES:
        del status["damaged"], status["message"]  # the live runner's stand-in: its own fields replace it
    status.update(fields)
    status["updated_at"] = time.time()
    write_json(folder / "status.json", status, errors="replace")
    return status


def mark_pending(job_id: str) -> None:
    """Record that the job's result waits for delivery. Written before the final status."""

    folder = job_dir(job_id)
    with file_lock(folder / NOTIFY_LOCK):
        if not (folder / NOTIFY_CLAIMED).exists():
            write_text(folder / NOTIFY_PENDING, str(time.time()))


def is_pending(job_id: str) -> bool:
    return (job_dir(job_id) / NOTIFY_PENDING).exists()


def claim_delivery(job_id: str) -> bool:
    """Take the one delivery of a finished result. True only for the first caller.

    Racing callers (the wake-up hook, subagent_wait, subagent_result) take turns
    under notify.lock. The rename alone is not enough: on Windows, callers that
    open notify.pending at the same moment can all rename it, the later ones
    "renaming" notify.claimed to itself. A finished job that never got a marker
    (its runner died) is claimed by creating notify.claimed exclusively.
    """

    folder = job_dir(job_id)
    if not folder.is_dir() or (folder / NOTIFY_CLAIMED).exists():
        return False  # no such job (the lock would create its folder), or delivered already
    try:
        with file_lock(folder / NOTIFY_LOCK):
            return _claim_locked(job_id, folder)
    except TimeoutError:
        return False


def _claim_locked(job_id: str, folder: Path) -> bool:
    try:
        os.rename(folder / NOTIFY_PENDING, folder / NOTIFY_CLAIMED)
        return True
    except FileNotFoundError:
        pass
    except OSError:
        return False  # notify.claimed already exists (Windows refuses to rename over it)
    if (folder / NOTIFY_CLAIMED).exists() or (folder / NOTIFY_PENDING).exists():
        return False
    try:
        if read_status(job_id).get("state") in ACTIVE_STATES:
            return False
        fd = os.open(folder / NOTIFY_CLAIMED, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except (ValueError, OSError):
        return False
    os.close(fd)
    return True


WAIT_FOR_POLL_SECONDS = 1.0
WAIT_FOR_MAX_POLL_SECONDS = 2.0


def wait_for(job_id: str, seconds: float) -> dict[str, Any]:
    """Block up to `seconds` until the job finishes; return its status.

    The poll backs off (1s, then 2s) while the status is unchanged and drops
    back to 1s on any change, so a flip is still seen within
    WAIT_FOR_MAX_POLL_SECONDS and the sleep never overshoots the deadline.
    """

    deadline = time.monotonic() + max(0.0, seconds)
    status = read_status(job_id)
    previous = {key: value for key, value in status.items() if key != "updated_at"}
    delay = WAIT_FOR_POLL_SECONDS
    while status.get("state") in ACTIVE_STATES and time.monotonic() < deadline:
        time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        status = read_status(job_id)
        current = {key: value for key, value in status.items() if key != "updated_at"}
        if current != previous:
            delay = WAIT_FOR_POLL_SECONDS
        else:
            delay = min(delay * 2, WAIT_FOR_MAX_POLL_SECONDS)
        previous = current
    return status


def _read_prefix(path: Path, max_chars: int | None) -> str:
    """At most `max_chars + 1` characters of a file (all of it when `max_chars` is None).

    The extra character is how truncation is detected without reading the rest.
    """

    if not path.exists():
        return ""
    if max_chars is None:
        return read_text(path)
    attempt = 0
    while True:
        try:
            with path.open(encoding="utf-8") as handle:
                return handle.read(max_chars + 1)
        except PermissionError:
            # Windows refuses to open a file for a moment while os.replace swaps it.
            attempt += 1
            if os.name != "nt" or attempt == 20:
                raise
            time.sleep(0.05)


def read_result(job_id: str, max_chars: int | None = 20000) -> dict[str, Any]:
    if max_chars is not None:
        max_chars = max(0, max_chars)  # a negative limit is an empty preview, never "read all"
    status = read_status(job_id)
    path = job_dir(job_id) / "result.md"
    text = _read_prefix(path, max_chars)
    truncated = max_chars is not None and len(text) > max_chars
    if truncated:
        text = text[:max_chars]
    return {
        **status,
        "result": text,
        "result_truncated": truncated,
        "result_path": str(path) if path.exists() else None,
        "events_path": str(job_dir(job_id) / "events.jsonl"),
    }


def _paused_fields(message: str) -> dict[str, Any]:
    now = time.time()
    return {"state": "paused", "outcome": PAUSED, "message": message, "paused_at": now, "finished_at": now}


def pause(job_id: str) -> dict[str, Any]:
    """Stop a running job's worker and keep its conversation, resumable later as a new job.

    Mirrors cancel(): the runner stops itself on the pause marker and records
    the paused state. A job that has no session yet cannot be paused (there is
    no conversation to keep); a finished job is left unchanged.
    """

    status = read_status(job_id)
    if status.get("outcome") == LOST:
        # The runner is gone; read_status already stopped its worker. Record the pause only
        # when a conversation survives to resume; without a session the job stays lost, so
        # feeds never advise resuming a job that cannot be resumed.
        _stop_orphan(status)
        if resume_point(job_id) is None:
            return update_status(
                job_id, state="done", outcome=LOST,
                message="lost (the runner had stopped; no session to pause or resume)",
                paused_at=None, finished_at=time.time(), child_pid=None,
            )
        return update_status(job_id, **_paused_fields("paused (the runner had stopped)"), child_pid=None)
    if status.get("state") not in ACTIVE_STATES:
        return status
    folder = job_dir(job_id)
    if resume_point(job_id) is None:
        raise ValueError(
            f"job {job_id} has no session yet, so it can't be paused: there is no conversation to keep. "
            f"Wait until it has started (`csa peek {job_id}`), or cancel it and start the task again.")
    write_text(folder / "pause", str(time.time()))
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = read_status(job_id)
        if status.get("state") not in ACTIVE_STATES:
            return status
        time.sleep(0.3)
    # The runner didn't react; stop everything ourselves.
    _stop_orphan(status)
    runner_pid = status.get("runner_pid") or _runner_pid(folder)
    if runner_pid and _runner_alive(status, runner_pid):
        kill_tree(int(runner_pid))
    return update_status(job_id, **_paused_fields("paused"), child_pid=None)


def cancel(job_id: str) -> dict[str, Any]:
    status = read_status(job_id)
    if status.get("state") == "paused":
        # Pausing only stopped the worker; cancelling ends the job for good.
        (job_dir(job_id) / "pause").unlink(missing_ok=True)
        return update_status(
            job_id, state="done", outcome=CANCELLED, message="cancelled", paused_at=None,
            finished_at=time.time(), child_pid=None,
        )
    if status.get("outcome") == LOST:
        # The runner is gone; read_status already stopped its worker. Record the cancel.
        _stop_orphan(status)
        return update_status(
            job_id, state="done", outcome=CANCELLED, message="cancelled (the runner had stopped)",
            finished_at=time.time(), child_pid=None,
        )
    if status.get("state") not in ACTIVE_STATES:
        return status
    folder = job_dir(job_id)
    write_text(folder / "cancel", str(time.time()))
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = read_status(job_id)
        if status.get("state") not in ACTIVE_STATES:
            return status
        time.sleep(0.3)
    # The runner didn't react; stop everything ourselves.
    _stop_orphan(status)
    runner_pid = status.get("runner_pid") or _runner_pid(folder)
    if runner_pid and _runner_alive(status, runner_pid):
        kill_tree(int(runner_pid))
    return update_status(job_id, state="done", outcome=CANCELLED, message="cancelled", finished_at=time.time())


def _job_created_at(folder: Path, job_id: str) -> float:
    """A job's stored creation time, for ordering: status.json, then spec.json, then
    the timestamp prefix of the job id (older records), else 0."""

    for name, key in (("status.json", "created_at"), ("spec.json", "created")):
        try:
            record = read_json(folder / job_id / name, {})
            if not isinstance(record, dict):
                continue  # valid JSON of the wrong type: no fields to read, try the next source
            created = float(record.get(key) or 0)
        except (ValueError, TypeError, OSError):
            continue
        if created:
            return created
    try:
        return time.mktime(time.strptime(job_id[:15], "%Y%m%d-%H%M%S"))
    except (ValueError, OverflowError, OSError):
        return 0.0


def owned_jobs(owner: str, legacy_session: str | None = None,
               folders: list[Path] | None = None) -> set[str]:
    """Job ids that belong to the session `owner`: its top-level jobs and all their helpers.

    A job belongs to a session when its spec names it as owner_session. Jobs from before
    csa recorded owners match on `legacy_session` (the host CLI's current session id)
    instead. Reads the session index, so a session with few jobs opens no other folders;
    an index entry marked unknown is checked against its spec directly.
    """

    root = jobs_dir()
    if folders is None:
        folders = [path for path in root.iterdir() if path.is_dir()] if root.is_dir() else []
    index = session_index(folders)
    owned: set[str] = set()
    children: dict[str, list[str]] = {}
    for job_id, entry in index.items():
        if entry.get("parent"):
            children.setdefault(entry["parent"], []).append(job_id)
        found, session = entry.get("owner"), entry.get("session")
        if entry.get("unknown"):
            try:
                spec = read_json(root / job_id / "spec.json", None)
            except (OSError, ValueError):
                spec = None
            if isinstance(spec, dict) and not spec.get("parent_job"):
                found, session = spec.get("owner_session"), spec.get("host_session_id")
        if entry.get("parent") and not entry.get("unknown"):
            continue
        if found == owner or (not found and legacy_session and session == legacy_session):
            owned.add(job_id)
    pending = list(owned)
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in owned:
                owned.add(child)
                pending.append(child)
    return owned


def list_jobs(limit: int = 20, *, resumable_only: bool = False,
              helper_root: str | None = None, owner: str | None = None,
              legacy_session: str | None = None) -> list[dict[str, Any]]:
    """Recent jobs, newest first, with what a caller needs to continue one.

    `continues` names the job a continuation resumed and `continued_by` the newest job that
    resumed this one, so the job to continue is the last one of its chain. With
    `resumable_only`, only stopped jobs (any outcome but success) that have a conversation
    to continue and that no later job continued. With `owner`, only that session's jobs
    and their helpers (see owned_jobs).
    """

    folder = jobs_dir()
    if not folder.is_dir():
        return []
    owned = owned_jobs(owner, legacy_session) if owner else None
    # One scan reads each visible job's status.json once and serves ordering,
    # continued_by (which fundamentally needs every job's continues, even past
    # the limit) and the listed entries. The old code re-read status.json in
    # _job_created_at, again for continued_by, then again via read_status and
    # resume_point for listed jobs, and spec.json twice for listed jobs.
    missing = object()
    specs: dict[tuple[str, bool], Any] = {}

    def spec_of(job_id: str, *, validate: bool) -> Any:
        # validate=True mirrors job_visible (job_dir-checked); False mirrors the
        # direct folder reads _job_created_at and the entry loop used.
        key = (job_id, validate)
        if key not in specs:
            try:
                base = job_dir(job_id) if validate else folder / job_id
                specs[key] = read_json(base / "spec.json", missing)
            except (ValueError, OSError):
                specs[key] = missing
        return specs[key]

    def visible(job_id: str) -> bool:  # job_visible over cached specs
        if helper_root is None:
            return True
        seen = {helper_root}
        current: Any = job_id
        while isinstance(current, str) and current not in seen:
            seen.add(current)
            spec = spec_of(current, validate=True)
            if not isinstance(spec, dict):
                return False
            parent = spec.get("parent_job")
            if parent == helper_root:
                return True
            current = parent
        return False

    def created_of(job_id: str, raw_status: Any) -> float:
        # _job_created_at's sources (status created_at, spec created, id prefix)
        # over the records this scan already read.
        if isinstance(raw_status, dict):
            try:
                created = float(raw_status.get("created_at") or 0)
            except (ValueError, TypeError, OSError):
                created = 0.0
            if created:
                return created
        spec = spec_of(job_id, validate=False)  # read lazily: only without a status stamp
        if isinstance(spec, dict):
            try:
                created = float(spec.get("created") or 0)
            except (ValueError, TypeError, OSError):
                created = 0.0
            if created:
                return created
        try:
            return time.mktime(time.strptime(job_id[:15], "%Y%m%d-%H%M%S"))
        except (ValueError, OverflowError, OSError):
            return 0.0

    statuses: dict[str, Any] = {}
    created: dict[str, float] = {}
    for path in folder.iterdir():
        if owned is not None and path.name not in owned:
            continue
        if path.is_dir() and visible(path.name):
            status = read_json(path / "status.json", missing)
            statuses[path.name] = job_record(status) if isinstance(status, dict) else status
            created[path.name] = created_of(path.name, statuses[path.name])
    # Newest first by the stored numeric created_at; jobs created within the same
    # second (1s timestamp plus a random suffix in the id) must not order by suffix.
    every = sorted(statuses, key=lambda job_id: (created[job_id], job_id), reverse=True)
    visible_set = set(every) if helper_root is not None or owned is not None else None
    continued_by: dict[str, str] = {}
    for job_id in reversed(every):  # oldest first, so the newest continuation wins
        status = statuses[job_id]
        if isinstance(status, dict) and status.get("continues"):
            continued_by[str(status["continues"])] = job_id
    jobs = []
    for job_id in every:
        if len(jobs) >= limit:
            break
        cached = statuses[job_id]
        spec_value = spec_of(job_id, validate=False)
        spec = spec_value if isinstance(spec_value, dict) else {}
        try:
            if isinstance(cached, dict):
                # A parsed status.json is what load_status returns; run the same
                # dead-runner recovery read_status would, on a copy, then reuse
                # both records for the resume point. Anything else (missing,
                # torn, wrong type) takes the original read_status path, which
                # rebuilds a damaged record exactly as before.
                status = _mark_dead_runner(job_id, dict(cached))
                point = None if status.get("state") in ACTIVE_STATES else _resume_point(job_id, status, spec)
            else:
                status = read_status(job_id)
                point = None if status.get("state") in ACTIVE_STATES else resume_point(job_id)
        except ValueError:
            continue
        entry = {key: status.get(key) for key in
                 ("job_id", "runtime", "state", "outcome", "account", "created_at", "cwd", *OVERRIDES, "continues")}
        entry["model"] = spec.get("model")
        entry["task"] = " ".join(str(spec.get("prompt") or "").split())[:100]
        entry["resumable"] = point is not None
        entry["continued_by"] = continued_by.get(job_id)
        previous = entry["continues"]
        if visible_set is not None and (not isinstance(previous, str) or previous not in visible_set):
            entry["continues"] = None
        if status.get("damaged"):
            entry["damaged"] = True
        if resumable_only and (not point or status.get("outcome") == SUCCESS or entry["continued_by"]):
            continue
        jobs.append(entry)
    return jobs


def clean_old_jobs(days: int) -> int:
    config = load_config()
    if any(pool.weekly_jobs is not None for runtime in config.runtimes.values() for pool in runtime.pools):
        days = max(days, 7)  # weekly budgets must keep the records they count
    folder = jobs_dir()
    if not folder.is_dir():
        return 0
    from cli_subagents import spend

    for runtime in RUNTIMES:
        spend.flush(runtime)
    cutoff = time.time() - days * 86400
    removed = 0
    for path in folder.iterdir():
        if not path.is_dir() or path.is_symlink():
            continue
        try:
            status = read_status(path.name)  # a job whose runner died reads as done/lost
        except ValueError:
            status = {}
        if status.get("state") in ACTIVE_STATES:
            continue
        if float(status.get("updated_at") or path.stat().st_mtime) < cutoff:
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed
