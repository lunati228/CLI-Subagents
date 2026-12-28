"""Optional quota steps and model pools. All figures come from local records."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import time
from typing import Any

from cli_subagents.account_names import job_record, own_name
from cli_subagents.config import QuotaPool, RuntimeConfig, jobs_dir
from cli_subagents.fsutil import read_json
from cli_subagents.plans import account_limits, model_allowed, normalize_model

WEEK = 7 * 86400


def pool_for(runtime: RuntimeConfig, model: str | None) -> QuotaPool | None:
    chosen, _ = normalize_model(runtime.runtime, model or runtime.default_model)
    if not chosen:
        return None
    return next((pool for pool in runtime.pools if any(fnmatchcase(chosen, glob) for glob in pool.models)), None)


def job_pool(runtime: RuntimeConfig, status: dict, spec: dict) -> str | None:
    if "pool" in status:
        return str(status["pool"]) if status.get("pool") else None
    if not spec.get("model"):
        return None  # never recompute a pool from the runtime's default model
    pool = pool_for(runtime, spec.get("model"))
    return pool.name if pool else None


def room_cap(runtime: RuntimeConfig, now: float, model: str | None = None,
             pinned: str | None = None, *, exclude: Collection[str] = ()) -> tuple[int | None, float | None]:
    """Cap and best remaining percent on regular, eligible accounts; unknown uses the top step.

    Only the windows in usage_ceiling_windows count, when it is set (a plan with no 5-hour limit
    counts its weekly window alone).

    A job pinned to one account is judged by that account alone, fallback accounts included:
    a free fallback account with room must not inherit the main account's empty week.
    """

    from cli_subagents import accounts
    from cli_subagents.limits import utilization

    if not runtime.max_jobs_by_room:
        return None, None
    usage = accounts.load_usage(runtime.runtime)
    remaining = []
    for account in runtime.worker_accounts() if pinned is None else [runtime.find(pinned)]:
        if account is None or account.name in exclude:
            continue
        if (pinned is None and account.fallback) or not model_allowed(runtime, account_limits(runtime, account), model):
            continue
        record = usage.get(account.name)
        if accounts.cooldown_until(record, now):
            continue
        pool = pool_for(runtime, model)
        if accounts.cooldown_probe_due(record, now) or (pool and
                accounts.cooldown_probe_due(((record or {}).get("pools") or {}).get(pool.name), now)):
            return int(runtime.max_jobs_by_room[0][1]), None  # probe the old full usage figures
        if pool and accounts.pool_cooldown_until(record, pool.name, now):
            continue  # ACCT-11: a pool-cooled account's room does not count for this pool
        used = utilization(record, now, windows=runtime.usage_ceiling_windows)
        if used is not None:
            remaining.append(round(max(0.0, min(100.0, (1 - used) * 100)), 10))
    left = max(remaining) if remaining else None
    if left is None:
        return int(runtime.max_jobs_by_room[0][1]), None
    for threshold, cap in runtime.max_jobs_by_room:
        if left > threshold:
            return int(cap), left
    return int(runtime.max_jobs_by_room[-1][1]), left


@dataclass
class PoolState:
    runtime: str = ""
    running: dict[tuple[str, str], int] = field(default_factory=dict)
    totals: dict[str, int] = field(default_factory=dict)
    executing: dict[tuple[str, str], int] = field(default_factory=dict)
    executing_totals: dict[str, int] = field(default_factory=dict)
    weekly: dict[tuple[str, str], int] = field(default_factory=dict)
    reserved: dict[tuple[str, str], int] = field(default_factory=dict)

    def budget_used(self, account: str, pool: str) -> int:
        key = (own_name(self.runtime, account), pool)
        return self.weekly.get(key, 0) + self.reserved.get(key, 0)


def pool_state(runtime: RuntimeConfig, counts: Any, now: float, exclude_job: str | None = None) -> PoolState:
    """Count jobs once per account and pool, including every account used during failover.

    Active jobs that have not made an attempt reserve a weekly start. Finished jobs
    count only if they started. Refused jobs never count.
    """

    state = PoolState(runtime=runtime.runtime)
    if not runtime.pools:
        return state
    active = {status["job_id"]: (status, spec) for status, spec in counts.records
              if status.get("runtime") == runtime.runtime and status.get("job_id") != exclude_job}
    started: dict[str, set[tuple[str, str]]] = {}
    folder = jobs_dir()
    for path in folder.iterdir() if folder.is_dir() else []:
        if not path.is_dir() or path.name == exclude_job:
            continue
        status = read_json(path / "status.json")
        if not isinstance(status, dict) or status.get("runtime") != runtime.runtime or status.get("outcome") in ("refused", "limit"):
            continue
        spec = read_json(path / "spec.json", {})
        if not isinstance(spec, dict):
            spec = {}
        job_record(status)
        job_record(spec, runtime.runtime)
        pool = job_pool(runtime, status, spec)
        entries = status.get("attempts") or []
        if not entries and status.get("account") and status.get("state") in ("running", "done") and status.get("started_at"):
            entries = [status]
        earliest: dict[tuple[str, str], float] = {}
        for attempt in entries:
            when = attempt.get("started_at")
            account = attempt.get("account")
            attempt_pool = attempt.get("pool") or pool
            if (not attempt.get("before_start") and account and attempt_pool and isinstance(when, (int, float))
                    and attempt.get("outcome") not in ("refused", "limit")):
                key = (str(account), str(attempt_pool))
                earliest[key] = min(earliest.get(key, when), when)
        # ACCT-33: the week cutoff judges a job's first start on that account/pool,
        # not a later follow-up attempt.
        keys = {key for key, when in earliest.items() if now - WEEK < when <= now}
        started[path.name] = keys
        for key in keys:
            state.weekly[key] = state.weekly.get(key, 0) + 1
    for job_id, (status, spec) in active.items():
        pool = job_pool(runtime, status, spec)
        if not pool:
            continue
        state.totals[pool] = state.totals.get(pool, 0) + 1
        if status.get("state") == "running":
            state.executing_totals[pool] = state.executing_totals.get(pool, 0) + 1
        account = status.get("account") or status.get("assigned_account") or spec.get("account")
        if account:
            key = (str(account), pool)
            state.running[key] = state.running.get(key, 0) + 1
            if status.get("state") == "running":
                state.executing[key] = state.executing.get(key, 0) + 1
            if key not in started.get(job_id, set()):
                state.reserved[key] = state.reserved.get(key, 0) + 1
    return state


def pool_report(runtime: RuntimeConfig, account: str, state: PoolState, record: dict, now: float) -> list[dict]:
    from cli_subagents import accounts

    reports = []
    for pool in runtime.pools:
        key = (account, pool.name)
        running, weekly = state.running.get(key, 0), state.weekly.get(key, 0)
        text = f"{pool.name.capitalize()}: {running} running"
        if pool.per_account is not None:
            text += f" of {pool.per_account}"
        if pool.weekly_jobs is not None:
            text += f", {weekly} of {pool.weekly_jobs} this week"
        until = accounts.pool_cooldown_until(record, pool.name, now)
        if until:
            text += f", cooling down until {time.strftime('%Y-%m-%d %H:%M', time.localtime(until))}"
        data = {"name": pool.name, "models": pool.models, "running_jobs": running,
                "weekly_started": weekly, "weekly_reserved": state.reserved.get(key, 0), "state": text}
        for field_name in ("per_account", "total", "weekly_jobs", "cooldown_minutes"):
            value = getattr(pool, field_name)
            if value is not None:
                data[field_name] = value
        data["total_running"] = state.totals.get(pool.name, 0)
        if pool.total is not None:
            data["state"] += f", {data['total_running']} of {pool.total} across accounts"
        if until:
            data["cooldown_until"] = until
        reports.append(data)
    return reports
