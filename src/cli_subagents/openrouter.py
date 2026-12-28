"""Soft weekly cap on an account's OpenRouter key (openrouter_weekly_cap_usd).

For a Claude account whose own settings.json points Claude Code at OpenRouter, csa asks
OpenRouter what the key has spent this UTC week (Monday to Sunday) before a new start.
The figure is the key's total, so spending outside csa counts too. At or above the cap,
new starts are refused like a quota step and override_spend lets one through; running jobs
are never touched. When OpenRouter can't be reached, the start goes ahead with a warning.

Claude Code's own cost estimate is not used: it prices unknown models far too high.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import time
from datetime import datetime, timedelta, timezone
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from cli_subagents.account_names import Records, own_name
from cli_subagents.config import Account, state_dir
from cli_subagents.fsutil import file_lock, read_json, write_json

KEY_URL = "https://openrouter.ai/api/v1/key"
OPENROUTER_HOST = "openrouter.ai"
CACHE_SECONDS = 60
TIMEOUT_SECONDS = 5


def _is_openrouter_origin(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if (parsed.hostname or "").lower() != OPENROUTER_HOST:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    return port in (None, 443)


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse cross-origin redirects so the OpenRouter bearer token never leaves https://openrouter.ai."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        if not _is_openrouter_origin(resolved):
            raise urllib.error.HTTPError(newurl, code, "refused cross-origin redirect for OpenRouter key", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def api_key(account: Account) -> str | None:
    """The OpenRouter key the account's own settings.json gives Claude Code, if it uses OpenRouter."""

    settings = read_json(account.home / "settings.json", {}) or {}
    env = settings.get("env") if isinstance(settings, dict) else None
    if not isinstance(env, dict) or not _is_openrouter_origin(str(env.get("ANTHROPIC_BASE_URL") or "")):
        return None
    key = env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")
    return str(key) if key else None


def _fetch(key: str) -> dict[str, Any]:
    opener = urllib.request.build_opener(_SameOriginRedirectHandler())
    request = urllib.request.Request(KEY_URL, headers={"Authorization": f"Bearer {key}"})
    with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
        return json.load(response)["data"]


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def _cache(path: Path) -> dict[str, Any]:
    cache = read_json(path, {}) or {}
    return Records("claude", cache if isinstance(cache, dict) else {}, _newer)


def _newer(one: Any, other: Any) -> Any:
    return max((one, other), key=lambda entry: (_number(entry.get("at")) or 0) if isinstance(entry, dict) else -1)


def _entry(path: Path, account: Account) -> dict[str, Any]:
    entry = _cache(path).get(account.name)
    if not isinstance(entry, dict):
        return {}
    if "fingerprint" not in entry:
        return entry  # legacy pre-ACCT-21 entry: accepted as before (migration)
    key = api_key(account)
    if not key or entry.get("fingerprint") != _fingerprint(key):
        return {}  # ACCT-21: no key, or the cached figure belongs to another key
    return entry


def _refresh(path: Path, account: Account, now: float) -> dict[str, Any]:
    try:
        key = api_key(account)
        if not key:
            return {}
        data = _fetch(key)
        fingerprint = _fingerprint(key)
        entry = {
            "fingerprint": fingerprint, "week": _period_start(now, "weekly"),
            "at": now, "usage_weekly": _number(data.get("usage_weekly")),
            "usage_monthly": _number(data.get("usage_monthly")),
            "monthly_limit": _number(data.get("limit")) if data.get("limit_reset") == "monthly" else None,
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    try:
        with file_lock(path.with_suffix(".lock"), timeout=1):
            cache = _cache(path)
            previous = cache.get(account.name)
            if (isinstance(previous, dict) and previous.get("fingerprint") == fingerprint
                    and (_number(previous.get("at")) or 0) > now):
                return previous
            cache[own_name("claude", account.name)] = entry
            write_json(path, cache)
    except OSError:
        pass  # The live response is usable without a cache.
    return entry


def _period_start(now: float, period: str) -> float:
    today = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=today.weekday()) if period == "weekly" else today.replace(day=1)
    return start.timestamp()


def _in_period(entry: dict[str, Any], now: float, period: str) -> float | None:
    at = _number(entry.get("at")) or 0
    return _number(entry.get(f"usage_{period}")) if _period_start(now, period) <= at <= now else None


def _cached_usage(account: Account) -> tuple[Path, dict[str, Any]]:
    path = state_dir() / "openrouter-usage.json"
    try:
        entry = _entry(path, account)
    except OSError:
        entry = {}
    return path, entry


def key_usage(account: Account, *, refresh: bool, force: bool = False) -> dict[str, float | None]:
    """The pane's two spend periods from one read, with a same-period cache fallback."""

    now = time.time()
    path, entry = _cached_usage(account)
    at = _number(entry.get("at")) or 0
    expires = max(_period_start(now, "weekly"), _period_start(now, "monthly"))
    if refresh and (force or "usage_monthly" not in entry or at < expires or not 0 <= now - at < CACHE_SECONDS):
        entry = _refresh(path, account, now) or entry
    return {"weekly": _in_period(entry, now, "weekly"), "monthly": _in_period(entry, now, "monthly"),
            "monthly_limit": _number(entry.get("monthly_limit"))}


def weekly_usage(account: Account, now: float | None = None, *, cached_only: bool = False) -> float | None:
    """USD the account's OpenRouter key spent this UTC week, or None when unknown."""

    now = time.time() if now is None else now
    path, entry = _cached_usage(account)
    used = _in_period(entry, now, "weekly")
    if cached_only or (used is not None and 0 <= now - (_number(entry.get("at")) or 0) < CACHE_SECONDS):
        return used
    return _in_period(_refresh(path, account, now), now, "weekly")


def describe(account: Account, used: float | None) -> str:
    spent = f"${used:.2f}" if used is not None else "unknown"
    return f"OpenRouter key {spent} / ${account.openrouter_weekly_cap_usd:.2f} this week, soft cap"


def refusal(account: Account, used: float) -> str:
    return (f"Account '{account.name}': its OpenRouter key has spent ${used:.2f} this week, at or over the "
            f"${account.openrouter_weekly_cap_usd:.2f} soft cap (openrouter_weekly_cap_usd; the week resets Monday "
            "00:00 UTC). Use another pool, or only if the user explicitly asks to go over it, start again with "
            "override_spend=<their words> (flag --override-spend).")
