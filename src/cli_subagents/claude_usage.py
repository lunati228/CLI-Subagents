"""Read each subscription seat's plan limits through Claude Code's built-in /usage."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cli_subagents.config import Account, RuntimeConfig, account_kind, state_dir
from cli_subagents.fsutil import file_lock, no_window_kwargs, read_json, write_json
from cli_subagents.runtimes.claude import ClaudeRuntime

CACHE_SECONDS = 180
RETRY_SECONDS = 60
# When `/usage` reached a model instead of being answered locally, wait this long before asking again,
# so a Claude Code that stops treating it as a local command cannot spend a request every minute.
MODEL_TURN_BACKOFF_SECONDS = 1800
# If Claude Code ever sends `/usage` to a model, it goes to the cheapest one at low effort.
USAGE_MODEL = ("--model", "claude-haiku-5-5", "--effort", "low")
USAGE_TIMEOUT_SECONDS = 15
# With USAGE_TIMEOUT_SECONDS this stays inside the Usage pane's 22 s budget for one refresh.
USAGE_VERSION_TIMEOUT_SECONDS = 6


class ModelTurn(Exception):
    """`/usage` was answered by a model, not locally."""
# Earlier releases may send the text as a model prompt.
MIN_PRINTED_USAGE = (2, 1, 178)
USAGE_LABEL = re.compile(r"Current (session|week(?: \((?:all models|Fable)\))?):\s*(.*)", re.IGNORECASE)
USED = re.compile(r"(\d+(?:\.\d+)?)% used", re.IGNORECASE)
RESET = re.compile(r"(?:(\w{3} \d{1,2})(?:,| at)\s+)?(\d{1,2}(?::\d{2})?[ap]m)(?: \(([^)]+)\))?",
                   re.IGNORECASE)


def _reset_epoch(text: str, now: float) -> float | None:
    match = RESET.fullmatch(text)
    if not match:
        return None
    date, clock, zone = match.groups()
    tz = None
    if zone in ("UTC", "GMT"):
        tz = timezone.utc
    elif zone:
        try:
            tz = ZoneInfo(zone)
        except ZoneInfoNotFoundError:
            if os.name != "nt":
                return None
            # The probe inherits the system zone. Windows Python may lack IANA data,
            # but a naive datetime uses the same local Windows time zone.
    today = datetime.fromtimestamp(now, tz)
    try:
        parsed_time = datetime.strptime(clock, "%I:%M%p" if ":" in clock else "%I%p")
        reset = today.replace(hour=parsed_time.hour, minute=parsed_time.minute, second=0, microsecond=0)
        if date:
            parsed_date = datetime.strptime(f"2000 {date}", "%Y %b %d")
            reset = reset.replace(month=parsed_date.month, day=parsed_date.day)
            if (today - reset).days > 180:
                reset = reset.replace(year=reset.year + 1)
            elif (reset - today).days > 180:
                reset = reset.replace(year=reset.year - 1)
        elif reset <= today:
            reset += timedelta(days=1)
    except ValueError:
        return None
    return reset.timestamp()


def parse_windows(text: str, now: float) -> dict[str, Any]:
    """The plan windows `/usage` printed, or {} when one of them can't be read.

    A figure is followed by parts split by "·" in no fixed set: 2.1.354 added "17m of 5h" and
    "day 5 of 7" ahead of the reset. Unknown parts are skipped. A window with no readable figure fails
    the whole reading, because leaving it out would show a full seat as one with room.
    """

    windows: dict[str, Any] = {}
    groups: dict[str, Any] = {}
    for line in text.splitlines():
        match = USAGE_LABEL.fullmatch(line.strip())
        if not match:
            continue
        label = match.group(1).lower()
        figure, *parts = (part.strip() for part in match.group(2).split("·"))
        used = USED.fullmatch(figure)
        if not used:
            return {}
        reset = next((part[7:] for part in parts if part.lower().startswith("resets ")), None)
        window = {"utilization": min(float(used.group(1)), 100) / 100,
                  "resets_at": _reset_epoch(reset, now) if reset else None}
        if label == "week (fable)":
            groups["Fable"] = {"seven_day": window}
        else:
            windows["five_hour" if label == "session" else "seven_day"] = window
    return {"windows": windows, "groups": groups} if windows or groups else {}


def _has_oauth_account(home: Any) -> bool:
    """Whether `<home>/.claude.json` carries a subscription login (`oauthAccount`), and nothing else."""

    from pathlib import Path

    home = Path(home).expanduser()
    candidates = [home / ".claude.json"]
    if home == Path.home() / ".claude":
        candidates.append(Path.home() / ".claude.json")
    for path in candidates:
        try:
            state = read_json(path)
        except OSError:
            continue
        account = state.get("oauthAccount") if isinstance(state, dict) else None
        if isinstance(account, dict) and account:
            return True
    return False


def is_subscription(account: Account) -> bool:
    """Whether `/usage` can read this account's plan limits: a subscription login, no API endpoint."""

    # An API-key or OpenRouter account (configured `kind`, or a base URL or key in its own
    # settings.json) has no plan limits: asking would only spend a request.
    if account_kind(account) != "subscription":
        return False
    return _has_oauth_account(account.home)


def subscription_accounts(config: RuntimeConfig) -> list[Account]:
    return [account for account in config.listed_accounts() if is_subscription(account)]


def _state_path(home: Any):
    digest = hashlib.sha256(str(home).encode("utf-8")).hexdigest()[:12]
    return state_dir() / f"claude-plan-usage-{digest}.json"


def _options(config: RuntimeConfig, account: Account) -> dict[str, Any]:
    env = ClaudeRuntime().account_env(config, account)
    env.pop("TZ", None)
    env.update(CLAUDE_CONFIG_DIR=str(account.home), MSYS_NO_PATHCONV="1", DISABLE_AUTOUPDATER="1")
    return dict(capture_output=True, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                cwd=state_dir(), env=env, **no_window_kwargs())


def _probe_command(config: RuntimeConfig, account: Account) -> list[str] | None:
    """The claude binary, if this release prints `/usage` itself; one probe serves every seat."""

    command = ClaudeRuntime().find_binary(config)
    if not command:
        return None
    version = subprocess.run([*command, "--version"], timeout=USAGE_VERSION_TIMEOUT_SECONDS,
                             **_options(config, account))
    release = re.match(r"(\d+)\.(\d+)\.(\d+)\b", version.stdout or "")
    if version.returncode or not release or tuple(map(int, release.groups())) < MIN_PRINTED_USAGE:
        return None
    return command


class _ProbeOnce:
    """Probes the binary on first use only, so cached seats cost no probe at all."""

    def __init__(self, config: RuntimeConfig, account: Account):
        self._config, self._account = config, account
        self._lock = threading.Lock()
        self._command: list[str] | bool | None = None

    def command(self) -> list[str] | bool:
        with self._lock:
            if self._command is None:
                self._command = _probe_command(self._config, self._account) or False
            return self._command


def _read(config: RuntimeConfig, account: Account, shared: _ProbeOnce | None = None) -> dict[str, Any]:
    command = shared.command() if shared is not None else _probe_command(config, account)
    if not command:
        return {}
    options = _options(config, account)
    result = subprocess.run([*command, "-p", "/usage", "--output-format", "json", "--no-session-persistence",
                             "--strict-mcp-config", "--tools", "", "--setting-sources", "", *USAGE_MODEL],
                            timeout=USAGE_TIMEOUT_SECONDS, **options)
    if result.returncode:
        return {}
    reply = json.loads(result.stdout)
    if not isinstance(reply, dict):
        return {}
    if reply.get("num_turns") or reply.get("total_cost_usd") or reply.get("modelUsage"):
        raise ModelTurn()
    if reply.get("is_error") or reply.get("num_turns") != 0 or not isinstance(reply.get("result"), str):
        return {}
    return parse_windows(reply["result"], time.time())


def observation(config: RuntimeConfig, *, refresh: bool, force: bool = False,
                account: Account | None = None, shared: _ProbeOnce | None = None) -> dict[str, Any]:
    """Keep one seat's plan reading separate from the runner's rate-limit events."""

    account = account if account is not None else config.primary_account()
    if not is_subscription(account):
        return {}
    path = _state_path(account.home)
    legacy_path = state_dir() / "claude-plan-usage.json"
    home = str(account.home)

    def saved() -> dict[str, Any]:
        record = read_json(path)
        if isinstance(record, dict) and record.get("home") == home:
            return record
        legacy = read_json(legacy_path)
        return legacy if isinstance(legacy, dict) and legacy.get("home") == home else {}

    record: dict[str, Any] = {}
    try:
        record = saved()
        if not (refresh and config.enabled and account.enabled and account.home.is_dir()):
            return record
        with file_lock(path.with_suffix(".lock"), timeout=0):
            record = saved()
            interval = RETRY_SECONDS if record.get("check_failed") else CACHE_SECONDS
            if record.get("model_turn"):
                interval = MODEL_TURN_BACKOFF_SECONDS
            checked_at = record.get("checked_at")
            # Even a forced refresh waits out the back-off: each try after a model turn costs a request.
            if ((not force or record.get("model_turn")) and isinstance(checked_at, (int, float))
                    and 0 <= time.time() - checked_at < interval):
                return record
            model_turn = False
            try:
                windows = _read(config, account, shared)
            except ModelTurn:
                windows, model_turn = {}, True
            except (OSError, ValueError, TypeError, subprocess.SubprocessError):
                windows = {}
            now = time.time()
            record.update(home=home, checked_at=now, check_failed=not windows, model_turn=model_turn)
            if windows:
                record.update(windows, observed_at=now)
            write_json(path, record)
    except OSError:
        pass  # The last reading remains usable when another process owns the refresh lock.
    return record


def observations(config: RuntimeConfig, *, refresh: bool, force: bool = False,
                 accounts: list[Account] | None = None) -> dict[str, dict[str, Any]]:
    """The reading of every listed subscription seat, or of `accounts`, by account name, in listed order.

    Seats read in parallel (each still one `/usage` at a time behind its own home's lock) behind
    one shared version probe, so a refresh costs the slowest seat, not their sum.
    """

    accounts = subscription_accounts(config) if accounts is None else accounts
    if not accounts:
        return {}
    shared = _ProbeOnce(config, accounts[0])

    def read(account: Account) -> dict[str, Any]:
        try:
            return observation(config, refresh=refresh, force=force, account=account, shared=shared)
        except Exception:
            return {}

    with ThreadPoolExecutor(max_workers=len(accounts)) as pool:
        futures = {account.name: pool.submit(read, account) for account in accounts}
    return {account.name: futures[account.name].result() for account in accounts}
