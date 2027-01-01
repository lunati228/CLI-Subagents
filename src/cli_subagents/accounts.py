"""Account pools: usage state, cooldowns, per-account job slots and selection."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
import hashlib
import math
import os
from pathlib import Path
import re
import time
from typing import Any, BinaryIO

from cli_subagents.records import object_or_empty
from cli_subagents.account_names import Records, own_name
from cli_subagents.config import Account, QuotaPool, RuntimeConfig, account_kind, default_primary, state_dir
from cli_subagents.plans import account_cap, account_limits, claude_account_id, claude_account_label, claude_caller_id, detect_claude_plan, effective_plan, model_allowed
from cli_subagents.fsutil import (
    ADMISSION_STALL_TIMEOUT_S,
    file_lock,
    progress_file_lock,
    read_json,
    same_path,
    same_process,
    try_lock,
    unlock,
    write_json,
)

# Default for `usage_ceiling`: above this utilization (0..1) an account gets no new jobs
# (admission) and sorts after every other account (ranking).
NEARLY_FULL = 0.95
MAX_COOLDOWN_SECONDS = 7 * 86400
# One or more "4 hours" parts, joined by "and", a comma or nothing (L1). The unit must be a whole word:
# "2 months" is not "2 m".
DURATION = (r"((?:\d+(?:\.\d+)?\s*(?:days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|[dhms])(?![A-Za-z])"
            r"\s*(?:and|,)?\s*)+)")
UNIT_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
RETRY_AFTER_RE = re.compile(r"retry[- ]after\b[\s:=]*" + DURATION, re.IGNORECASE)
# A bare number is seconds, unless it begins a clock time, a date or a longer unit ("2 weeks").
RETRY_AFTER_SECONDS_RE = re.compile(
    r"retry[- ]after\b[\s:=]*(\d+(?:\.\d+)?)(?![\w:/-]|\.\d|\s*(?:weeks?|months?|mo|years?)\b)", re.IGNORECASE
)
# Codex: "try again at 5:34 PM", or for a weekly limit "try again at Nov 8th, 2026 9:10 PM" (local time).
TRY_AGAIN_RE = re.compile(
    r"try again (?:at|after) (?:(?P<month>[A-Za-z]{3,9})\.? (?P<day>\d{1,2})(?:st|nd|rd|th)?,? (?P<year>\d{4}),? (?:at )?)?"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<half>[AaPp])?\.?[Mm]?\.?", re.IGNORECASE
)


def _same_login_home(left: Path, right: Path) -> bool:
    if same_path(left, right):
        return True
    try:
        return same_path(left.resolve(), right.resolve())
    except (OSError, RuntimeError):
        return False


def caller_accounts(runtime: RuntimeConfig, candidates: list[Account]) -> set[str]:
    """Find candidate accounts that match a caller of this runtime."""

    if not candidates:
        return set()
    name = runtime.runtime
    caller_home = default_primary(name)
    caller_id = None
    if name == "claude":
        caller_id = claude_caller_id() or claude_account_id(
            caller_home, default_location=not os.environ.get("CLAUDE_CONFIG_DIR"))
    matches: set[str] = set()
    for candidate in candidates:
        home = candidate.home.expanduser()
        if name == "claude":
            if account_kind(candidate) != "subscription":
                continue
            if caller_id:
                # The adapter uses the global .claude.json only for the default primary.
                is_default = candidate.is_primary and same_path(home, Path.home() / ".claude")
                candidate_id = claude_account_id(home, default_location=is_default)
                if candidate_id:
                    if caller_id == candidate_id:
                        matches.add(candidate.name)
                    continue
        elif name == "antigravity":
            if not candidate.is_primary:
                home = home / ".gemini" / "antigravity-cli"
            elif home.name != "antigravity-cli":
                home = home / "antigravity-cli"
        if _same_login_home(caller_home, home):
            matches.add(candidate.name)
    return matches


def same_account_refusal(runtime: RuntimeConfig, names: list[str], native_tool: str, *, overridden: bool) -> str:
    """Say plainly that a seat is this session's own account, so nobody mistakes it for another."""

    parts = []
    for name in names:
        account = runtime.find(name)
        label = ""
        if account is not None and runtime.runtime == "claude":
            home = account.home.expanduser()
            is_default = account.is_primary and same_path(home, Path.home() / ".claude")
            label = f" ({claude_account_label(home, default_location=is_default)})"
        parts.append(f"'{name}'{label}")
    seats = ", ".join(parts)
    text = (f"Account {seats} is signed in to the same account as this session, so it is not a separate seat: "
            f"a job there would spend this session's own quota. Use {native_tool} instead, or sign that seat in "
            f"to another account (for the CLI seat: `claude auth login` in a terminal).")
    text += " To continue an earlier csa job here, `csa message <job> --account <name>` keeps its conversation. No override lifts this."
    if overridden:
        text += " --allow-same-account cannot change this: the same account is never a second seat."
    return text


def paid_by(runtime: RuntimeConfig | None, name: str | None) -> str | None:
    """What pays for an account's jobs, in a word or two: "max-20x plan", "API key", "OpenRouter"; None when unknown."""

    account = runtime.find(name) if runtime is not None and name else None
    if account is None:
        return None
    kind = account_kind(account)
    if kind != "subscription":
        return "OpenRouter" if kind == "openrouter" else "API key"
    plan = effective_plan(runtime, account)[0] or (load_usage(runtime.runtime).get(account.name) or {}).get("plan")
    if not plan and runtime.runtime == "claude" and account.plan is None:
        plan = detect_claude_plan(account.home)
    return f"{plan} plan" if plan else None


def account_text(runtime_name: str, name: str) -> str:
    """The account in a job's first line and in peek: its name, its plan, and that the job runs outside this app."""

    from cli_subagents.config import load_config

    try:
        plan = paid_by(load_config().runtimes.get(runtime_name), name)
    except (OSError, ValueError):
        plan = None
    return f"account {name} ({plan + '; ' if plan else ''}separate process, not part of this app)"


def _usage_path(runtime: str):
    return state_dir() / f"{runtime}-usage.json"


def _read_usage(runtime: str) -> dict[str, dict[str, Any]]:
    """The stored records under the accounts' own names. A writer saves them that way."""

    data = read_json(_usage_path(runtime), {})
    return Records(runtime, data if isinstance(data, dict) else {}, _joined)


def _joined(one: Any, other: Any) -> Any:
    """One account's usage from two records under two of its names: the newest figures, the longest cooldowns."""

    if not isinstance(one, dict) or not isinstance(other, dict):
        return one if isinstance(one, dict) else other

    def by(key: str) -> list[dict[str, Any]]:
        return sorted((one, other), key=lambda record: _number(record.get(key)) or 0.0)

    older, newer = by("updated")
    record = {**older, **newer}
    before, after = by("observed_at")
    for key in ("windows", "groups"):
        if isinstance(before.get(key), dict) and isinstance(after.get(key), dict):
            record[key] = {**before[key], **after[key]}
    if after.get("observed_at") is not None:
        record["observed_at"] = after["observed_at"]
    left, right = (object_or_empty(item.get("pools")) for item in (one, other))
    if left or right:
        record["pools"] = {name: _longer_cooldown({}, left.get(name), right.get(name)) for name in {**left, **right}}
    return _longer_cooldown(record, one, other)


def _longer_cooldown(target: dict[str, Any], one: Any, other: Any) -> dict[str, Any]:
    entry = max((item for item in (one, other) if isinstance(item, dict)),
                key=lambda item: _number(item.get("cooldown_until")) or 0.0, default={})
    for key in ("cooldown_until", "cooldown_reason", "cooldown_probe_at"):
        target.pop(key, None)
        if entry.get(key) is not None:
            target[key] = entry[key]
    return target


def _backfill_observed_at(data: dict[str, Any]) -> bool:
    """L5: one-time backfill for legacy records written before observed_at existed.

    A record with no usable observed_at but a numeric `updated` gets
    observed_at := updated. `updated` itself is left unmoved and no windows
    are touched, so a backfill never clears a cooldown probe (B1/B2) — probe
    clearing stays with update_usage's fresh-window path. Returns True when
    anything changed.
    """

    changed = False
    for record in data.values():
        if not isinstance(record, dict):
            continue
        observed = record.get("observed_at")
        if isinstance(observed, (int, float)) and not isinstance(observed, bool):
            continue
        updated = record.get("updated")
        if isinstance(updated, (int, float)) and not isinstance(updated, bool):
            record["observed_at"] = updated
            changed = True
    return changed


def load_usage(runtime: str) -> dict[str, dict[str, Any]]:
    data = _read_usage(runtime)
    if not _backfill_observed_at(data):
        return data
    # Persist the backfill once, under the usage lock, so later loads are
    # read-only. Non-blocking try: if a writer in another process holds the
    # lock, keep the in-memory backfill instead of failing or blocking the
    # read (a later load persists it). Writers under the lock read raw via
    # _read_usage. update_usage's unstamped branch recognises a persisted
    # backfill (observed_at == updated) as unstamped; its stamped-stale branch
    # still compares a stamped incoming stamp against the copied one, which
    # equals the legacy record's last write time.
    path = _usage_path(runtime)
    try:
        handle = try_lock(path.with_suffix(".lock"), timeout=0)
    except OSError:
        return data
    if handle is None:
        return data
    try:
        fresh = _read_usage(runtime)
        if _backfill_observed_at(fresh):
            try:
                write_json(path, fresh)
            except OSError:
                pass  # a read must not fail over the backfill; next load retries
        return fresh
    finally:
        unlock(handle)


def merged_windows(record: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """A session-only event must not give an older weekly reading a new timestamp."""

    windows = {**object_or_empty(record.get("windows")), **incoming}
    week = windows.get("seven_day")
    if "seven_day" not in incoming and isinstance(week, dict) and "observed_at" not in week:
        observed = record.get("observed_at")
        windows["seven_day"] = {**week, "observed_at": observed if observed != record.get("updated") else None}
    return windows


def update_usage(runtime: str, account: str, **fields: Any) -> dict[str, Any]:
    """Merge fields into one account's usage record under a lock."""

    account = own_name(runtime, account)
    path = _usage_path(runtime)
    with file_lock(path.with_suffix(".lock")):
        data = _read_usage(runtime)  # writers judge the stored stamp as written; see load_usage
        record = dict(data.get(account) or {})
        updates = {key: value for key, value in fields.items() if value is not None}
        # X-1 race: a stale observation must not overwrite windows a newer event already
        # stored. Judged here, under the lock, against the stored observed_at.
        incoming = fields.get("observed_at")
        stored_at = record.get("observed_at")
        # L5 backfill masquerade: load_usage persists observed_at := updated for
        # legacy records. That copied stamp is not a genuine observation, so it
        # must not make the unstamped branch below drop every later unstamped
        # window forever (quota room steps dead after the first load). A genuine
        # stamp differs from `updated` (the write time) and keeps X-1 protection.
        stored_updated = record.get("updated")
        backfilled = (isinstance(stored_at, (int, float)) and not isinstance(stored_at, bool)
                      and isinstance(stored_updated, (int, float)) and not isinstance(stored_updated, bool)
                      and stored_at == stored_updated)
        stale_dropped = False
        if (isinstance(updates.get("windows"), dict) and isinstance(incoming, (int, float))
                and isinstance(stored_at, (int, float)) and stored_at > incoming):
            stale_dropped = True
            for stale in ("windows", "groups", "observed_at"):
                updates.pop(stale, None)
        elif (isinstance(updates.get("windows"), dict) and isinstance(stored_at, (int, float))
                and not backfilled):
            # An unstamped incoming window cannot displace a stamped stored one.
            stored_windows = object_or_empty(record.get("windows"))
            kept = {}
            for key, window in updates["windows"].items():
                stamp = incoming if isinstance(incoming, (int, float)) else (
                    window.get("observed_at") if isinstance(window, dict) else None)
                if key in stored_windows and not isinstance(stamp, (int, float)):
                    continue
                kept[key] = window
            if kept:
                updates["windows"] = kept
            else:
                updates.pop("windows", None)
        # ACCT-17: a partial windows update merges by window name instead of
        # erasing windows an event did not mention.
        new_windows = updates.get("windows")
        if isinstance(new_windows, dict) and isinstance(record.get("windows"), dict):
            updates["windows"] = (merged_windows(record, new_windows) if runtime == "claude"
                                  else {**record["windows"], **new_windows})
        record.update(updates)
        if backfilled and (stale_dropped or not isinstance(incoming, (int, float))
                           or isinstance(incoming, bool)):
            # This update carries no usable observation stamp of its own --
            # unstamped (windows or not, e.g. a lease last_used), bool-stamped,
            # or stamped-but-stale with its windows dropped above -- yet it is
            # applied and `updated` moves below, so the copied stamp would
            # diverge from `updated` and pose as genuine on the next write,
            # arming the X-1 unstamped branch against every later unstamped
            # window. Drop it: the record is legacy again and a later load
            # re-derives the backfill from the new `updated`. A genuinely
            # stamped, applied update does not enter here (its stamp replaces
            # the copied one in `updates`), so X-1 keeps its protection.
            record.pop("observed_at", None)
        # ACCT-7: fresh windows observed at or after a cooldown's probe time
        # satisfy that probe (utilization applies again, the cooldown lifts).
        # A newer probe recorded concurrently (probe_at after the observation)
        # is preserved.
        observed = fields.get("observed_at")
        if isinstance(new_windows, dict) and new_windows and isinstance(observed, (int, float)):
            def _satisfied(entry: dict[str, Any]) -> None:
                probe = entry.get("cooldown_probe_at")
                if isinstance(probe, (int, float)) and probe <= observed:
                    entry.pop("cooldown_probe_at", None)
                    entry.pop("cooldown_until", None)
                    entry.pop("cooldown_reason", None)

            _satisfied(record)
            for entry in (record.get("pools") or {}).values():
                if isinstance(entry, dict):
                    _satisfied(entry)
        record["updated"] = time.time()
        if record.get("observed_at") == record["updated"]:
            # Windows clocks tick coarsely: a genuine stamp taken just before this write can equal it
            # and would pass for a backfilled one, so the next lease would drop it.
            record["updated"] = math.nextafter(record["updated"], math.inf)
        data[account] = record
        write_json(path, data)
    return record


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def record_rate_limit_event(runtime: str, account: str, info: dict[str, Any]) -> None:
    """Store the windows reported by a `rate_limit_event` (Claude) or equivalent."""

    windows: dict[str, Any] = {}

    def add(name: Any, window: dict[str, Any]) -> None:
        # Some events name a window without its figure. Storing that would erase the known one,
        # and a full account would look free.
        used = _number(window.get("utilization"))
        if used is not None and math.isfinite(used):
            windows[str(name)] = {"utilization": used, "resets_at": _number(window.get("resetsAt"))}

    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        for name, window in unified.items():
            if isinstance(window, dict):
                add(name, window)
    elif info.get("rateLimitType"):
        add(info["rateLimitType"], info)
    # Only usage figures are stored here. A cooldown comes from the runner, and only
    # when an attempt actually ended with a usage limit.
    update_usage(runtime, account, status=info.get("status"), windows=windows or None,
                 observed_at=time.time() if windows else None)


RETRY_AFTER_DATE_RE = re.compile(r"retry[- ]after\b[\s:=]*([^\n;]+)", re.IGNORECASE)
# X-2 residual wordings: "will reset in 5h", "resets in 4 hours 12 minutes".
# Month durations fall back to the configured cooldown instead of a wrong deadline.
RESET_IN_RE = re.compile(r"\b(?:will\s+reset|resets?|resetting)\s+in\s+" + DURATION, re.IGNORECASE)
# L2: an optional trailing "tomorrow"/"yesterday" ("will reset at 5:34 PM tomorrow").
RESET_AT_RE = re.compile(
    r"\b(?:will\s+reset|resets?|resetting)\s+at\s+(?:(?P<month>[A-Za-z]{3,9})\.? (?P<day>\d{1,2})(?:st|nd|rd|th)?,? (?P<year>\d{4}),? (?:at )?)?"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<half>[AaPp])?\.?[Mm]?\.?(?:\s+(?P<when>tomorrow|yesterday)\b)?", re.IGNORECASE
)


def _duration_seconds(text: str) -> float:
    return sum(float(amount) * UNIT_SECONDS[unit.lower()]
               for amount, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([dhms])", text, re.IGNORECASE))


def retry_after_seconds(text: str, now: float | None = None) -> float | None:
    """A Retry-After value in error text: "Retry-After: 120", "retry after 5 minutes",
    or an HTTP-date ("Retry-After: Wed, 21 Oct 2015 07:28:00 GMT"). ACCT-25."""

    match = RETRY_AFTER_RE.search(text or "")
    if match:
        return _duration_seconds(match.group(1))
    match = RETRY_AFTER_SECONDS_RE.search(text or "")
    if match:
        return float(match.group(1))
    date_match = RETRY_AFTER_DATE_RE.search(text or "")
    if date_match:
        from datetime import timezone
        from email.utils import parsedate_to_datetime

        try:
            moment = parsedate_to_datetime(date_match.group(1).strip())
        except (TypeError, ValueError):
            return None
        if moment is None:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return max(0.0, moment.timestamp() - (now or time.time()))
    return None


def _clock_reset(match: Any, now: float) -> float | None:
    from datetime import datetime, timedelta

    hour, minute = int(match["hour"]), int(match["minute"])
    if match["half"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match["half"].lower() == "p" else 0)
    try:
        if match["month"]:
            month = datetime.strptime(match["month"][:3].title(), "%b").month
            return datetime(int(match["year"]), month, int(match["day"]), hour, minute).timestamp()
        moment = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return None
    # L2: TRY_AGAIN_RE has no `when` group; groupdict().get covers both patterns.
    when = (match.groupdict().get("when") or "").lower()
    if when == "yesterday":
        return None  # a reset stated for yesterday is already past; never read it as today
    if when == "tomorrow" or moment.timestamp() < now - 60:
        moment += timedelta(days=1)
    return moment.timestamp()


def stated_reset(text: str, now: float | None = None) -> float | None:
    """The local time a "try again at ..." message names, or None.

    A bare clock time that has already passed means the same time tomorrow.
    X-2 residual: also "will reset in 5h" / "resets in 4 hours 12 minutes"
    durations and "will reset at 5:34 PM" clock times.
    """

    now = now or time.time()
    match = TRY_AGAIN_RE.search(text or "")
    if match:
        return _clock_reset(match, now)
    duration = RESET_IN_RE.search(text or "")
    if duration:
        seconds = _duration_seconds(duration.group(1))
        return now + seconds if seconds else None
    clock = RESET_AT_RE.search(text or "")
    if clock:
        return _clock_reset(clock, now)
    return None


def cooldown_end(error_text: str, resets_at: float | None, cooldown_minutes: int, now: float | None = None) -> float:
    """When an account that hit its limit is usable again.

    In order: a Retry-After value in the error text, then the time the message
    names ("try again at ..."), then the reset time the CLI reported, then the
    configured cooldown; never more than 7 days.
    """

    now = now or time.time()
    retry = retry_after_seconds(error_text, now)
    stated = stated_reset(error_text, now)
    if retry is not None and retry >= 0:
        until = now + retry
    elif stated and stated > now:
        until = stated
    elif resets_at and resets_at > now:
        until = float(resets_at)
    else:
        until = now + cooldown_minutes * 60
    return min(until, now + MAX_COOLDOWN_SECONDS)


def _merge_cooldown(entry: dict[str, Any], until: float, reason: str, probe_at: float | None) -> None:
    """Store a cooldown on an account/pool entry (ACCT-18).

    An overlapping limit response (e.g. a 60s Retry-After seen during the probe of a
    weekly cooldown) must not shorten the active cooldown: while the old deadline still
    governs, the later deadline stays and the next start waits for the later of the two
    probe times (a cooldown with no probe opens at its deadline). Once the old cooldown
    has expired, the new values win immediately. Probe successes clear through `update_usage`.
    """

    def stamp(value: Any) -> float | None:
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    old_until, old_probe = stamp(entry.get("cooldown_until")), stamp(entry.get("cooldown_probe_at"))
    if old_until is not None and old_until > time.time():
        opens = max(old_until if old_probe is None else old_probe, until if probe_at is None else probe_at)
        if old_until >= until:
            until, reason = old_until, entry.get("cooldown_reason") or reason
        probe_at = opens if opens < until else None
    entry.update(cooldown_until=until, cooldown_reason=reason)
    if probe_at is None:
        entry.pop("cooldown_probe_at", None)
    else:
        entry["cooldown_probe_at"] = probe_at


def set_cooldown(runtime: str, account: str, until: float, reason: str, probe_at: float | None = None) -> None:
    """Record a cooldown. With `probe_at`, starts may try again from then on, before `until`."""

    account = own_name(runtime, account)
    path = _usage_path(runtime)
    with file_lock(path.with_suffix(".lock")):
        data = _read_usage(runtime)  # writers judge the stored stamp as written; see load_usage
        record = dict(data.get(account) or {})
        _merge_cooldown(record, until, reason, probe_at)
        record["updated"] = time.time()
        data[account] = record
        write_json(path, data)


def pool_cooldown_until(record: dict[str, Any] | None, pool: str, now: float | None = None) -> float | None:
    return cooldown_until(((record or {}).get("pools") or {}).get(pool), now)


def set_pool_cooldown(runtime: str, account: str, pool: str, until: float, reason: str,
                      probe_at: float | None = None) -> None:
    account = own_name(runtime, account)
    path = _usage_path(runtime)
    with file_lock(path.with_suffix(".lock")):
        data = _read_usage(runtime)  # writers judge the stored stamp as written; see load_usage
        record = data.setdefault(account, {})
        entry = record.setdefault("pools", {}).setdefault(pool, {})
        _merge_cooldown(entry, until, reason, probe_at)
        record["updated"] = time.time()
        write_json(path, data)


def clear_cooldown(runtime: str, account: str) -> bool:
    """Forget an account's cooldown. Returns True if it had one."""

    path = _usage_path(runtime)
    with file_lock(path.with_suffix(".lock")):
        data = _read_usage(runtime)  # writers judge the stored stamp as written; see load_usage
        record = data.get(account)
        if not isinstance(record, dict) or ("cooldown_until" not in record and not record.get("pools")):
            return False
        record.pop("cooldown_until", None)
        record.pop("cooldown_reason", None)
        record.pop("cooldown_probe_at", None)
        record.pop("pools", None)
        record["updated"] = time.time()
        write_json(path, data)
    return True


def max_utilization(record: dict[str, Any] | None, windows: tuple[str, ...] | None = None) -> float | None:
    if not record:
        return None
    values = [
        float(window["utilization"])
        for key, window in (record.get("windows") or {}).items()
        if (windows is None or key in windows)
        and isinstance(window, dict) and isinstance(window.get("utilization"), (int, float))
    ]
    return max(values) if values else None


def antigravity_group_windows(record: dict[str, Any], model: str | None) -> dict[str, Any]:
    model = (model or "").lower()
    if model.startswith(("claude-", "gpt-")):
        group = "Claude and GPT models"
    elif model.startswith("gemini-"):
        group = "Gemini Models"
    else:
        return {}
    return (record.get("groups") or {}).get(group) or {}


def antigravity_reset(account: str, model: str | None, now: float) -> float | None:
    record = load_usage("antigravity").get(account) or {}
    # A model request can hit a window with a fraction of a percent left.
    constrained = []
    for window in antigravity_group_windows(record, model).values():
        used, reset = window.get("utilization"), window.get("resets_at")
        if isinstance(used, (int, float)) and used >= NEARLY_FULL:
            if reset is None or reset > now:
                constrained.append((used, reset or 0))
    return max(constrained, default=(0, 0))[1] or None


def cooldown_probe_due(record: dict[str, Any] | None, now: float) -> bool:
    until = (record or {}).get("cooldown_until")
    probe = (record or {}).get("cooldown_probe_at")
    return (isinstance(until, (int, float)) and until > now
            and isinstance(probe, (int, float)) and probe <= now)


def cooldown_until(record: dict[str, Any] | None, now: float | None = None) -> float | None:
    """The end of a running cooldown, or None.

    Past its probe time a long cooldown lets starts try again: a vendor may reset
    usage early, and a start that is still limited sets a fresh cooldown at once.
    """

    now = now or time.time()
    until = (record or {}).get("cooldown_until")
    if cooldown_probe_due(record, now):
        return None
    return float(until) if isinstance(until, (int, float)) and until > now else None


def _owner_path(lock_path: Path) -> Path:
    return lock_path.with_name(lock_path.stem + ".owner.json")


@dataclass
class Lease:
    runtime: str
    account: Account
    handle: BinaryIO
    path: Path | None = None  # the slot's lock file

    pool_slots: list[tuple[BinaryIO, Path]] = field(default_factory=list)

    def set_owner(self, pid: int, started: int | None, job_id: str | None = None) -> None:
        """Record the worker process, so the slot stays busy if the runner dies before it."""

        paths = ([self.path] if self.path is not None else []) + [path for _handle, path in self.pool_slots]
        for path in paths:
            write_json(_owner_path(path), {"pid": pid, "started": started, "job_id": job_id})

    def reserve_cloud(self, job_id: str) -> None:
        """A disconnected Cloud turn can outlive the local CLI and its runner."""
        paths = ([self.path] if self.path is not None else []) + [path for _, path in self.pool_slots]
        for path in paths:
            write_json(_owner_path(path), {"cloud_job": job_id})

    def release(self, *, keep_owner: bool = False) -> None:
        try:
            if self.path is not None and not keep_owner:
                _owner_path(self.path).unlink(missing_ok=True)
        except OSError:
            pass
        finally:
            unlock(self.handle)
            for handle, path in self.pool_slots:
                try:
                    if not keep_owner:
                        _owner_path(path).unlink(missing_ok=True)
                except OSError:
                    pass
                finally:
                    unlock(handle)
            self.pool_slots.clear()


def _home_key(home: Path) -> str:
    """A short key for an account folder, the same for every name that points to it."""

    try:
        resolved = str(Path(home).expanduser().resolve())
    except (OSError, RuntimeError):
        resolved = os.path.abspath(str(home))
    return hashlib.sha256(os.path.normcase(resolved).encode("utf-8")).hexdigest()[:16]


def _slot_path(runtime: RuntimeConfig, account: Account, slot: int) -> Path:
    # Keyed on the folder, not the name: two names for one folder share its slots.
    return state_dir() / "leases" / runtime.runtime / _home_key(account.home) / f"{slot}.lock"


def _orphan_alive(lock_path: Path) -> bool:
    """True if the slot's recorded worker still runs (its runner died without cleaning up)."""

    owner = read_json(_owner_path(lock_path))
    if not isinstance(owner, dict):
        return False
    job = owner.get("cloud_job")
    if isinstance(job, str) and re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", job):
        status = read_json(state_dir().parent / "cloud" / "jobs" / job / "status.json")
        return not isinstance(status, dict) or status.get("remote_pending") is not False
    try:
        pid = int(owner.get("pid") or 0)
        started = owner.get("started")
        return same_process(pid, int(started) if started is not None else None)
    except (TypeError, ValueError):
        return False


def _take_slot(lock_path: Path) -> BinaryIO | None:
    """Lock a free slot. A slot whose recorded worker still runs counts as busy."""

    handle = try_lock(lock_path)
    if handle is None:
        return None
    if _orphan_alive(lock_path):
        unlock(handle)
        return None
    try:
        _owner_path(lock_path).unlink(missing_ok=True)  # stale record of a finished worker
    except OSError:
        pass
    return handle


def _take_capped_slot(folder: Path, cap: int, *, override: bool = False) -> tuple[BinaryIO, Path] | None:
    """Lease a slot, counting overflow slots too. Only override may exceed the cap.

    Serialize selection so a normal job cannot use a gap while overflow jobs
    still occupy the full allowance. Owner records keep orphaned workers counted.
    """

    available = None
    with file_lock(folder / "selection.lock", timeout=30):
        indices = sorted(int(path.stem) for path in folder.glob("*.lock") if path.stem.isdecimal())
        busy = 0
        try:
            for index in indices:
                path = folder / f"{index}.lock"
                handle = _take_slot(path)
                if handle is None:
                    busy += 1
                elif available is None:
                    available = (handle, path)
                else:
                    unlock(handle)
            if not override and busy >= cap:
                return None
            if available is not None:
                result, available = available, None
                return result
            index = next((i for i, used in enumerate(indices) if i != used), len(indices))
            path = folder / f"{index}.lock"
            handle = _take_slot(path)
            return (handle, path) if handle is not None else None
        finally:
            if available is not None:
                unlock(available[0])


def try_lease(runtime: RuntimeConfig, account: Account, *, override: str | None = None) -> Lease | None:
    """Take one of the account's job slots, or None if all are busy."""

    slot = _take_capped_slot(_slot_path(runtime, account, 0).parent, account_cap(runtime, account), override=bool(override))
    return Lease(runtime.runtime, account, *slot) if slot is not None else None


def _lease_pool(lease: Lease, runtime: RuntimeConfig, pool: QuotaPool, *, override: str | None = None) -> bool:
    root = state_dir() / "leases" / runtime.runtime / "pools" / pool.name
    for folder, cap in ((root / _home_key(lease.account.home), pool.per_account), (root / "total", pool.total)):
        if cap is None:
            continue
        slot = _take_capped_slot(folder, cap, override=bool(override))
        if slot is None:
            lease.release()
            return False
        lease.pool_slots.append(slot)
    return True


def busy_slots(runtime: RuntimeConfig, account: Account) -> int:
    busy = 0
    folder = _slot_path(runtime, account, 0).parent
    for path in folder.glob("*.lock"):
        if not path.stem.isdecimal():
            continue
        handle = try_lock(path)
        if handle is None:
            busy += 1
            continue
        if _orphan_alive(path):
            busy += 1
        unlock(handle)
    return busy


def _week_reset(record: dict[str, Any], now: float) -> float | None:
    """Only rank a live week from a recent reading. A lease also changes updated."""

    from cli_subagents.usage_view import STALE_AFTER_SECONDS

    week = object_or_empty(object_or_empty(record.get("windows")).get("seven_day"))
    observed = week.get("observed_at", record.get("observed_at"))
    reset, used = week.get("resets_at"), week.get("utilization")
    if observed is None or reset is None or used is None:
        return None
    if any(type(value) not in (int, float) for value in (observed, reset, used)):
        return None
    if observed == record.get("updated") or not 0 <= now - observed <= STALE_AFTER_SECONDS:
        return None
    # Allow for daylight saving time across a week. Reject milliseconds and impossible dates.
    if not 0 <= used <= 1 or not now < reset <= observed + 169 * 3600:
        return None
    return reset


def order_claude_seats(runtime: RuntimeConfig, candidates: list[Account], usage: dict[str, dict[str, Any]],
                       now: float, pool: QuotaPool | None, effort: str | None, *, lifted: bool = False) -> None:
    """Order subscription seats in place without moving API or OpenRouter accounts."""

    from cli_subagents import desktop_seat, limits, plans

    slots = [i for i, account in enumerate(candidates) if account_kind(account) == "subscription"]
    if len(slots) < 2:
        return
    active = desktop_seat.active_account(runtime)

    def key(account: Account) -> tuple:
        record = usage.get(account.name) or {}
        pool_record = (record.get("pools") or {}).get(pool.name) if pool else None
        probe = cooldown_probe_due(record, now) or cooldown_probe_due(pool_record, now)
        reset = None if probe else _week_reset(record, now)
        counted = limits.utilization(record, now, runtime.usage_ceiling_windows)
        used = None if probe else limits.utilization(record, now, ("five_hour", "seven_day"))
        low = used is not None and round((1 - used) * 100, 1) <= 10
        # A seat that would lower the requested effort cannot serve a strict pin.
        lowers_effort = plans.cap_effort(effort, account_limits(runtime, account, lifted=lifted)) != effort
        return (account.fallback, counted is not None and counted >= runtime.usage_ceiling, lowers_effort,
                low, reset is None, account.name == active, reset or math.inf,
                used if used is not None else math.inf, float(record.get("last_used") or 0))

    seats = sorted((candidates[i] for i in slots), key=key)
    for i, account in zip(slots, seats):
        candidates[i] = account


def ranked_accounts(
    runtime: RuntimeConfig,
    *,
    pinned: str | None = None,
    exclude: set[str] | None = None,
    prefer: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    pool: QuotaPool | None = None,
    now: float | None = None,
    fresh: bool = True,
    check_model: bool = True,
    lifted: bool = False,
) -> tuple[list[Account], float | None]:
    """Usable accounts best-first, plus the earliest cooldown end if none are usable."""

    now = now or time.time()
    usage = load_usage(runtime.runtime)
    candidates = runtime.worker_accounts()
    if pinned:
        account = runtime.find(pinned)
        if account is None:
            raise ValueError(f"no {runtime.runtime} account named '{pinned}'")
        candidates = [account]
    exclude = exclude or set()
    usable: list[Account] = []
    earliest: float | None = None
    for account in candidates:
        if account.name in exclude:
            continue
        if not account.enabled:
            continue
        if check_model and model and not model_allowed(runtime, account_limits(runtime, account, lifted=lifted), model):
            continue  # the account's model list does not include it
        record = usage.get(account.name)
        ends = [cooldown_until(record, now), pool_cooldown_until(record, pool.name, now) if pool else None]
        until = max((end for end in ends if end is not None), default=None)
        if until is not None:
            earliest = until if earliest is None else min(earliest, until)
            continue
        usable.append(account)

    def key(account: Account) -> tuple[bool, bool, bool, float, float]:
        record = usage.get(account.name) or {}
        unknown = 0.0
        from cli_subagents.limits import utilization as open_utilization

        if runtime.runtime == "antigravity":
            windows = antigravity_group_windows(record, model or runtime.default_model)
            utilization = open_utilization({"windows": windows}, now, runtime.usage_ceiling_windows)
            unknown = runtime.usage_ceiling
        else:
            # ACCT-24: rank by the same expiry-aware figure admission uses, not raw stored values.
            utilization = open_utilization(record, now, runtime.usage_ceiling_windows)
        nearly_full = utilization is not None and utilization >= runtime.usage_ceiling
        return (
            account.fallback,  # fallback accounts only after every regular one
            nearly_full,
            account.name != prefer,
            utilization if utilization is not None else unknown,
            float(record.get("last_used") or 0.0),
        )

    usable.sort(key=key)
    if runtime.runtime == "claude" and runtime.account_order == "first_reset" and fresh and not (pinned or prefer):
        order_claude_seats(runtime, usable, usage, now, pool, effort, lifted=lifted)
    return usable, (earliest if not usable else None)


def _acquire(
    runtime: RuntimeConfig,
    *,
    pinned: str | None = None,
    exclude: set[str] | None = None,
    prefer: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    job_id: str | None = None,
    override: str | None = None,
    override_spend: str | None = None,
    override_model: str | None = None,
    started_on: Collection[str] = (),
    fresh: bool = True,
) -> tuple[Lease | None, float | None, bool]:
    """Lease the best free account.

    `started_on`: accounts this job already ran on. Their soft spend caps refuse new
    starts only, so they don't apply to the job's further turns.

    Returns (lease, earliest_cooldown_end, all_busy). A None lease with
    all_busy=True means accounts exist but every slot is taken right now.
    """

    from cli_subagents import limits, openrouter, quota, spend

    pool = quota.pool_for(runtime, model)
    state = quota.pool_state(runtime, limits.count_active(), time.time(), exclude_job=job_id) if pool else None
    accounts, earliest = ranked_accounts(
        runtime, pinned=pinned, exclude=exclude, prefer=prefer, model=model or runtime.default_model, pool=pool,
        effort=effort, lifted=bool(override_model), fresh=fresh and not started_on,
    )
    if not override and pool and pool.total is not None and state.executing_totals.get(pool.name, 0) >= pool.total:
        return None, earliest, bool(accounts)
    budget_blocked = 0
    ceiling_blocked = 0
    spend_blocked = []
    soft_capped = []
    usage_records = load_usage(runtime.runtime)
    now = time.time()
    for account in accounts:
        passes_soft = bool(override_spend) or account.name in started_on
        if spend.applies(account, passes_soft=passes_soft):
            summary = spend.snapshot(runtime, account)
            if spend.blocked(account, summary):
                budget_blocked += 1
                spend_blocked.append(spend.refusal(account, summary))
                continue
        if not passes_soft and account.openrouter_weekly_cap_usd is not None:
            used = openrouter.weekly_usage(account)
            if used is not None and used >= account.openrouter_weekly_cap_usd:
                budget_blocked += 1
                soft_capped.append(openrouter.refusal(account, used))
                continue
        if not override:
            # CORE-8: never lease an account admission would hold back at the usage
            # ceiling. Same expiry-aware figure and pool cooldown-probe bypass as
            # admission (limits.room).
            record = usage_records.get(account.name) or {}
            probe_due = (pool is not None and
                cooldown_probe_due((record.get("pools") or {}).get(pool.name), now))
            if not probe_due:
                # Admission's computation (limits.room): the record's windows, expiry-aware.
                # Antigravity stores model-group figures ranking demotes by, but admission's
                # ceiling reads windows, so the lease mirrors admission, not the ranking key.
                used = limits.utilization(record, now, runtime.usage_ceiling_windows)
                if used is not None and used >= runtime.usage_ceiling:
                    ceiling_blocked += 1
                    continue
        if not override and pool and pool.weekly_jobs is not None and state.budget_used(account.name, pool.name) >= pool.weekly_jobs:
            budget_blocked += 1
            continue
        if not override and pool and pool.per_account is not None and state.executing.get((account.name, pool.name), 0) >= pool.per_account:
            continue
        lease = try_lease(runtime, account, override=override)
        if lease is not None:
            if pool and not _lease_pool(lease, runtime, pool, override=override):
                continue
            if pool and job_id:
                from cli_subagents.jobs import update_status

                try:
                    update_status(job_id, account=None, assigned_account=account.name, pool=pool.name)
                except OSError:
                    lease.release()
                    raise
            update_usage(runtime.runtime, account.name, last_used=time.time())
            return lease, None, False
    if spend_blocked and len(accounts) == len(spend_blocked):
        raise spend.SpendLimitError(" ".join(spend_blocked))
    if soft_capped and len(accounts) == len(soft_capped) + len(spend_blocked):
        raise limits.LimitError(" ".join([*spend_blocked, *soft_capped]))
    return None, earliest, len(accounts) > budget_blocked + ceiling_blocked


def acquire(runtime: RuntimeConfig, **kwargs: Any) -> tuple[Lease | None, float | None, bool]:
    if runtime.pools:
        # Share admission's lock: a lease and a new job cannot both reserve the last weekly start.
        with progress_file_lock(state_dir() / "admission.lock", stall_timeout=ADMISSION_STALL_TIMEOUT_S):
            return _acquire(runtime, **kwargs)
    return _acquire(runtime, **kwargs)
