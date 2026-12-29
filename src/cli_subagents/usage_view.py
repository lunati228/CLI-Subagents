"""Account usage from local records and read-only provider usage commands.

Nothing here calls a model or starts a job.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from collections.abc import Callable
import heapq
import math
import os
import re
import time
from pathlib import Path
from typing import Any

from cli_subagents.records import object_or_empty
from cli_subagents import accounts, plans, quota, spend
from cli_subagents.config import Account, Config, RuntimeConfig, account_kind, config_path, state_dir
from cli_subagents.fsutil import file_lock, read_json, try_lock, unlock, write_json
from cli_subagents.limits import NAMES

STALE_AFTER_SECONDS = 1800
MAX_ROLLOUTS_TRIED = 5
# L6 review: the date-end bound may only stop the rollout scan after this
# many day folders have been scanned (see newest_rollouts).
MIN_DAY_FOLDERS_SCANNED = 7
WINDOW_LABELS = {"five_hour": "5h", "seven_day": "week", "primary": "5h", "secondary": "week"}
SOURCES = {"claude": "claude rate-limit event", "codex": "codex rollout", "antigravity": "agy usage"}
AGY_CACHE_SECONDS = 180
AGY_RETRY_SECONDS = 60
PRIMARY_LABELS = {"claude": "CLI seat", "codex": "Main", "antigravity": "Main"}
SPEND_PERIOD_LABELS = {"day": "today", "week": "this week", "month": "this month",
                       "total": "all time", "36500d": "all time"}


def newest_rollouts(home: Path, limit: int = MAX_ROLLOUTS_TRIED) -> list[Path]:
    """Newest rollout files first: <home>/sessions/YYYY/MM/DD/rollout-*.jsonl, by mtime across all days (ACCT-19).

    L6: admission refreshes this on every start, so the scan is bounded. Day
    folders are walked newest first into a heap capped at `limit`. The walk
    stops only when the heap is full, at least MIN_DAY_FOLDERS_SCANNED day
    folders have been scanned, and the next folder's date end (+1 day of
    slack) cannot beat the heap's smallest mtime. The bound is therefore
    folder-count+date based, not a guarantee: a long-lived session still
    writing into a folder more than that many folder-days behind the newest
    folders — a session spanning several midnights, or writes landing under
    a western timezone's date — can be missed until newer folders accumulate
    past it in the walk. Any tree whose folder naming is not YYYY/MM/DD
    (or a flat YYYY-MM-DD) falls back to the full glob+sort over both layouts.
    """

    if limit <= 0:
        return []
    sessions = home / "sessions"

    def mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    def scan_all() -> list[Path]:
        try:
            # Both layouts: YYYY/MM/DD and flat YYYY-MM-DD day folders. The
            # patterns match at different depths, so no path appears twice.
            found = list(sessions.glob("*/*/*/rollout-*.jsonl")) + list(sessions.glob("*/rollout-*.jsonl"))
        except OSError:
            return []
        found.sort(key=lambda p: (mtime(p), str(p)), reverse=True)
        return found[:limit]

    def flat_day(name: str) -> date | None:
        parts = name.split("-")
        if len(parts) != 3 or len(parts[0]) != 4 or not all(part.isdigit() for part in parts):
            return None
        try:
            return date(int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            return None

    try:
        top_level = list(os.scandir(sessions))
    except OSError:
        return []
    days: list[tuple[date, Path]] = []
    for entry in top_level:
        if not entry.is_dir():
            continue
        flat = flat_day(entry.name)
        if flat is not None:
            days.append((flat, Path(entry.path)))
            continue
        if not (len(entry.name) == 4 and entry.name.isdigit()):
            return scan_all()
        try:
            months = list(os.scandir(entry.path))
        except OSError:
            continue
        for month_entry in months:
            if not month_entry.is_dir():
                continue
            if not (month_entry.name.isdigit() and len(month_entry.name) <= 2):
                return scan_all()
            try:
                month_days = list(os.scandir(month_entry.path))
            except OSError:
                continue
            for day_entry in month_days:
                if not day_entry.is_dir():
                    continue
                if not (day_entry.name.isdigit() and len(day_entry.name) <= 2):
                    return scan_all()
                try:
                    day = date(int(entry.name), int(month_entry.name), int(day_entry.name))
                except ValueError:
                    return scan_all()
                days.append((day, Path(day_entry.path)))
    days.sort(key=lambda item: item[0], reverse=True)
    heap: list[tuple[float, str, Path]] = []  # capped at `limit`, smallest first
    scanned = 0
    for day, folder in days:
        if len(heap) == limit and scanned >= MIN_DAY_FOLDERS_SCANNED:
            date_end = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + timedelta(days=2).total_seconds()
            if date_end <= heap[0][0]:
                break
        scanned += 1
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            lowered = entry.name.lower()
            if not (lowered.startswith("rollout-") and lowered.endswith(".jsonl")) or not entry.is_file():
                continue
            path = Path(entry.path)
            heapq.heappush(heap, (mtime(path), str(path), path))
            if len(heap) > limit:
                heapq.heappop(heap)
    # Same ordering as the old sort: mtime descending, then path descending.
    heap.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [path for _, _, path in heap]


def refresh_codex(config: Config) -> None:
    """Pick up Codex usage from each account's newest rollout file (also the user's own interactive use)."""

    from cli_subagents.runtimes.codex import last_rate_limits, usage_windows

    runtime = config.runtime("codex")
    usage = accounts.load_usage("codex")
    for account in runtime.listed_accounts():
        try:
            record = usage.get(account.name) or {}
            detected_plan = None
            for path in newest_rollouts(account.home):
                # ACCT-20: stat before reading and re-stat after; if the rollout
                # changed while being read, retry once so observed_at binds to
                # the content actually read. Cross-refresh races are settled by
                # update_usage's stale guard under its lock.
                try:
                    before = path.stat()
                except OSError:
                    continue
                limits = last_rate_limits(path)
                try:
                    after = path.stat()
                except OSError:
                    after = None
                if after is not None and (after.st_mtime, after.st_size) != (before.st_mtime, before.st_size):
                    try:
                        before = path.stat()
                    except OSError:
                        continue
                    limits = last_rate_limits(path)
                if not limits:
                    continue
                raw_plan = limits.get("plan_type")
                if detected_plan is None and isinstance(raw_plan, str):
                    detected_plan = plans.normalize_plan(raw_plan)
                windows = usage_windows(limits)
                if not windows:
                    continue
                observed = before.st_mtime
                stored_at = record.get("observed_at")
                stored_at = float(stored_at) if isinstance(stored_at, (int, float)) else None
                stored_windows = object_or_empty(record.get("windows"))
                changed = any(stored_windows.get(key) != value for key, value in windows.items())
                if stored_at is None or observed > stored_at or (observed == stored_at and changed):
                    accounts.update_usage("codex", account.name, windows=windows, observed_at=observed,
                                          plan=detected_plan)
                    detected_plan = None
                break
            if detected_plan and detected_plan != record.get("plan"):
                accounts.update_usage("codex", account.name, plan=detected_plan)
        except Exception:
            continue  # a convenience: never fail a start over an unreadable file


def _check_error_reason(exc: BaseException) -> str:
    """A short reason safe to persist and show: exception type plus a generic
    message, with local paths and command flags redacted (they can leak the
    user's folders and how agy was invoked)."""

    kind = type(exc).__name__
    if kind in ("TimeoutExpired", "TimeoutError") or isinstance(exc, TimeoutError):
        return f"{kind}: agy usage timed out"
    if isinstance(exc, (FileNotFoundError, PermissionError)):
        return f"{kind}: agy usage could not be run"
    if isinstance(exc, KeyError):
        key = exc.args[0] if exc.args else ""
        if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{1,40}", key):
            return f"KeyError: agy usage response missing '{key}'"
        return "KeyError: agy usage returned an unexpected response"
    if kind == "JSONDecodeError":
        return "JSONDecodeError: agy usage returned unreadable output"
    message = str(exc)
    for secret in (str(Path.home()), str(state_dir())):
        if secret:
            message = message.replace(secret, "~").replace(secret.replace("\\", "/"), "~")
    # Token-level redaction: any path-like token (absolute or relative, quoted
    # or not), any flag token, and a flag's separate value token never persist.
    tokens = message.split()
    clean = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        stripped = token.strip("\"'()[]{}<>")
        if "/" in token or "\\" in token:
            clean.append("<path>")
        elif stripped.startswith("-") and len(stripped) > 1:
            clean.append("<flag>")
            if "=" not in stripped and index + 1 < len(tokens):
                following = tokens[index + 1].strip("\"'()[]{}<>")
                if not following.startswith("-"):
                    index += 1  # drop the flag's value token
        elif stripped.endswith(".exe"):
            clean.append("<agy>")
        else:
            clean.append(token)
        index += 1
    message = " ".join(clean)[:160]
    return f"{kind}: {message}" if message else kind


def _agy_refresh_due(record: dict[str, Any], now: float, checked_since: float) -> bool:
    checked_at = record.get("checked_at") or 0
    if not checked_at:
        return True
    if record.get("check_failed") or not record.get("groups"):
        return now - checked_at >= AGY_RETRY_SECONDS
    return now - checked_at >= AGY_CACHE_SECONDS or checked_at < checked_since


def refresh_antigravity(config: RuntimeConfig, *, account: Account | None = None,
                        checked_since: float = 0, force: bool = False) -> None:
    """Refresh expired account observations, with a cross-process lock and a short timeout."""

    from cli_subagents.runtimes.antigravity import AntigravityRuntime, UsageUnavailable

    runtime = AntigravityRuntime()
    try:
        with file_lock(state_dir() / "agy-usage-refresh.lock", timeout=0):
            now = time.time()
            usage = accounts.load_usage("antigravity")
            pending = [
                item for item in ([account] if account else config.listed_accounts())
                if force or _agy_refresh_due(usage.get(item.name) or {}, now, checked_since)
            ]
            if not pending:
                return
            command, unavailable = None, ""
            try:
                command = runtime.usage_command(config)
            except UsageUnavailable as exc:
                unavailable = str(exc)

            def read_groups(item: Account) -> tuple[dict, str]:
                if not command:
                    return {}, unavailable
                try:
                    groups = runtime.usage_windows(config, item, command)
                    return groups, "" if groups else "agy usage returned no data"
                except Exception as exc:  # one account's failure must not lose the others' checks
                    return {}, _check_error_reason(exc)

            # Per-account calls have independent environments and run within one timeout budget.
            with ThreadPoolExecutor(max_workers=len(pending)) as pool:
                requests = {pool.submit(read_groups, item): item for item in pending}
                for request in as_completed(requests):
                    item, groups, error = requests[request], *request.result()
                    checked_at = time.time()
                    observation = {"groups": groups, "observed_at": checked_at} if groups else {}
                    accounts.update_usage("antigravity", item.name, checked_at=checked_at,
                                          check_failed=not groups, check_error=error, **observation)
    except Exception:
        pass  # a refresh must never prevent admission


def refresh_claude(config: Config) -> None:
    """X-1: merge every subscription seat's fresh /usage reading into its stored Claude record.

    `claude_usage.observations(refresh=True)` reads the seats in parallel, is throttled per seat
    (180s cache, 60s after a failed check) and degrades to the last reading on any failure. The merge happens under
    `update_usage`'s lock, which refuses to overwrite windows newer than this reading
    (a runner rate-limit event may have landed while the CLI was being asked).
    Admission then judges (and its Room line shows) fresh figures.
    """

    from cli_subagents import claude_usage

    try:
        runtime = config.runtime("claude")
        # A job can name the primary even when it is not listed.
        seats = {account.name: account for account in (runtime.primary_account(), *runtime.listed_accounts())}
        for name, observation in claude_usage.observations(runtime, refresh=True, accounts=list(seats.values())).items():
            if observation.get("windows"):
                accounts.update_usage("claude", name, windows=observation["windows"],
                                      groups=observation.get("groups") or None,
                                      observed_at=observation.get("observed_at"))
    except Exception:
        pass  # a refresh must never prevent admission; the stored figure still applies


def _age(record: dict[str, Any], now: float) -> float | None:
    # ACCT-31: only a real observation ages a reading. `updated` moves whenever
    # any field is written, so falling back to it would hide a stale figure.
    observed = record.get("observed_at")
    return now - float(observed) if isinstance(observed, (int, float)) and not isinstance(observed, bool) else None


def recorded_windows(record: dict[str, Any]):
    for name, window in (record.get("windows") or {}).items():
        yield None, name, window
    for group, windows in (record.get("groups") or {}).items():
        for name, window in windows.items():
            yield group, name, window


def _number(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) and math.isfinite(value) else None


def _epoch(value: Any) -> int | None:
    value = _number(value)
    return int(value) if value is not None else None


def _spend_row(account: Account, period: str, used: float | None, cap: float | None,
               *, source: str | None = None) -> dict[str, Any]:
    label = SPEND_PERIOD_LABELS.get(period)
    if label is None:
        amount = period[:-1]
        unit = "day" if period.endswith("d") else "hour"
        label = f"{amount} {unit}{'' if amount == '1' else 's'}"
    # An OpenRouter key's own figures go under the account's pane section, when it has one.
    section = account.section if source == "openrouter" else None
    name = section or account.name
    row = {"account": account.name, "period": period, "label": f"{name} · {label}",
           "used_usd": used, "cap_usd": cap, "over_cap": used is not None and cap is not None and used >= cap}
    if source:
        row["source"] = source
    elif account.soft_spend_caps:
        row["soft"] = True
    if section:
        row["section"] = section
    return row


def snapshot(config: Config, *, refresh: bool = True, force: bool = False) -> dict[str, Any]:
    """Local usage feed, with a bounded refresh of the account observations."""

    from cli_subagents import claude_usage, openrouter
    from cli_subagents.limits import count_active

    claude = config.runtime("claude")
    keys = [account for account in claude.listed_accounts() if account.openrouter_weekly_cap_usd is not None]
    # Spend ledger imports and the active-job count scan files; run them with the provider
    # reads instead of trailing the refresh one account at a time.
    spend_accounts = [(name, runtime, account)
                      for name in NAMES
                      for runtime in (config.runtime(name),)
                      for account in runtime.listed_accounts()
                      if spend.configured(account)]
    with ThreadPoolExecutor(max_workers=2 + len(keys) + len(spend_accounts)) as pool:
        submitted_at = time.time()
        cli_read = pool.submit(claude_usage.observations, claude, refresh=refresh, force=force)
        counts_read = pool.submit(count_active, submitted_at)
        spend_reads = {(name, account.name): pool.submit(spend.snapshot, runtime, account,
                                                        now=submitted_at, wait_for_ledger=False)
                       for name, runtime, account in spend_accounts}
        key_reads = {account.name: pool.submit(openrouter.key_usage, account,
                     refresh=refresh and claude.enabled and account.enabled, force=force) for account in keys}
        if refresh:
            refresh_codex(config)
            refresh_antigravity(config.runtime("antigravity"), force=force)
    readings = cli_read.result()
    now = time.time()
    counts = counts_read.result()
    rows = []
    caps = []
    for name in NAMES:
        runtime = config.runtime(name)
        usage = accounts.load_usage(name)
        for account in runtime.listed_accounts():
            running = counts.on_account(name, account.name)
            # Local runners appear in both counts. Remote workers can hold
            # account slots without creating local job records.
            if name in ("claude", "codex"):
                try:
                    running = max(running, accounts.busy_slots(runtime, account))
                except OSError:
                    pass  # A read-only profile can still show the local job count.
            maximum = plans.account_cap(runtime, account)
            plan, _ = plans.effective_plan(runtime, account)
            record = usage.get(account.name) or {}
            plan = plan or record.get("plan")
            if (plan is None and name == "claude" and account.plan is None
                    and (account.is_primary or account.name in readings)):
                plan = plans.detect_claude_plan(account.home)
            # A pool cooldown refuses only that pool's jobs, so it never marks the
            # whole account as cooling down; keep the two apart in the feed.
            account_until = accounts.cooldown_until(record, now)
            pool_cooldowns = {}
            for pool_name, pool_record in (record.get("pools") or {}).items():
                pool_until = accounts.cooldown_until(pool_record, now)
                if pool_until is not None:
                    pool_cooldowns[pool_name] = _epoch(pool_until)
            until = account_until
            state = "ok"
            if not (runtime.enabled and account.enabled):
                state = "disabled"
            elif until:
                state = "cooldown"
            elif running >= maximum:
                state = "full"

            windows = []
            plan_seat = name == "claude" and account.name in readings
            reading = readings[account.name] if plan_seat else record
            checked_at = _epoch(reading.get("checked_at"))
            # ACCT-31: `updated` moves on any write; only a real observation counts.
            observed_at = _epoch(reading.get("observed_at"))
            if name != "opencode":
                for group, key, window in recorded_windows(reading):
                    label = WINDOW_LABELS.get(key)
                    if label is None or not isinstance(window, dict):
                        continue
                    reset = _number(window.get("resets_at"))
                    reset_passed = reset is not None and reset <= now
                    used = _number(window.get("utilization")) if observed_at else None
                    left = round(max(0, min(100, (1 - used) * 100)), 10) if used is not None and not reset_passed else None
                    row = {
                        "name": label, "group": group,
                        "left_percent": left, "resets_at": _epoch(reset),
                    }
                    if reset_passed:
                        row["reset_passed"] = True
                    windows.append(row)
            label = "OpenCode free" if name == "opencode" else account.label or account.name
            if account.is_primary and account.name == "primary":
                label = PRIMARY_LABELS.get(name, label)
            row = {
                "runtime": name, "account": account.name, "plan": plan, "state": state,
                "provider": name, "label": label, "kind": account_kind(account),
                "cooldown_until": _epoch(until), "pool_cooldowns": pool_cooldowns,
                "running_jobs": running, "max_jobs": maximum,
                "source": ("claude /usage" if plan_seat else SOURCES.get(name)) if windows else None,
                "updated_at": observed_at if windows else None,
                "windows": windows,
            }
            if account.is_primary:
                row["primary"] = True  # the main login, whatever it's called
            if plan_seat or (name == "claude" and account.is_primary) or name == "antigravity":
                row.update(checked_at=checked_at, check_failed=bool(reading.get("check_failed")),
                           check_error=reading.get("check_error") or None,
                           usage_stale=bool(reading.get("check_failed"))
                           or (observed_at is not None and now - observed_at > STALE_AFTER_SECONDS))
            rows.append(row)
            if not account.enabled:
                continue  # turned off: its key's spend may well be another account's too
            if spend.configured(account):
                summary = spend_reads[(name, account.name)].result()
                caps.extend(_spend_row(account, cap["spend_period"], cap["spent_usd"], cap["spend_cap_usd"])
                            for cap in summary["spend_caps"])
            if name == "claude" and account.name in key_reads:
                key = key_reads[account.name].result()
                caps.append(_spend_row(account, "month", key["monthly"], key["monthly_limit"], source="openrouter"))
                caps.append(_spend_row(account, "week", key["weekly"], account.openrouter_weekly_cap_usd, source="openrouter"))
    return {"generated_at": int(now), "accounts": rows, "spend": caps}


def _read_snapshot(path: Path) -> dict[str, Any] | None:
    try:
        if config_path().stat().st_mtime > path.stat().st_mtime:
            return None  # it may name accounts that were renamed or removed since
    except OSError:
        pass
    try:
        data = read_json(path)
    except OSError:
        return None
    if (isinstance(data, dict) and isinstance(data.get("generated_at"), int)
            and isinstance(data.get("accounts"), list) and isinstance(data.get("spend"), list)):
        # Older snapshots showed the primary seat's last job event as if it were
        # the plan reading. Keep the warm snapshot usable while prompting a refresh.
        for row in data["accounts"]:
            if (isinstance(row, dict) and row.get("runtime") == "claude" and row.get("account") == "primary"
                    and "checked_at" not in row):
                row.update(checked_at=None, updated_at=None, source=None, windows=[])
                data["refresh_pending"] = True
        return data
    return None


def json_snapshot(load_config: Callable[[], Config], *, cached: bool, force: bool = False) -> dict[str, Any]:
    """Share one atomic snapshot across sessions. A warm read skips the writer lock."""

    path = state_dir() / "usage-snapshot.json"
    if cached and (saved := _read_snapshot(path)) is not None:
        return saved
    try:
        lock = try_lock(path.with_suffix(".lock"), timeout=0 if cached else 10)
    except OSError:
        lock = None
    if lock is None:
        if cached and (saved := _read_snapshot(path)) is not None:
            return saved
        data = snapshot(load_config(), refresh=not cached, force=force)
        return {**data, "refresh_pending": True} if cached else data
    try:
        if cached and (saved := _read_snapshot(path)) is not None:
            return saved
        data = snapshot(load_config(), refresh=not cached, force=force)
        if cached:
            data["refresh_pending"] = True
        try:
            write_json(path, data)
        except OSError:
            pass  # a read-only state directory still permits a fresh report
        return data
    finally:
        unlock(lock)


def render(snapshot: dict[str, Any]) -> str:
    now = snapshot["generated_at"]
    lines = []
    for row in snapshot["accounts"]:
        line = f"{NAMES[row['runtime']]} {row['account']}"
        if row["plan"]:
            line += f" ({row['plan']})"
        line += f"  {row['state']}  {row['running_jobs']}/{row['max_jobs']} jobs"
        if row["cooldown_until"]:
            line += f"  cooldown until {reset_text(row['cooldown_until'], now)}"
        for pool_name, pool_until in sorted((row.get("pool_cooldowns") or {}).items()):
            line += (f"  {pool_name.capitalize()} cooling down until "
                     f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(pool_until))}")
        stale = bool(row.get("check_failed") or row.get("usage_stale")
                     or (row.get("updated_at") and now - row["updated_at"] > STALE_AFTER_SECONDS))
        if row.get("check_failed"):
            line += "  usage check failed; figures stale"
            when = row.get("updated_at") or row.get("checked_at")
            if when:
                line += f" since {time.strftime('%Y-%m-%d %H:%M', time.localtime(when))}"
            if row.get("check_error"):
                line += f" ({row['check_error']})"
        elif stale and row.get("updated_at"):
            line += f"  figures stale since {time.strftime('%Y-%m-%d %H:%M', time.localtime(row['updated_at']))}"
        if row.get("updated_at") and row["source"] == "claude /usage":
            line += f"  observed {datetime.fromtimestamp(row['updated_at'], timezone.utc).isoformat()}"
        lines.append(line)
        for window in row["windows"]:
            label = " ".join(filter(None, (window["group"], window["name"])))
            left = window["left_percent"]
            detail = f"{left:g}% left" if left is not None else "usage unknown"
            if window["resets_at"]:
                detail += f", resets {reset_text(window['resets_at'], now)}"
            if stale and left is not None:
                detail += " (stale)"
            lines.append(f"  {label}  {detail}")
    for cap in snapshot["spend"]:
        used = cap["used_usd"]
        detail = f"${used:.2f} used" if used is not None else "spend unknown"
        limit = "" if cap["cap_usd"] is None else f" / ${cap['cap_usd']:.2f} {'soft ' if cap.get('soft') else ''}cap"
        lines.append(f"{cap['account']}  {cap['period']}  {detail}{limit}")
    return "\n".join(lines)


def _hours(seconds: float) -> str:
    return f"{round(seconds / 60)} min" if seconds < 5400 else f"{round(seconds / 3600)} h"


def reset_text(resets_at: float, now: float) -> str:
    """When a usage window resets, in local time, e.g. '2026-10-18 01:26 (in 4 h 15 min)'."""

    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(resets_at))
    if resets_at <= now:
        return f"{when} (passed; that window's figure is out of date)"
    days, rest = divmod(round((resets_at - now) / 60), 1440)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"{when} (in {days} d {hours} h)"
    return f"{when} (in {hours} h {minutes} min)" if hours else f"{when} (in {minutes} min)"


def _account_text(runtime: RuntimeConfig, account: Any, record: dict[str, Any], now: float,
                  model: str | None = None) -> str | None:
    cooling = accounts.cooldown_until(record, now)
    tags = []
    if account.fallback:
        tags.append("fallback")
    if account.explicit_only:
        tags.append("explicit-only")
    if not account.enabled:
        tags.append("disabled")
    tag = (" " + " ".join(tags)) if tags else ""
    if cooling:
        return f"{account.name}{tag} at its limit until {time.strftime('%H:%M', time.localtime(cooling))}"
    open_windows = {
        (group, name): window
        for group, name, window in recorded_windows(record)
        if isinstance(window, dict)
        and isinstance(window.get("utilization"), (int, float))
        and not (isinstance(window.get("resets_at"), (int, float)) and window["resets_at"] <= now)
    }
    if not open_windows or accounts.cooldown_probe_due(record, now):
        return f"{account.name}{tag}" if tags else None
    # The headline leads with the requested model's group; with no model named,
    # Antigravity leads with Gemini. Other groups follow after it.
    preferred = None
    if runtime.runtime == "antigravity":
        wanted = (model or "").lower()
        if wanted.startswith(("claude-", "gpt-")):
            preferred = "Claude and GPT models"
        else:  # Gemini, no model named, or an unknown prefix: Gemini leads
            preferred = "Gemini Models"
    candidates = {key: value for key, value in open_windows.items()
                  if preferred is None or key[0] == preferred} or open_windows
    (group, name), window = max(candidates.items(), key=lambda item: item[1]["utilization"])
    left = max(0, round((1 - float(window["utilization"])) * 100))
    detail = [" ".join(filter(None, (group, WINDOW_LABELS.get(name, name))))]
    resets = window.get("resets_at")
    if isinstance(resets, (int, float)):
        detail.append(f"resets {time.strftime('%H:%M', time.localtime(resets))}")
    age = _age(record, now)
    if record.get("check_failed"):
        detail.append(f"check failed; stale figures as of {_hours(age)} ago" if age is not None
                      else "check failed; stale figures")
    elif age is not None and age > STALE_AFTER_SECONDS:
        detail.append(f"as of {_hours(age)} ago")
    text = f"{account.name}{tag} {left}% left ({', '.join(detail)})"
    if preferred is not None:
        extras = []
        for other in dict.fromkeys(item_group for item_group, _ in open_windows):
            if other == group:
                continue
            (_, other_name), other_window = max(
                ((key, value) for key, value in open_windows.items() if key[0] == other),
                key=lambda item: item[1]["utilization"])
            other_left = max(0, round((1 - float(other_window["utilization"])) * 100))
            extras.append(f"{other} {WINDOW_LABELS.get(other_name, other_name)} {other_left}% left")
        if extras:
            text += "; " + "; ".join(extras)
    return text


def room_line(config: Config, runtimes: list[str] | None = None, now: float | None = None,
              model: str | None = None, model_runtime: str | None = None) -> str:
    """One line: the room each runtime's accounts have left, from what is known. Empty if nothing is.

    `model` steers only the Antigravity section, and only when it belongs to an
    Antigravity job: `model_runtime="antigravity"`, or a single-runtime
    Antigravity call. A model from any other runtime's job must not make the
    Antigravity section lead with its group, so other callers pass no steer.
    """

    steer = model if model_runtime == "antigravity" or (
        model_runtime is None and runtimes == ["antigravity"]) else None

    from cli_subagents import openrouter
    from cli_subagents.limits import _available_runtime, count_active

    now = now or time.time()
    parts = []
    counts = count_active(now)
    for name in runtimes or list(NAMES):
        runtime = config.runtime(name)
        usage = accounts.load_usage(name)
        listed = runtime.listed_accounts()
        state = quota.pool_state(runtime, counts, now)
        texts = []
        for account in listed:
            record = usage.get(account.name) or {}
            # The requested model only steers the Antigravity groups; other
            # runtimes keep their prior, model-free headline and room cap.
            text = _account_text(runtime, account, record, now,
                                 steer if name == "antigravity" else None)
            if spend.configured(account):
                text = (text or account.name) + " [" + spend.describe(spend.snapshot(runtime, account, now=now)) + "]"
            if account.openrouter_weekly_cap_usd is not None:
                used = openrouter.weekly_usage(account, now)
                text = (text or account.name) + " [" + openrouter.describe(account, used) + "]"
            pools = quota.pool_report(runtime, account.name, state, record, now)
            if pools:
                text = (text or account.name) + " [" + "; ".join(pool["state"] for pool in pools) + "]"
            if text:
                texts.append(text)
        cap, left = quota.room_cap(runtime, now, steer if name == "antigravity" else None)
        if cap is not None:
            detail = f"{left:g}% left" if left is not None else "no usage data"
            effective = min(cap, runtime.max_jobs) if runtime.max_jobs is not None else cap
            texts.append(f"{cap} jobs at a time (max_jobs_by_room, {detail}; {counts.by_runtime.get(name, 0)} running; effective runtime cap {effective})")
        if texts or runtime.pools or cap is not None:
            parts.append(f"{NAMES[name]} " + ", ".join(texts))
        elif _available_runtime(name):
            count = len(runtime.worker_accounts())
            noun = "account" if count == 1 else "accounts"
            parts.append(f"{NAMES[name]} {count} {noun} (no usage data)")
    return ("Room: " + " · ".join(parts)) if parts else ""


def cached_snapshot() -> dict[str, Any] | None:
    """Read the last report without starting refresh, job recovery or ledger maintenance."""
    return _read_snapshot(state_dir() / "usage-snapshot.json")
