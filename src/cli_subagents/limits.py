"""Admission control: decide at job creation whether a job can start now.

All jobs on the machine share `~/.cli-subagents/jobs`, so counting the running jobs there
covers nested subagents and other chat sessions. Nothing here calls a model.

A refusal is one short line that names the cap, where it comes from, and what to do instead.
Caps exist only where the user or a plan preset set them; see plans.py.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
import time
from typing import Any

from cli_subagents import accounts, model_rules, quota, spend
from cli_subagents.account_names import job_record, own_name
from cli_subagents.config import Config, RUNTIMES, RuntimeConfig, jobs_dir, state_dir
from cli_subagents.fsutil import read_json, recorded_process_alive, unlock
from cli_subagents import plans
from cli_subagents.plans import Limits, account_limits, cap_effort, model_allowed

ACTIVE_STATES = ("queued", "starting", "running")
LIMIT = "limit"
STALE_RUNNER_SECONDS = 15
IGNORE_JOBS_OLDER_THAN = 7 * 3600  # a job can run 6 hours at most
NAMES = {"claude": "Claude", "codex": "Codex", "antigravity": "Antigravity", "opencode": "OpenCode"}
WAIT = "wait for one to finish"
OVERRIDE_HINT = (
    "Only if the user explicitly asked for more parallel jobs, start again with override=<their words>; "
    "otherwise ask the user (say how much of the 5-hour window is left) or use the home model if allowed."
)


CONTINUATION_OVERRIDE_HINT = (
    "Only if the user explicitly asked for more parallel jobs, send the follow-up again with override=<their words>; "
    "otherwise ask the user (say how much of the 5-hour window is left)."
)
CONTINUATION_WAITS = (
    "This continues job {job}, so it waits for a free slot instead of being refused ({reason}). "
    "Do not duplicate a queued continuation."
)


MODEL_OVERRIDE = "override_model=<their words> (flag --override-model)"
SOFT_LIMIT_HINT = (" That limit is your user's own rule: only if they asked for exactly this model and effort, "
                   f"start again with {MODEL_OVERRIDE}.")
NO_OVERRIDE = " No override lifts this."


def continue_later(job: str) -> str:
    return (f"This continues job {job}: continue it later (`csa message {job} --watch`, or subagent_message); "
            "if local rules require a fresh worker, follow those instead.")


def continuation_refusal(message: str, job: str) -> str:
    """A refusal of a continuation: same reason, but continue later instead of starting anew."""

    head, _, room = message.partition("\n")
    head = head.replace(OVERRIDE_HINT, CONTINUATION_OVERRIDE_HINT)
    return f"{head} {continue_later(job)}" + (f"\n{room}" if room else "")


def validate_overrides(**words: str | None) -> None:
    for name, value in words.items():
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{name} must be a non-empty string containing the user's own words")


class LimitError(ValueError):
    """A job was refused because a limit is reached. The message says what to do instead."""

    outcome = LIMIT


@dataclass
class Counts:
    total: int = 0
    by_runtime: dict[str, int] = field(default_factory=dict)
    running: dict[tuple[str, str], int] = field(default_factory=dict)  # (runtime, account) -> jobs
    unassigned: dict[str, int] = field(default_factory=dict)  # runtime -> unpinned jobs still waiting for an account

    records: list[tuple[dict, dict]] = field(default_factory=list)
    damaged: list[str] = field(default_factory=list)  # jobs whose status.json could not be parsed

    def on_account(self, runtime: str, account: str) -> int:
        return self.running.get((runtime, own_name(runtime, account)), 0)

    def notes(self) -> list[str]:
        if not self.damaged:
            return []
        return [f"csa found an unreadable status.json in job(s) {', '.join(sorted(self.damaged))}; once a job's "
                "runner is gone, csa marks it lost and it no longer counts toward any cap"]


def _read_text(path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def count_active(now: float | None = None) -> Counts:
    """Count active jobs by runtime and account. A job whose runner died does not count."""

    now = now or time.time()
    counts = Counts()
    folder = jobs_dir()
    if not folder.is_dir():
        return counts
    for path in folder.iterdir():
        if not path.is_dir():
            continue
        status = read_json(path / "status.json")
        if status is None and (path / "status.json").exists():
            from cli_subagents.jobs import load_status  # jobs imports this module

            status = load_status(path)  # a torn file: lost once its runner is gone, never a blocker
            if isinstance(status, dict) and status.get("damaged"):
                counts.damaged.append(path.name)
        if not isinstance(status, dict) or status.get("state") not in ACTIVE_STATES:
            continue
        if (path / "inbox-closed.json").exists():
            continue  # execution ended; final status may still be retrying its write
        if now - float(status.get("created_at") or 0) > IGNORE_JOBS_OLDER_THAN:
            continue
        try:
            pid: int | None = int(_read_text(path / "runner.pid"))
        except ValueError:
            pid = None
        if pid is None:
            # ACCT-23: no (usable) runner.pid — fall back to the runner status.json
            # recorded, validated by its start stamp like the other pid checks.
            # Missing both means the job never started (start=False).
            try:
                pid = int(status.get("runner_pid")) if status.get("runner_pid") else None
            except (TypeError, ValueError, OverflowError):
                pid = None
            if pid is None:
                continue
        started = status.get("runner_started") if status.get("runner_pid") == pid else None
        if now - float(status.get("updated_at") or 0) > STALE_RUNNER_SECONDS and not recorded_process_alive(pid, started):
            continue  # the runner died; its PID may belong to another process by now
        runtime = str(status.get("runtime") or "")
        counts.total += 1
        counts.by_runtime[runtime] = counts.by_runtime.get(runtime, 0) + 1
        spec = read_json(path / "spec.json", {})
        spec = job_record(spec, runtime) if isinstance(spec, dict) else {}
        job_record(status)
        status.setdefault("job_id", path.name)
        counts.records.append((status, spec))
        account = status.get("account") or status.get("assigned_account") or spec.get("account")
        if account:
            key = (runtime, str(account))
            counts.running[key] = counts.running.get(key, 0) + 1
        else:
            counts.unassigned[runtime] = counts.unassigned.get(runtime, 0) + 1
    return counts


def utilization(record: dict[str, Any] | None, now: float, windows: tuple[str, ...] | None = None) -> float | None:
    """Highest share used across the windows still open. None when no usage was recorded.

    With `windows`, only those window names count (the keys of the record's "windows" dict).
    """

    if accounts.cooldown_probe_due(record, now):
        return None  # the probe checks whether the vendor reset these stored figures early
    values = []
    for key, window in ((record or {}).get("windows") or {}).items():
        if windows is not None and key not in windows:
            continue
        if not isinstance(window, dict) or not isinstance(window.get("utilization"), (int, float)):
            continue
        resets = window.get("resets_at")
        if isinstance(resets, (int, float)) and resets <= now:
            continue  # that window has reset since the figure was recorded
        values.append(float(window["utilization"]))
    return max(values) if values else None


@dataclass
class Room:
    """What a runtime can take right now."""

    accounts: list = field(default_factory=list)  # (account, limits) pairs that can take a job, best first
    running: int = 0
    cap: int = 0
    source: str = ""
    cooldown_end: float | None = None
    pool_cooldown_end: float | None = None  # earliest pool cooldown end, when the refusal is pool-sourced
    ceiling_hit: float | None = None  # highest utilization among accounts held back by the ceiling
    model_blocked: bool = False
    allowed_models: list[str] = field(default_factory=list)
    models_source: str = ""
    full: bool = False
    pool: Any = None
    pool_total_hit: bool = False
    pool_full: bool = False
    pool_budget_hit: bool = False
    pool_budget_used: int = 0
    spend_blocked: list = field(default_factory=list)
    spend_passing: int = 0  # accounts that passed the spend and soft-cap checks, busy ones included
    queue_accounts: list = field(default_factory=list)  # eligible accounts whose slots are all busy (best first)
    waitable: int = 0  # accounts passing spend, ceiling and pool checks (free or busy); can eventually serve
    soft_models: bool = False  # the model list that blocks is the user's own rule; override_model passes it
    soft_capped: list = field(default_factory=list)  # (account, usd) over openrouter_weekly_cap_usd
    notes: list[str] = field(default_factory=list)  # warnings for the admission


def _source(limits: Limits) -> str:
    if limits.max_jobs_source == "max_jobs_per_account":
        return f"cap from max_jobs_per_account = {limits.max_jobs}"
    if limits.max_jobs_source == "max_jobs":
        return f"cap from max_jobs = {limits.max_jobs} on the account"
    return f"{limits.max_jobs_source}: {limits.max_jobs} per account; change with max_jobs"


def room(config: Config, runtime_name: str, counts: Counts, *, pinned: str | None, model: str | None,
         now: float, override: str | None = None, override_spend: str | None = None,
         override_model: str | None = None, exclude: set[str] | None = None, effort: str | None = None,
         fresh: bool = True) -> Room:
    runtime = config.runtime(runtime_name)
    usage = accounts.load_usage(runtime_name)
    pool = quota.pool_for(runtime, model)
    ranked, earliest = accounts.ranked_accounts(runtime, pinned=pinned, model=model, now=now, check_model=False,
                                                exclude=exclude, pool=pool, fresh=fresh, effort=effort, lifted=bool(override_model))
    state = quota.pool_state(runtime, counts, now)
    # The earliest pool cooldown end over the same candidates ranked_accounts
    # saw, so a refusal can tell a pool-sourced end from an account-wide one.
    pool_earliest = None
    if pool:
        candidates = [runtime.find(pinned)] if pinned else runtime.worker_accounts()
        pool_earliest = min(
            (until for candidate in candidates
             if candidate is not None and candidate.enabled and candidate.name not in (exclude or set())
             if (until := accounts.pool_cooldown_until(usage.get(candidate.name), pool.name, now)) is not None),
            default=None)
    result = Room(cooldown_end=earliest, pool=pool, pool_cooldown_end=pool_earliest)
    if not override and pool and pool.total is not None and state.totals.get(pool.name, 0) >= pool.total:
        result.pool_total_hit = True
    allowed = []
    for account in ranked:
        limits = account_limits(runtime, account, lifted=bool(override_model))
        if model_allowed(runtime, limits, model):
            allowed.append((account, limits))
        else:
            if model_allowed(runtime, account_limits(runtime, account, lifted=True), model):
                result.soft_models = True
            result.allowed_models = limits.models or []
            result.models_source = limits.models_source or ""
    if ranked and not allowed:
        result.model_blocked = True
        return result
    if not override and pool and allowed and pool.weekly_jobs is not None:
        budget_counts = [state.budget_used(account.name, pool.name) for account, _ in allowed]
        result.pool_budget_hit = all(used >= pool.weekly_jobs for used in budget_counts)
        result.pool_budget_used = min(budget_counts)
    free_total = 0
    for account, limits in allowed:
        if spend.applies(account, passes_soft=bool(override_spend)):
            summary = spend.snapshot(runtime, account, now=now)
            if spend.blocked(account, summary):
                result.spend_blocked.append((account, summary))
                continue
        if account.openrouter_weekly_cap_usd is not None and not override_spend:
            from cli_subagents import openrouter

            used = openrouter.weekly_usage(account, now)
            if used is None:
                result.notes.append(f"could not read the OpenRouter key's weekly spend for '{account.name}'; "
                                    "started without the soft cap check")
            elif used >= account.openrouter_weekly_cap_usd:
                result.soft_capped.append((account, used))
                continue
        result.spend_passing += 1
        used = utilization(usage.get(account.name), now, windows=runtime.usage_ceiling_windows)
        record = usage.get(account.name) or {}
        probe_due = (pool is not None and
            accounts.cooldown_probe_due((record.get("pools") or {}).get(pool.name), now))
        if not override and not probe_due and used is not None and used >= runtime.usage_ceiling:
            result.ceiling_hit = max(result.ceiling_hit or 0.0, used)
            continue
        if pool:
            if not override and pool.weekly_jobs is not None and state.budget_used(account.name, pool.name) >= pool.weekly_jobs:
                continue
            until = accounts.pool_cooldown_until(usage.get(account.name), pool.name, now)
            if until:
                result.cooldown_end = min(result.cooldown_end or until, until)
                result.pool_cooldown_end = min(result.pool_cooldown_end or until, until)
                continue
            if not override and pool.per_account is not None and state.running.get((account.name, pool.name), 0) >= pool.per_account:
                result.pool_full = True
                result.queue_accounts.append(account)  # eligible once a slot frees (ACCT-8)
                continue
            if result.pool_total_hit:
                continue
        running = counts.on_account(runtime_name, account.name)
        result.running += running
        result.cap += limits.max_jobs
        if not result.source:
            result.source = _source(limits)
        # Only a cap the user or a plan set refuses jobs. The plain max_jobs_per_account default
        # keeps its old behaviour: the job starts and waits in the runner for a slot.
        explicit = limits.max_jobs_source != "max_jobs_per_account"
        free = limits.max_jobs - running if explicit and not override else 1 << 20
        if free > 0:
            free_total += free
            result.accounts.append((account, limits))
        else:
            result.queue_accounts.append(account)  # spend-passing but busy; may wait (ACCT-9)
    result.waitable = len(result.accounts) + len(result.queue_accounts)
    if not override and not pinned and result.accounts and free_total <= counts.unassigned.get(runtime_name, 0):
        result.accounts = []  # jobs that already wait for an account will take the free slots
    result.full = not result.accounts and result.cap > 0
    return result


def _available_runtime(runtime_name: str) -> bool:
    """True if the runtime's CLI is installed (an alternative must be usable)."""

    from cli_subagents.config import load_config
    from cli_subagents.runtimes import get_runtime

    try:
        return bool(get_runtime(runtime_name).find_binary(load_config().runtime(runtime_name)))
    except Exception:
        return False


def _alternatives(config: Config, runtime_name: str, counts: Counts, now: float) -> list[str]:
    """Other installed runtimes that could take a job right now."""

    found = []
    for other in RUNTIMES:
        if other == runtime_name or not _available_runtime(other):
            continue
        runtime = config.runtime(other)
        if runtime.max_jobs and counts.by_runtime.get(other, 0) >= runtime.max_jobs:
            continue
        cap, _left = quota.room_cap(runtime, now)
        if cap is not None and counts.by_runtime.get(other, 0) >= cap:
            continue
        try:
            if room(config, other, counts, pinned=None, model=None, now=now).accounts:
                found.append(other)
        except ValueError:
            continue
    return found


def _tail(found: list[str], wait: str) -> str:
    if found:
        return f"Start this with runtime {' or '.join(found)}, or {wait}."
    if wait == WAIT:
        return "Wait for one to finish, then start this again."
    return f"{wait[0].upper()}{wait[1:]}."


def _refusal(config: Config, message: str, *, overridable: bool = True,
             model: str | None = None, model_runtime: str | None = None) -> LimitError:
    """The refusal with the one-line "Room: ..." summary under it, when usage is known."""

    from cli_subagents import usage_view

    if overridable:
        message += " " + OVERRIDE_HINT
    try:
        line = usage_view.room_line(config, model=model, model_runtime=model_runtime)
    except Exception:
        line = ""
    return LimitError(f"{message}\n{line}" if line else message)


@dataclass
class Admission:
    account: str | None = None  # best eligible account right now (the runner leases its own)
    effort: str | None = None
    warnings: list[str] = field(default_factory=list)


def _suffix_problem(runtime: RuntimeConfig, runtime_name: str, model: str | None,
                    effort: str | None, limits: Limits) -> str | None:
    """Refusal line when a suffixed Antigravity model cannot run within this account's cap.

    The suffix is the model's real effort (agy takes no `--effort` beside it), so a cap
    below it must rewrite the id to a plausible level the account also allows; a cap at
    minimal/xhigh cannot be rewritten safely and refuses (ACCT-6 follow-up).
    """

    if runtime_name != "antigravity" or not model:
        return None
    suffix = plans.effort_suffix(model)
    if not suffix:
        return None
    capped = cap_effort(effort, limits)
    hint = SOFT_LIMIT_HINT if limits.soft and limits.max_effort_source == "max_effort" else NO_OVERRIDE
    if plans.suffix_cap_problem(model, capped):
        return (f"Model '{model}' runs at fixed effort '{suffix}'; lowering it to '{capped}' "
                f"would need a rewritten model id that may not exist "
                f"(account effort cap from {limits.max_effort_source}). Use a lower-effort model variant.{hint}")
    if capped in plans.REWRITABLE_EFFORTS and plans.EFFORTS.index(suffix) > plans.EFFORTS.index(capped):
        rewritten = plans.replace_effort_suffix(model, capped)
        if not model_allowed(runtime, limits, rewritten):
            return (f"Model '{model}' runs at fixed effort '{suffix}'; at this account's effort cap it would run "
                    f"as '{rewritten}', which the account does not allow. Use a lower-effort model variant.{hint}")
    return None


def _account_problem(config: Config, runtime: RuntimeConfig, runtime_name: str, model: str | None,
                     effort: str | None, limits: Limits, *, checked: bool) -> str | None:
    """Why this account can't run the pair: its effort cap would need another model ID, or break a rule.

    `checked`: skip the user's model rules (they let this start through already).
    """

    found = _suffix_problem(runtime, runtime_name, model, effort, limits)
    if found or checked:
        return found
    return model_rules.lowered_problem(config.model_rules, runtime_name, model, effort, cap_effort(effort, limits),
                                       limits.max_effort_source)


def acquire_execution_slots(config: Config, runtime_name: str, model: str | None = None,
                            *, override: str | None = None, pinned: str | None = None,
                            exclude: Collection[str] = ()) -> list | None:
    """Lease the global and runtime caps at execution, including jobs admitted to queue.

    These slots join the account lease, so its owner tracking and cleanup cover
    them too. Waiting jobs hold no slots and cannot keep each other queued forever.

    A slot is taken even where no cap is enabled yet (ACCT-12): the lease's owner
    record then shows a later-enabled cap that this worker is already running.
    """

    runtime = config.runtime(runtime_name)
    room_cap, _ = quota.room_cap(runtime, time.time(), model, pinned=pinned, exclude=exclude)
    runtime_caps = [cap for cap in (runtime.max_jobs, room_cap) if cap is not None]
    caps = [("global", config.max_jobs), (runtime_name, min(runtime_caps) if runtime_caps else None)]
    slots = []
    try:
        for name, cap in caps:
            slot = accounts._take_capped_slot(state_dir() / "leases" / "execution" / name,
                                              cap if cap is not None else 1 << 30, override=bool(override))
            if slot is None:
                return None
            slots.append(slot)
        result, slots = slots, []
        return result
    finally:
        for handle, _path in slots:
            unlock(handle)


def admit(
    config: Config,
    runtime_name: str,
    *,
    account: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    override: str | None = None,
    override_spend: str | None = None,
    override_model: str | None = None,
    now: float | None = None,
    continuation: str | None = None,
    exclude: set[str] | None = None,
) -> Admission:
    """Raise LimitError if the job can't start now; else say which account is expected to take it.

    A `continuation` (the job id it resumes) is never refused by a job cap: it waits in the
    runner for a free slot, like `when_full = "queue"`. Unpinned Antigravity continuations also
    delegate cooldown waits to the runner. The usage ceiling, budgets, model and spend rules still apply.
    """

    from cli_subagents import usage_view

    validate_overrides(override=override, override_spend=override_spend, override_model=override_model)
    before_refresh = now or time.time()
    runtime = config.runtime(runtime_name)
    model, effort = plans.normalize_model(runtime_name, model, effort)  # ACCT-6: suffix efforts count here too
    if runtime_name == "codex":
        usage_view.refresh_codex(config)  # reads local files only
    elif runtime_name == "antigravity":
        usage_view.refresh_antigravity(runtime)
    elif runtime_name == "claude":
        usage_view.refresh_claude(config)  # X-1: throttled (180s cache), merges into the stored record
    # A weekly reading obtained during the refresh must not look future-dated.
    now = time.time() if now is None and runtime.account_order == "first_reset" else before_refresh
    counts = count_active(now)
    queue = runtime.when_full == "queue" and not override
    continuing = bool(continuation) and not override
    waits: list[str] = []
    name = NAMES.get(runtime_name, runtime_name)
    if continuing and not queue:
        if config.max_jobs and counts.total >= config.max_jobs:
            waits.append(f"csa's global limit, {counts.total} of {config.max_jobs} running")
        if runtime.max_jobs and counts.by_runtime.get(runtime_name, 0) >= runtime.max_jobs:
            waits.append(f"{name} limit, {counts.by_runtime.get(runtime_name, 0)} of {runtime.max_jobs} running")
    elif not queue and not override:
        if config.max_jobs and counts.total >= config.max_jobs:
            raise _refusal(config,
                f"csa is at its global limit: {counts.total} of {config.max_jobs} subagents running "
                f"(max_jobs in config.toml). {_tail([], WAIT)}",
                model=model, model_runtime=runtime_name,
            )
        running = counts.by_runtime.get(runtime_name, 0)
        if runtime.max_jobs and running >= runtime.max_jobs:
            found = _alternatives(config, runtime_name, counts, now)
            raise _refusal(config,
                f"{name} is at its limit: {running} of {runtime.max_jobs} subagents running "
                f"(max_jobs under [{runtime_name}]). {_tail(found, WAIT)}",
                model=model, model_runtime=runtime_name,
            )
    cap, left = quota.room_cap(runtime, now, model, pinned=account, exclude=exclude or ())
    running = counts.by_runtime.get(runtime_name, 0)
    if continuing and cap is not None and running >= cap:
        waits.append(f"max_jobs_by_room allows {cap} at a time, {running} running")
    elif not override and cap is not None and running >= cap:
        found = _alternatives(config, runtime_name, counts, now)
        detail = f"has {left:g}% of its quota left" if left is not None else "has no quota data"
        tail = (f"Run this on {' or '.join(NAMES[other] for other in found)}, or {WAIT}."
                if found else "Wait for quota to reset or a running job to finish.")
        raise _refusal(config, f"{name} {detail}, so {cap} jobs at a time (max_jobs_by_room); {running} are running. {tail}",
                       model=model, model_runtime=runtime_name)
    current = room(config, runtime_name, counts, pinned=account, model=model, now=now, override=override,
                   override_spend=override_spend, override_model=override_model, exclude=exclude,
                   effort=effort, fresh=not continuation)
    admission = Admission(effort=effort)

    def problem_on(limits: Limits) -> str | None:
        return _account_problem(config, runtime, runtime_name, model, effort, limits,
                                checked=bool(override_model or continuation))

    admission.warnings += counts.notes()
    if current.accounts and not waits:
        # ACCT-6 follow-up: skip accounts whose effort cap cannot serve a suffixed model.
        compatible = [(cand, cand_limits) for cand, cand_limits in current.accounts
                      if problem_on(cand_limits) is None]
        if not compatible:
            first, first_limits = current.accounts[0]
            raise _refusal(config, problem_on(first_limits) or "",
                           overridable=False, model=model, model_runtime=runtime_name)
        chosen, limits = compatible[0]
        admission.account = chosen.name
        capped = cap_effort(effort, limits)
        if capped != effort:
            admission.warnings.append(
                f"effort lowered from {effort} to {capped} ({chosen.name}: {limits.max_effort_source})"
            )
        admission.effort = capped
        admission.warnings += current.notes
        return admission
    if current.model_blocked:
        found = [] if account else _alternatives(config, runtime_name, counts, now)
        listed = ", ".join(current.allowed_models)
        raise _refusal(config,
            f"No {runtime_name} account allows model '{model or runtime.default_model}' "
            f"(allowed: {listed}; from {current.models_source}). {_tail(found, 'use one of those models')}"
            + (SOFT_LIMIT_HINT if current.soft_models else NO_OVERRIDE),
            overridable=False, model=model, model_runtime=runtime_name,
        )
    # ACCT-9: a spend refusal only when no candidate passes the spend checks; a
    # spend-passing but busy account stays eligible to queue on.
    if (current.spend_blocked or current.soft_capped) and not current.spend_passing:
        from cli_subagents import openrouter

        # Each names its own way out: the generic hint is about parallel jobs.
        raise _refusal(config, " ".join([*(spend.refusal(account, summary) for account, summary in current.spend_blocked),
                                         *(openrouter.refusal(account, used) for account, used in current.soft_capped)]),
                       overridable=False, model=model, model_runtime=runtime_name)
    if current.pool_budget_hit:
        pool = current.pool
        found = [] if account else _alternatives(config, runtime_name, counts, now)
        tail = "Use Opus instead." if "claude" in found else _tail(found, "try again after the weekly budget resets")
        where = f"account '{account}'" if account else "every account"
        raise _refusal(config, f"{pool.name.capitalize()} budget used up: {current.pool_budget_used} of {pool.weekly_jobs} jobs this week on {where} (weekly_jobs in pool {pool.name}). {tail}",
                       model=model, model_runtime=runtime_name)
    where = f"{name} account '{account}'" if account else name
    found = [] if account else _alternatives(config, runtime_name, counts, now)
    # ACCT-10: ceiling and cooldown refusals come before any capacity wait, so a pinned
    # continuation never waits its way past a 99% window. Unpinned, they refuse only when
    # no candidate can eventually serve (mirrors the ACCT-9 spend rule): another account
    # over the ceiling or cooling does not block queueing on an eligible busy one.
    if current.ceiling_hit is not None and (account or not current.waitable):
        raise _refusal(config,
            f"{where} is at {round(current.ceiling_hit * 100)}% of its usage window "
            f"(usage_ceiling {round(runtime.usage_ceiling * 100)}%). {_tail(found, 'try again after the window resets')}",
            model=model, model_runtime=runtime_name,
        )
    if current.cooldown_end and (account or not current.waitable):
        if continuation and runtime_name == "antigravity" and not account:
            return admission  # the runner checks the conversation's cache before waiting for its owner
        until = time.strftime("%H:%M", time.localtime(current.cooldown_end))
        pool_sourced = (current.pool is not None and current.pool_cooldown_end is not None
                        and current.cooldown_end == current.pool_cooldown_end)
        pool_part = f" (pool {current.pool.name})" if pool_sourced else ""
        raise _refusal(config, f"{where}{pool_part} is at its usage limit until {until}. {_tail(found, f'try again after {until}')}{NO_OVERRIDE}",
                       overridable=False, model=model, model_runtime=runtime_name)
    if queue:
        # ACCT-8: assign the best pool-eligible account so the queued job's weekly
        # start is reserved on it (persisted as assigned_account by jobs.py).
        if current.pool is not None and current.pool.weekly_jobs is not None and current.queue_accounts:
            assigned = next((cand for cand in current.queue_accounts
                             if problem_on(account_limits(runtime, cand, lifted=bool(override_model))) is None), None)
            if assigned is None:
                first = current.queue_accounts[0]
                raise _refusal(config, problem_on(account_limits(runtime, first, lifted=bool(override_model))) or "",
                               overridable=False, model=model, model_runtime=runtime_name)
            admission.account = assigned.name
        return admission  # the runner waits for a free slot
    if continuing and (waits or current.pool_total_hit or current.pool_full or current.full):
        if current.pool_total_hit or current.pool_full:
            waits.append(f"pool {current.pool.name} is full")
        elif current.full:
            waits.append(f"{current.running} of {current.cap} running ({current.source})")
        admission.warnings.append(CONTINUATION_WAITS.format(job=continuation, reason="; ".join(waits)))
        return admission  # the runner waits for a free slot
    if current.pool_total_hit or current.pool_full:
        pool = current.pool
        if current.pool_total_hit:
            detail = f"{pool.total} jobs across accounts (total in pool {pool.name})"
        else:
            detail = f"{pool.per_account} jobs per account (per_account in pool {pool.name})"
        raise _refusal(config, f"{pool.name.capitalize()} is at its limit: {detail}. {_tail(found, WAIT)}",
                       model=model, model_runtime=runtime_name)
    if current.full:
        tail = _tail(found, WAIT)
        if account:
            tail = "Omit account to let csa pick another, or wait for one to finish."
        raise _refusal(config,
            f"{where} is at its limit: {current.running} of {current.cap} subagents running ({current.source}). {tail}",
            model=model, model_runtime=runtime_name,
        )
    return admission  # no accounts at all: the runner reports that as before
