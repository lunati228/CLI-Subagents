"""Persistent per-attempt spend and atomic reservations for account budgets.

The ledger lives outside job folders so retention cannot replenish an allowance.
Unknown costs consume the granted budget; we deliberately do not guess prices
from stream tokens (models, caching and provider billing can differ).

An account with soft_spend_caps only has its starts refused: its jobs get no
budget from the caps, so an unknown cost counts as the account's average attempt.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
from typing import Any

from cli_subagents.config import NAME_RE, Account, RuntimeConfig, jobs_dir, load_config, state_dir
from cli_subagents.fsutil import file_lock, process_start_time, read_text, same_process, write_json
from cli_subagents.plans import MONEY_WORDS
from cli_subagents.runtimes.base import AttemptResult

MIN_BUDGET_USD = 1.0


def configured(account: Account) -> bool:
    return account.spend_cap_usd is not None or bool(account.spend_caps)


def _caps(account: Account) -> list[tuple[float, str]]:
    if account.spend_caps:
        return [(cap.amount_usd, cap.window) for cap in account.spend_caps]
    return [(account.spend_cap_usd, account.spend_period)] if account.spend_cap_usd is not None else []


class SpendLimitError(ValueError):
    """A spend limit is binding; override passes it only on an account with soft_spend_caps."""


def applies(account: Account, *, passes_soft: bool) -> bool:
    """Whether the account's caps can refuse this attempt.

    `passes_soft`: the user's override names the money (plans.words_name_money), or the job already runs on the account.
    """

    return configured(account) and not (account.soft_spend_caps and passes_soft)


def blocked(account: Account, summary: dict[str, Any]) -> bool:
    """Whether the caps leave no room for a new attempt."""

    remaining = round(summary["remaining_usd"], 6)
    return remaining <= 0 if account.soft_spend_caps else remaining < MIN_BUDGET_USD


def _name(runtime: RuntimeConfig | str) -> str:
    return runtime.runtime if isinstance(runtime, RuntimeConfig) else runtime


def _runtime_config(runtime: RuntimeConfig | str) -> RuntimeConfig | None:
    if isinstance(runtime, RuntimeConfig):
        return runtime
    try:
        return load_config().runtime(runtime)
    except Exception:
        return None


def _account_key(account: Account) -> str:
    """Stable identifier for an account across renames, derived from its canonical home folder."""

    try:
        resolved = account.home.expanduser().resolve()
    except OSError:
        resolved = Path(os.path.abspath(os.path.expanduser(str(account.home))))
    norm = os.path.normcase(os.path.normpath(str(resolved)))
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def _entry_matches_account(entry: dict[str, Any], account: Account, account_id: str) -> bool:
    stored_id = entry.get("account_id")
    if isinstance(stored_id, str) and stored_id:
        return stored_id == account_id
    return entry.get("account") == account.name or entry.get("account") in account.aliases


def _path(runtime: RuntimeConfig | str):
    return state_dir() / f"{_name(runtime)}-spend.json"


def _cost(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _load(runtime: RuntimeConfig | str) -> dict[str, Any]:
    path = _path(runtime)
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "attempts": {}}
    except (ValueError, UnicodeError) as exc:
        raise SpendLimitError(f"Cannot read spend ledger {path}; repair it before starting capped jobs") from exc
    if not isinstance(ledger, dict) or ledger.get("version") != 1 or not isinstance(ledger.get("attempts"), dict):
        raise SpendLimitError(f"Invalid spend ledger {path}; repair it before starting capped jobs")
    for key, entry in ledger["attempts"].items():
        valid = isinstance(entry, dict)
        if valid:
            valid = (isinstance(entry.get("account"), str) and NAME_RE.fullmatch(entry["account"])
                     and (entry.get("account_id") is None or isinstance(entry.get("account_id"), str))
                     and entry.get("state") in ("reserved", "settled")
                     and type(entry.get("before_start")) is bool
                     and type(entry.get("started_at")) in (int, float) and _cost(entry["started_at"]) is not None)
        if valid and entry["state"] == "settled":
            valid = type(entry.get("ended_at")) in (int, float) and _cost(entry["ended_at"]) is not None
        if valid:
            valid = all(entry.get(field) is None or (type(entry[field]) in (int, float) and _cost(entry[field]) is not None)
                        for field in ("cost_usd", "budget_usd"))
        if not valid:
            raise SpendLimitError(f"Invalid attempt {key!r} in spend ledger {path}; repair it before starting capped jobs")
    return ledger


def _time(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).timestamp()


def period(account: Account, now: float, window: str | None = None) -> tuple[float, float | None]:
    """UTC calendar bounds, with an optional later accounting start."""

    date = datetime.fromtimestamp(now, timezone.utc)
    midnight = date.replace(hour=0, minute=0, second=0, microsecond=0)
    window = window or account.spend_period
    rolling = re.fullmatch(r"([1-9][0-9]*)(h|d)", window)
    if rolling:
        seconds = int(rolling[1]) * (3600 if rolling[2] == "h" else 86400)
        begin, end = date - timedelta(seconds=seconds), None
    elif window == "day":
        begin, end = midnight, midnight + timedelta(days=1)
    elif window == "week":
        begin = midnight - timedelta(days=midnight.weekday())
        end = begin + timedelta(days=7)
    elif window == "month":
        begin = midnight.replace(day=1)
        end = begin.replace(year=begin.year + 1, month=1) if begin.month == 12 else begin.replace(month=begin.month + 1)
    elif window == "total":
        begin, end = datetime(1970, 1, 1, tzinfo=timezone.utc), None
    else:
        raise SpendLimitError(f"Unknown spend window {window!r}")
    start = begin.timestamp()
    if account.spend_since:
        start = max(start, _time(account.spend_since))
    return start, end.timestamp() if end else None


def _import_attempts(runtime: RuntimeConfig | str, ledger: dict[str, Any], now: float) -> bool:
    """Import existing history idempotently, including records from older csa versions."""

    changed = False
    runtime_cfg = _runtime_config(runtime)
    for path in jobs_dir().glob("*/status.json"):
        try:
            status = json.loads(read_text(path))
        except FileNotFoundError:
            continue  # normal retention may have removed an already-persisted job
        except (ValueError, UnicodeError):
            # A torn record (an unclean shutdown) must not block every capped job. Every attempt is
            # reserved in this ledger before it runs (and settled into it when it ends), _recover settles a
            # dead reservation at its whole grant, and older history was imported by earlier snapshots, so
            # the rebuilt record (lost, no attempts) adds nothing. Only a pre-ledger record torn before any
            # snapshot imported it would go uncounted.
            from cli_subagents.jobs import load_status  # jobs imports this module through limits

            status = load_status(path.parent)
            if status is None:
                continue
        if not isinstance(status, dict) or status.get("runtime") != _name(runtime):
            continue
        attempts = [attempt for attempt in (status.get("attempts") or []) if isinstance(attempt, dict) and attempt.get("account")]
        if not attempts:
            job_account = status.get("account")
            job_cost = _cost(status.get("cost_usd"))
            finished = _cost(status.get("finished_at") or status.get("updated_at") or status.get("started_at"))
            prefix = f"{path.parent.name}:"
            if (status.get("state") not in ("queued", "starting", "running")
                    and isinstance(job_account, str) and NAME_RE.fullmatch(job_account)
                    and (job_cost is not None or status.get("started_at"))
                    and not any(existing.startswith(prefix) for existing in ledger["attempts"])):
                acct_obj = runtime_cfg.find(job_account) if runtime_cfg else None
                started = _cost(status.get("started_at") or status.get("created_at") or finished) or now
                ledger["attempts"][f"{path.parent.name}:job"] = {
                    "account": job_account,
                    "account_id": _account_key(acct_obj) if acct_obj else None,
                    "state": "settled",
                    "started_at": started,
                    "ended_at": finished if finished is not None else now,
                    "cost_usd": job_cost,
                    "budget_usd": _cost(status.get("budget_usd")),
                    "before_start": False,
                }
                changed = True
            continue
        for index, attempt in enumerate(status.get("attempts") or []):
            if not isinstance(attempt, dict) or not attempt.get("account"):
                continue
            key = f"{path.parent.name}:{index}"
            previous = ledger["attempts"].get(key)
            # A terminal ledger write is authoritative. Import only legacy records or
            # recover a reservation after a runner died before its settlement write.
            if previous and previous.get("state") == "settled":
                continue
            if previous and (same_process(previous.get("runner_pid"), previous.get("runner_started"))
                             or same_process(previous.get("worker_pid"), previous.get("worker_started"))):
                continue  # only the live owner can atomically settle its reservation
            entry = dict(previous or {})
            ended = attempt.get("ended_at")
            if not ended and status.get("state") not in ("queued", "starting", "running"):
                # ACCT-14: a missing attempt ended_at on a terminal job settles the
                # previous reservation at the job's finished_at, not at read time;
                # the reserved grant is preserved, so the charge stays conservative.
                ended = status.get("finished_at") or status.get("updated_at") or now
            if previous and not ended:
                continue  # still running: leave the reservation to its owner/_recover
            acct_obj = runtime_cfg.find(attempt["account"]) if runtime_cfg else None
            entry.update(
                account=attempt["account"],
                account_id=entry.get("account_id") or (_account_key(acct_obj) if acct_obj else None),
                state="settled" if ended else "reserved",
                started_at=_cost(attempt.get("started_at") or attempt.get("attempted_at") or status.get("created_at")) or now,
                ended_at=(_cost(ended) if _cost(ended) is not None else now) if ended else None,
                cost_usd=_cost(attempt.get("cost_usd")),
                budget_usd=_cost(attempt.get("budget_usd", attempt.get("max_budget_usd"))) if not previous else previous.get("budget_usd"),
                before_start=attempt.get("before_start") is True,
            )
            if not ended:
                entry.update(runner_pid=status.get("runner_pid"), runner_started=status.get("runner_started"),
                             worker_pid=status.get("child_pid"), worker_started=status.get("child_started"))
            ledger["attempts"][key] = entry
            changed = True
    return changed


def _backfill_account_ids(runtime: RuntimeConfig | str, ledger: dict[str, Any]) -> bool:
    """Attach stable account_id to legacy name-keyed entries when their account is configured."""

    runtime_cfg = _runtime_config(runtime)
    if runtime_cfg is None:
        return False
    changed = False
    for entry in ledger["attempts"].values():
        if entry.get("account_id"):
            continue
        acct = runtime_cfg.find(str(entry.get("account") or ""))
        if acct is not None:
            entry["account_id"] = _account_key(acct)
            changed = True
    return changed


def _recover(ledger: dict[str, Any], now: float) -> bool:
    changed = False
    for entry in ledger["attempts"].values():
        if entry.get("state") != "reserved":
            continue
        if same_process(entry.get("runner_pid"), entry.get("runner_started")):
            continue
        if same_process(entry.get("worker_pid"), entry.get("worker_started")):
            continue
        # A runner may die just after spawning its worker. Keep the entire grant
        # debited even if no cost or worker PID ever reached disk.
        entry.update(state="settled", ended_at=now, cost_usd=None)
        changed = True
    return changed


def _typical_cost(ledger: dict[str, Any], account: Account, account_id: str) -> float:
    """What an attempt without a cost counts as under soft caps: the account's average, at least $1."""

    costs = [cost for entry in ledger["attempts"].values()
             if _entry_matches_account(entry, account, account_id)
             and not entry.get("before_start") and (cost := _cost(entry.get("cost_usd"))) is not None]
    return max(MIN_BUDGET_USD, sum(costs) / len(costs) if costs else 0.0)


def _amount(entry: dict[str, Any], account: Account, typical: float | None = None) -> float:
    """USD an attempt counts for. `typical` is set for soft caps only (see _typical_cost)."""

    cost = _cost(entry.get("cost_usd"))
    if cost is not None:
        return cost
    if entry.get("before_start"):
        return 0.0
    budget = _cost(entry.get("budget_usd"))
    if typical is not None:
        if entry.get("state") == "reserved":
            # Only job_budget_usd bounds a running job here. Any other grant is a leftover from hard caps.
            return budget if budget is not None and account.job_budget_usd is not None else 0.0
        return typical if budget is None else min(typical, budget)
    # Old costless attempts have no saved grant. A newly added cap must fail
    # closed for that unknown spend instead of claiming it was free.
    return budget if budget is not None else max((cap for cap, _ in _caps(account)), default=0.0)


def _window_snapshot(ledger: dict[str, Any], account: Account, cap: float | None,
                     window: str, now: float) -> dict[str, Any]:
    begin, end = period(account, now, window)
    rolling = bool(re.fullmatch(r"[1-9][0-9]*(h|d)", window))
    rolling_begin = now - int(window[:-1]) * (3600 if window[-1] == "h" else 86400) if rolling else None
    spent, reserved = 0.0, 0.0
    account_id = _account_key(account)
    typical = _typical_cost(ledger, account, account_id) if account.soft_spend_caps else None
    for entry in ledger["attempts"].values():
        if not _entry_matches_account(entry, account, account_id):
            continue
        if entry.get("state") == "reserved":
            # Carry running commitments across calendar boundaries and manual resets.
            reserved += _amount(entry, account, typical)
        else:
            when = entry.get("ended_at") or entry.get("started_at") or 0
            if (begin <= when <= now and (end is None or when < end)
                    and (rolling_begin is None or when > rolling_begin)):
                spent += _amount(entry, account, typical)
    remaining = max(0.0, round(cap - spent - reserved, 6)) if cap is not None else None
    if remaining is not None and begin > now:
        remaining = 0.0  # a future reset must not make today's attempts unaccounted and unlimited
    return {
        "spent_usd": spent, "reserved_usd": reserved, "spend_cap_usd": cap,
        "remaining_usd": remaining,
        "spend_period": window, "window": window, "spend_since": account.spend_since,
        "period_start": begin, "period_end": end, "soft": account.soft_spend_caps,
    }


def _snapshot(ledger: dict[str, Any], account: Account, now: float) -> dict[str, Any]:
    caps = [_window_snapshot(ledger, account, cap, window, now) for cap, window in _caps(account)]
    if not caps:
        return {**_window_snapshot(ledger, account, None, account.spend_period, now), "spend_caps": []}
    binding = min(caps, key=lambda cap: cap["remaining_usd"])
    return {**binding, "spend_caps": caps}


def _refresh(runtime: RuntimeConfig | str, ledger: dict[str, Any], now: float) -> None:
    changed = _import_attempts(runtime, ledger, now)
    changed = _backfill_account_ids(runtime, ledger) or changed
    changed = _recover(ledger, now) or changed
    if changed:
        write_json(_path(runtime), ledger)


def snapshot(runtime: RuntimeConfig | str, account: Account, now: float | None = None,
             *, wait_for_ledger: bool = True) -> dict[str, Any]:
    import time

    path = _path(runtime)
    explicit_time = now is not None
    try:
        with file_lock(path.with_suffix(".lock"), timeout=30 if wait_for_ledger else 0):
            now = time.time() if now is None else now
            ledger = _load(runtime)
            _refresh(runtime, ledger, now)
            now = now if explicit_time else time.time()
            return _snapshot(ledger, account, now)
    except TimeoutError:
        if wait_for_ledger:
            raise
        # A concurrent writer replaces the ledger atomically. The last saved view can be read immediately.
        now = time.time() if now is None else now
        ledger = _load(runtime)
        return _snapshot(ledger, account, now)


def flush(runtime: RuntimeConfig | str) -> None:
    """Persist legacy history before job retention removes its source records."""

    import time

    path = _path(runtime)
    with file_lock(path.with_suffix(".lock"), timeout=30):
        ledger = _load(runtime)
        _refresh(runtime, ledger, time.time())


def describe(summary: dict[str, Any]) -> str:
    caps = summary.get("spend_caps") or []
    if len(caps) > 1:
        return "; ".join(describe(cap) for cap in caps)
    if summary["spend_cap_usd"] is None:
        return ""
    reserved = f", ${summary['reserved_usd']:.2f} reserved" if summary["reserved_usd"] else ""
    soft = ", soft cap" if summary.get("soft") else ""
    return (f"${summary['spent_usd']:.2f} / ${summary['spend_cap_usd']:.2f} {summary['spend_period']}"
            f"{reserved}, ${summary['remaining_usd']:.2f} remaining{soft}")


def refusal(account: Account, summary: dict[str, Any]) -> str:
    start = datetime.fromtimestamp(summary["period_start"], timezone.utc).isoformat()
    if account.soft_spend_caps:
        return (f"Account '{account.name}' is at its spend cap for {summary['spend_period']}, so no new job starts there: "
                f"{describe(summary)} (UTC period from {start}). Running jobs finish. Use another account, wait for the "
                "window to replenish, or only if the user explicitly asks to go over the cap, send this again with "
                f"override=<their words>, {MONEY_WORDS}.")
    return (f"Account '{account.name}' spend cap for {summary['spend_period']}: {describe(summary)} (UTC period from {start}); "
            f"at least ${MIN_BUDGET_USD:.2f} is needed for a new attempt. "
            "Wait for running reservations to settle or the window to replenish, or change spend_caps, spend_cap_usd, "
            "spend_period or spend_since on the account in config.toml. Override cannot bypass a spend cap.")


def reserve(runtime: RuntimeConfig | str, account: Account, job_id: str, attempt_index: int,
            now: float | None = None, *, passes_soft: bool = False) -> float | None:
    import time

    if configured(account) and _name(runtime) != "claude":
        raise SpendLimitError("Spend caps are supported only for Claude until this runtime can enforce a dollar budget")
    path = _path(runtime)
    with file_lock(path.with_suffix(".lock"), timeout=30):
        explicit_time = now is not None
        now = time.time() if now is None else now
        if not applies(account, passes_soft=passes_soft):
            # ACCT-13: with no dollar cap to check, a corrupt ledger must not block the job.
            # A lone job_budget_usd still applies; recording the attempt row is
            # best-effort here — skip it rather than raise. Capped accounts below
            # still fail closed on a corrupt ledger.
            budget = account.job_budget_usd
            if budget is not None:
                budget = math.floor(round(budget, 6) * 1_000_000) / 1_000_000
                if budget <= 0:
                    raise SpendLimitError(f"Account '{account.name}' job_budget_usd is below the CLI's $0.000001 precision")
            try:
                ledger = _load(runtime)
                _refresh(runtime, ledger, now)
            except SpendLimitError:
                return budget
            key = f"{job_id}:{attempt_index}"
            if key in ledger["attempts"]:
                raise SpendLimitError(f"Attempt {key} already has a spend record")
            ledger["attempts"][key] = {
                "account": account.name, "account_id": _account_key(account),
                "state": "reserved", "started_at": now,
                "budget_usd": budget, "cost_usd": None, "before_start": False,
                "runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid()),
            }
            write_json(path, ledger)
            return budget
        ledger = _load(runtime)
        _refresh(runtime, ledger, now)
        now = now if explicit_time else time.time()
        summary = _snapshot(ledger, account, now)
        key = f"{job_id}:{attempt_index}"
        if key in ledger["attempts"]:
            raise SpendLimitError(f"Attempt {key} already has a spend record")
        if blocked(account, summary):
            raise SpendLimitError(refusal(account, summary))
        budget = None if account.soft_spend_caps else summary["remaining_usd"]
        if account.job_budget_usd is not None:
            budget = account.job_budget_usd if budget is None else min(budget, account.job_budget_usd)
        if budget is not None:
            # Round down so formatting for the CLI cannot grant more than the remainder.
            budget = math.floor(round(budget, 6) * 1_000_000) / 1_000_000
            if budget <= 0:
                raise SpendLimitError(f"Account '{account.name}' job_budget_usd is below the CLI's $0.000001 precision")
        ledger["attempts"][key] = {
            "account": account.name, "account_id": _account_key(account),
            "state": "reserved", "started_at": now,
            "budget_usd": budget, "cost_usd": None, "before_start": False,
            "runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid()),
        }
        write_json(path, ledger)
        return budget


def started(runtime: RuntimeConfig | str, job_id: str, attempt_index: int, pid: int, stamp: int | None) -> None:
    path = _path(runtime)
    with file_lock(path.with_suffix(".lock"), timeout=30):
        try:
            ledger = _load(runtime)
        except SpendLimitError:
            return  # ACCT-13: never block a running attempt over the ledger
        entry = ledger["attempts"].get(f"{job_id}:{attempt_index}")
        if entry is None:
            return  # the reservation was skipped (e.g. a corrupt ledger); nothing to stamp
        entry.update(worker_pid=pid, worker_started=stamp)
        write_json(path, ledger)


def settle(runtime: RuntimeConfig | str, account: Account, job_id: str, attempt_index: int,
           result: AttemptResult, now: float | None = None) -> None:
    import time

    path = _path(runtime)
    with file_lock(path.with_suffix(".lock"), timeout=30):
        now = time.time() if now is None else now
        try:
            ledger = _load(runtime)
        except SpendLimitError:
            if not applies(account, passes_soft=True):
                return  # ACCT-13: uncapped execution proceeds, a soft cap never ends a job; skip recording
            raise
        key = f"{job_id}:{attempt_index}"
        entry = ledger["attempts"].get(key)
        if entry is None:
            entry = {"account": account.name, "account_id": _account_key(account), "started_at": now, "budget_usd": None}
            ledger["attempts"][key] = entry
        elif not entry.get("account_id"):
            entry["account_id"] = _account_key(account)
        entry.update(state="settled", ended_at=now, cost_usd=_cost(result.cost_usd), before_start=result.before_start)
        write_json(path, ledger)
