"""Account usage from existing jobs, local Codex rollouts and agy's usage command.

Nothing here calls a model or starts a job.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from collections.abc import Callable
import math
import subprocess
import time
from pathlib import Path
from typing import Any

from cli_subagents import accounts, openrouter, plans, quota, spend
from cli_subagents.config import Account, Config, RuntimeConfig, state_dir
from cli_subagents.fsutil import file_lock, read_json, try_lock, unlock, write_json
from cli_subagents.limits import NAMES
from cli_subagents.runtimes.antigravity import AntigravityRuntime

STALE_AFTER_SECONDS = 1800
MAX_ROLLOUTS_TRIED = 5
WINDOW_LABELS = {"five_hour": "5h", "seven_day": "week", "primary": "5h", "secondary": "week"}
SOURCES = {"claude": "claude rate-limit event", "codex": "codex rollout", "antigravity": "agy usage"}
AGY_CACHE_SECONDS = 180
AGY_RETRY_SECONDS = 60
PRIMARY_LABELS = {"claude": "CLI seat", "codex": "Main", "antigravity": "Main"}
SPEND_PERIOD_LABELS = {"day": "today", "week": "this week", "month": "this month",
                       "total": "all time", "36500d": "all time"}


def newest_rollouts(home: Path, limit: int = MAX_ROLLOUTS_TRIED) -> list[Path]:
    """Newest rollout files first: <home>/sessions/YYYY/MM/DD/rollout-*.jsonl, newest day folders first."""

    found: list[Path] = []
    root = home / "sessions"
    try:
        for year in sorted((p for p in root.iterdir() if p.is_dir()), reverse=True):
            for month in sorted((p for p in year.iterdir() if p.is_dir()), reverse=True):
                for day in sorted((p for p in month.iterdir() if p.is_dir()), reverse=True):
                    files = sorted(day.glob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
                    found.extend(files)
                    if len(found) >= limit:
                        return found[:limit]
    except OSError:
        pass
    return found[:limit]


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
                limits = last_rate_limits(path)
                if not limits:
                    continue
                raw_plan = limits.get("plan_type")
                if detected_plan is None and isinstance(raw_plan, str):
                    detected_plan = plans.normalize_plan(raw_plan)
                windows = usage_windows(limits)
                if not windows:
                    continue
                observed = path.stat().st_mtime
                if observed > float(record.get("observed_at") or record.get("updated") or 0):
                    accounts.update_usage("codex", account.name, windows=windows, observed_at=observed,
                                          plan=detected_plan)
                    detected_plan = None
                break
            if detected_plan and detected_plan != record.get("plan"):
                accounts.update_usage("codex", account.name, plan=detected_plan)
        except Exception:
            continue  # a convenience: never fail a start over an unreadable file


def _agy_refresh_due(record: dict[str, Any], now: float, checked_since: float) -> bool:
    checked_at = record.get("checked_at") or 0
    if not checked_at:
        return True
    if record.get("check_failed") or not record.get("groups"):
        return now - checked_at >= AGY_RETRY_SECONDS
    return now - checked_at >= AGY_CACHE_SECONDS or checked_at < checked_since


def refresh_antigravity(config: RuntimeConfig, *, account: Account | None = None,
                        checked_since: float = 0) -> None:
    """Refresh expired account observations, with a cross-process lock and a short timeout."""

    runtime = AntigravityRuntime()
    try:
        with file_lock(state_dir() / "agy-usage-refresh.lock", timeout=0):
            now = time.time()
            usage = accounts.load_usage("antigravity")
            pending = [
                item for item in ([account] if account else config.listed_accounts())
                if _agy_refresh_due(usage.get(item.name) or {}, now, checked_since)
            ]
            if not pending:
                return
            command = runtime.usage_command(config)

            def read_groups(item: Account) -> dict:
                try:
                    return runtime.usage_windows(config, item, command) if command else {}
                except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
                    return {}

            # Per-account calls have independent environments and run within one timeout budget.
            with ThreadPoolExecutor(max_workers=len(pending)) as pool:
                requests = {pool.submit(read_groups, item): item for item in pending}
                for request in as_completed(requests):
                    item, groups = requests[request], request.result()
                    checked_at = time.time()
                    observation = {"groups": groups, "observed_at": checked_at} if groups else {}
                    accounts.update_usage("antigravity", item.name, checked_at=checked_at,
                                          check_failed=not groups, **observation)
    except Exception:
        pass  # a refresh must never prevent admission


def _age(record: dict[str, Any], now: float) -> float:
    return now - float(record.get("observed_at") or record.get("updated") or now)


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


def _spend_row(account: Account, period: str, used: float | None, cap: float) -> dict[str, Any]:
    label = SPEND_PERIOD_LABELS.get(period)
    if label is None:
        amount = period[:-1]
        unit = "day" if period.endswith("d") else "hour"
        label = f"{amount} {unit}{'' if amount == '1' else 's'}"
    name = "DeepSeek" if account.name == "deepseek" else account.name
    return {"account": account.name, "period": period, "label": f"{name} · {label}",
            "used_usd": used, "cap_usd": cap, "over_cap": used is not None and used >= cap}


def snapshot(config: Config) -> dict[str, Any]:
    """Local usage feed, with a bounded refresh of the account observations."""

    from cli_subagents.limits import count_active

    refresh_codex(config)
    refresh_antigravity(config.runtime("antigravity"))
    now = time.time()
    counts = count_active(now)
    rows = []
    caps = []
    for name in NAMES:
        runtime = config.runtime(name)
        usage = accounts.load_usage(name)
        for account in runtime.listed_accounts():
            running = counts.on_account(name, account.name)
            maximum = plans.account_cap(runtime, account)
            plan, _ = plans.effective_plan(runtime, account)
            record = usage.get(account.name) or {}
            plan = plan or record.get("plan")
            if plan is None and name == "claude" and account.is_primary and account.plan is None:
                plan = plans.detect_claude_plan(account.home)
            ends = [accounts.cooldown_until(record, now)]
            ends.extend(accounts.cooldown_until(pool, now) for pool in (record.get("pools") or {}).values())
            until = max((value for value in ends if value is not None), default=None)
            state = "ok"
            if not (runtime.enabled and account.enabled):
                state = "disabled"
            elif until:
                state = "cooldown"
            elif running >= maximum:
                state = "full"

            windows = []
            if name != "opencode":
                for group, key, window in recorded_windows(record):
                    label = WINDOW_LABELS.get(key)
                    if label is None or not isinstance(window, dict):
                        continue
                    reset = _number(window.get("resets_at"))
                    reset_passed = reset is not None and reset <= now
                    used = _number(window.get("utilization"))
                    left = round(max(0, min(100, (1 - used) * 100)), 10) if used is not None and not reset_passed else None
                    row = {
                        "name": label, "group": group,
                        "left_percent": left, "resets_at": _epoch(reset),
                    }
                    if reset_passed:
                        row["reset_passed"] = True
                    windows.append(row)
            label = "OpenCode free" if name == "opencode" else account.name
            if account.is_primary:
                label = PRIMARY_LABELS.get(name, label)
            rows.append({
                "runtime": name, "account": account.name, "plan": plan, "state": state,
                "provider": name, "label": label,
                "cooldown_until": _epoch(until), "running_jobs": running, "max_jobs": maximum,
                "source": SOURCES.get(name) if windows else None,
                "updated_at": _epoch(record.get("observed_at") or record.get("updated")) if windows else None,
                "windows": windows,
            })
            if spend.configured(account):
                summary = spend.snapshot(runtime, account, now=now, wait_for_ledger=False)
                caps.extend(_spend_row(account, cap["spend_period"], cap["spent_usd"], cap["spend_cap_usd"])
                            for cap in summary["spend_caps"])
            if account.openrouter_weekly_cap_usd is not None:
                used = openrouter.weekly_usage(account, now, cached_only=True)
                caps.append(_spend_row(account, "week", used, account.openrouter_weekly_cap_usd))
    return {"generated_at": int(now), "accounts": rows, "spend": caps}


def _read_snapshot(path: Path) -> dict[str, Any] | None:
    try:
        data = read_json(path)
    except OSError:
        return None
    if (isinstance(data, dict) and isinstance(data.get("generated_at"), int)
            and isinstance(data.get("accounts"), list) and isinstance(data.get("spend"), list)):
        return data
    return None


def json_snapshot(load_config: Callable[[], Config], *, cached: bool) -> dict[str, Any]:
    """Share one atomic snapshot across sessions. A warm read skips the writer lock."""

    path = state_dir() / "usage-snapshot.json"
    if cached and (saved := _read_snapshot(path)) is not None:
        return saved
    try:
        lock = try_lock(path.with_suffix(".lock"), timeout=10)
    except OSError:
        lock = None
    if lock is None:
        if cached and (saved := _read_snapshot(path)) is not None:
            return saved
        return snapshot(load_config())
    try:
        if cached and (saved := _read_snapshot(path)) is not None:
            return saved
        data = snapshot(load_config())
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
        lines.append(line)
        for window in row["windows"]:
            label = " ".join(filter(None, (window["group"], window["name"])))
            left = window["left_percent"]
            detail = f"{left:g}% left" if left is not None else "usage unknown"
            if window["resets_at"]:
                detail += f", resets {reset_text(window['resets_at'], now)}"
            lines.append(f"  {label}  {detail}")
    for cap in snapshot["spend"]:
        used = cap["used_usd"]
        detail = f"${used:.2f} used" if used is not None else "spend unknown"
        lines.append(f"{cap['account']}  {cap['period']}  {detail} / ${cap['cap_usd']:.2f} cap")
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


def _account_text(runtime: RuntimeConfig, account: Any, record: dict[str, Any], now: float) -> str | None:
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
    (group, name), window = max(open_windows.items(), key=lambda item: item[1]["utilization"])
    left = max(0, round((1 - float(window["utilization"])) * 100))
    detail = [" ".join(filter(None, (group, WINDOW_LABELS.get(name, name))))]
    resets = window.get("resets_at")
    if isinstance(resets, (int, float)):
        detail.append(f"resets {time.strftime('%H:%M', time.localtime(resets))}")
    age = _age(record, now)
    if age > STALE_AFTER_SECONDS:
        detail.append(f"as of {_hours(age)} ago")
    return f"{account.name}{tag} {left}% left ({', '.join(detail)})"


def room_line(config: Config, runtimes: list[str] | None = None, now: float | None = None) -> str:
    """One line: the room each runtime's accounts have left, from what is known. Empty if nothing is."""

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
            text = _account_text(runtime, account, record, now)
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
        cap, left = quota.room_cap(runtime, now)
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
