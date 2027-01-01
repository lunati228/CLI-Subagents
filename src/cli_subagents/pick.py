"""`csa pick`: which pool should take this piece of work, best first, and how to start it.

The order comes from the user's `pick.toml` and is never recomputed: a tier's row, changed only by
the rule the user wrote for the kind of work. csa adds what it knows locally: which pools have room,
which account the calling session is on, and the exact start line for the calling app.
It advises. It starts nothing, calls no model and refreshes no usage figures.

Config format and examples: docs/pick.md.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import shlex
import time
import tomllib
from typing import Any

from cli_subagents import accounts, limits, model_rules, pins, plans, quota, spend
from cli_subagents.config import Account, Config, RUNTIMES, RuntimeConfig, config_path, home, load_config, state_dir
from cli_subagents.hosts import HOST_LABELS, HOSTS, _checkout_root, detect_host

SHOWN = 3  # pools printed with their start line, so an answer stays at about 15 lines; the rest are named
STALE_SECONDS = 1800  # as in `csa usage`
LOW_PERCENT = 10
LOG_BYTES = 1_000_000
WINDOWS = {"five_hour": "5h", "seven_day": "week", "primary": "5h", "secondary": "week"}
ACCESS = ("read", "edit", "full")
OPEN_ACCESS = "<read|edit>"  # in a start line while nothing has said which; csa refuses it as it stands
ACCOUNT_ORDERS = ("listed", "first_reset")
# "main": the main session. "app": also its native subagents. A job csa started never gets a reserved pool.
RESERVED_FOR = ("main", "app")
TASK_FILE = "TASK_FILE"
SETUP = """\
csa pick isn't set up: {path} doesn't exist.
It lists your folders per project group, your tiers, your pools and their order. The smallest useful file:

  [groups]
  personal = ["~/code"]
  [tiers.high]
  effort = "high"
  [pools.opus]
  runtime = "claude"
  model = "claude-opus-5-6"
  [order.personal]
  high = ["opus"]

Every key, with a longer example: https://github.com/lunati228/CLI-Subagents/blob/main/docs/pick.md
Next: ask your user which models they want per tier, or choose without csa pick."""


# Configuration


@dataclass(frozen=True)
class Tier:
    name: str
    effort: str | None = None
    agent: str | None = None  # Claude Code agent type for a native start
    native: bool = True  # False: this tier never runs as a native agent
    note: str | None = None
    fallback: str | None = None


@dataclass(frozen=True)
class Pool:
    name: str
    label: str
    runtime: str | None = None  # None: a pool outside csa, started with `start`
    accounts: tuple[str, ...] = ()  # one entry per account; empty: csa picks the account
    account_order: str = "listed"
    model: str | None = None
    effort: str | None = None  # None: the tier's
    start: str | None = None
    reserved_for: str | None = None  # one of RESERVED_FOR; None: every caller gets the pool
    keep_below: float | None = None  # at or below this percentage only the kinds in keep_for get the pool
    keep_for: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rule:
    """What one kind of work changes in a row. The first rule that fits the group and tier applies."""

    groups: tuple[str, ...] = ()
    tiers: tuple[str, ...] = ()
    order: tuple[str, ...] | None = None  # replaces the row
    first: tuple[str, ...] = ()  # moved (or added) to the front
    without: tuple[str, ...] = ()
    access: str | None = None
    note: str | None = None
    fallback: str | None = None


@dataclass(frozen=True)
class PickConfig:
    groups: dict[str, tuple[str, ...]]
    tiers: dict[str, Tier]
    pools: dict[str, Pool]
    order: dict[str, dict[str, tuple[str, ...]]]
    kinds: dict[str, tuple[Rule, ...]] = field(default_factory=dict)
    fallback: str | None = None


def _table(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a table")
    return value


def _known(value: dict[str, Any], where: str, keys: set[str]) -> None:
    unknown = sorted(set(value) - keys)
    if unknown:
        raise ValueError(f"{where}: unknown keys {', '.join(unknown)} (known: {', '.join(sorted(keys))})")


def _text(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or any(ord(char) < 32 for char in value):
        raise ValueError(f"{where} must be non-empty text on one line")
    return value.strip()


def _names(value: Any, where: str, known: Any = None, what: str = "name") -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError(f"{where} must be a list of names")
    if known is not None:
        for item in value:
            if item not in known:
                raise ValueError(f"{where}: no {what} named '{item}' (known: {', '.join(known) or 'none'})")
    if len(set(value)) != len(value):
        raise ValueError(f"{where} names something twice")
    return tuple(value)


def _flag(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{where} must be true or false")
    return value


def _notes(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{where} must be a list of notes")
    notes = []
    for item in value:
        if isinstance(item, str):
            notes.append(_text(item, where) or "")
            continue
        item = _table(item, f"each note in {where}")
        _known(item, where, {"date", "text"})
        text, when = _text(item.get("text"), f"{where} text"), item.get("date")
        if text is None:
            raise ValueError(f"{where}: a note needs text")
        if when is not None:
            try:
                when = when if isinstance(when, date) else date.fromisoformat(when)
            except (TypeError, ValueError):
                raise ValueError(f"{where}: a note's date looks like 2026-10-31") from None
            text += f" ({when:%Y-%m-%d})"
        notes.append(text)
    return tuple(notes)


def _pool(name: str, data: dict[str, Any], model_notes: dict[str, tuple[str, ...]], kinds: Any) -> Pool:
    where = f"[pools.{name}]"
    _known(data, where, {"label", "runtime", "accounts", "account_order", "model", "effort", "start", "reserved_for",
                         "keep_below", "keep_for", "notes"})
    runtime, start = data.get("runtime"), _text(data.get("start"), f"{where} start")
    if (runtime is None) == (start is None):
        raise ValueError(f"{where} needs either runtime (a csa pool) or start (the start line of a pool outside csa)")
    if runtime is not None and runtime not in RUNTIMES:
        raise ValueError(f"{where} runtime must be one of {', '.join(RUNTIMES)}")
    if start and "accounts" in data:
        raise ValueError(f"{where}: accounts belong to csa pools, not to one with a start line")
    account_order = data.get("account_order", "listed")
    if account_order not in ACCOUNT_ORDERS:
        raise ValueError(f"{where} account_order must be one of {', '.join(ACCOUNT_ORDERS)}")
    reserved_for = data.get("reserved_for")
    if reserved_for is not None and reserved_for not in RESERVED_FOR:
        raise ValueError(f"{where} reserved_for must be one of {', '.join(RESERVED_FOR)}")
    model = _text(data.get("model"), f"{where} model")
    if runtime == "antigravity" and data.get("effort") is not None:
        raise ValueError(f"{where}: an Antigravity model ID carries its effort; write it there, or as {{effort}}")
    keep_below = data.get("keep_below")
    if keep_below is not None and (type(keep_below) not in (int, float) or not 0 < keep_below <= 100):
        raise ValueError(f"{where} keep_below must be a percentage above 0")
    return Pool(
        name=name, label=_text(data.get("label"), f"{where} label") or name, runtime=runtime,
        accounts=_names(data.get("accounts", []), f"{where} accounts"), account_order=account_order,
        model=model, effort=_text(data.get("effort"), f"{where} effort"), start=start,
        reserved_for=reserved_for, keep_below=keep_below,
        keep_for=_names(data.get("keep_for", []), f"{where} keep_for", kinds, "kind"),
        notes=_notes(data.get("notes", []), f"{where} notes") + model_notes.get(model or "", ()),
    )


def _rule(kind: str, data: dict[str, Any], groups: Any, tiers: Any, pools: Any) -> Rule:
    where = f"[[kinds.{kind}]]"
    _known(data, where, {"groups", "tiers", "order", "first", "without", "access", "note", "fallback"})
    if "order" in data and ("first" in data or "without" in data):
        raise ValueError(f"{where}: order replaces the whole row, so it can't be combined with first or without")
    access = data.get("access")
    if access is not None and access not in ACCESS:
        raise ValueError(f"{where} access must be one of {', '.join(ACCESS)}")
    return Rule(
        groups=_names(data.get("groups", []), f"{where} groups", groups, "group"),
        tiers=_names(data.get("tiers", []), f"{where} tiers", tiers, "tier"),
        order=_names(data["order"], f"{where} order", pools, "pool") if "order" in data else None,
        first=_names(data.get("first", []), f"{where} first", pools, "pool"),
        without=_names(data.get("without", []), f"{where} without", pools, "pool"),
        access=access, note=_text(data.get("note"), f"{where} note"),
        fallback=_text(data.get("fallback"), f"{where} fallback"),
    )


def default_path() -> Path:
    return home() / "pick.toml"


def load(path: Path) -> PickConfig:
    """Read and check the whole file, so a wrong name shows up at once and not in the one case that uses it."""

    # PowerShell 5.1 and some editors save UTF-8 with a byte order mark, which TOML doesn't allow.
    data = tomllib.loads(path.read_bytes().removeprefix(b"\xef\xbb\xbf").decode("utf-8"))
    _known(data, path.name, {"groups", "tiers", "pools", "order", "kinds", "models", "fallback"})
    groups = {name: _names(folders, f"[groups] {name}") for name, folders in _table(data.get("groups", {}), "[groups]").items()}
    tiers = {}
    for name, item in _table(data.get("tiers", {}), "[tiers]").items():
        where = f"[tiers.{name}]"
        _known(_table(item, where), where, {"effort", "agent", "native", "note", "fallback"})
        tiers[name] = Tier(name, native=_flag(item.get("native", True), f"{where} native"),
                           **{key: _text(item.get(key), f"{where} {key}") for key in ("effort", "agent", "note", "fallback")})
    model_notes = {}
    for name, item in _table(data.get("models", {}), "[models]").items():
        where = f'[models."{name}"]'
        _known(_table(item, where), where, {"notes"})
        model_notes[name] = _notes(item.get("notes", []), where)
    kinds = _table(data.get("kinds", {}), "[kinds]")
    pools = {name: _pool(name, _table(item, f"[pools.{name}]"), model_notes, kinds)
             for name, item in _table(data.get("pools", {}), "[pools]").items()}
    unused = sorted(set(model_notes) - {pool.model for pool in pools.values()})
    if unused:
        raise ValueError(f"[models]: no pool runs {', '.join(unused)}")
    order: dict[str, dict[str, tuple[str, ...]]] = {}
    for group, rows in _table(data.get("order", {}), "[order]").items():
        if group not in groups:
            raise ValueError(f"[order.{group}]: no group named '{group}' (known: {', '.join(groups) or 'none'})")
        order[group] = {}
        for tier, row in _table(rows, f"[order.{group}]").items():
            if tier not in tiers:
                raise ValueError(f"[order.{group}]: no tier named '{tier}' (known: {', '.join(tiers) or 'none'})")
            order[group][tier] = _names(row, f"[order.{group}] {tier}", pools, "pool")
    rules = {}
    for kind, items in kinds.items():
        if not isinstance(items, list):
            raise ValueError(f"[[kinds.{kind}]] needs double brackets: a kind is a list of rules")
        rules[kind] = tuple(_rule(kind, _table(item, f"[[kinds.{kind}]]"), groups, tiers, pools) for item in items)
    if not order:
        raise ValueError(f"{path.name} has no [order.<group>] table, so there is nothing to pick from")
    return PickConfig(groups, tiers, pools, order, rules, _text(data.get("fallback"), "fallback"))


# Order


def _key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def group_of(config: PickConfig, cwd: Path) -> str | None:
    """The group whose listed folder holds `cwd`; the deepest listed folder wins.

    A linked git worktree belongs where its repository's main checkout is, wherever the worktree lies.
    """

    from cli_subagents.worktrees import main_checkout

    try:
        folder = cwd.resolve()
    except (OSError, RuntimeError):
        folder = cwd
    places = [folder, cwd]
    root, main = _checkout_root(folder), main_checkout(folder)
    if root is not None and main is not None and _key(root) != _key(main):
        places.insert(0, main / folder.relative_to(root))
    listed = []
    for name, folders in config.groups.items():
        for item in folders:
            path = Path(os.path.expandvars(item)).expanduser()
            try:
                listed += [(_key(path), name), (_key(path.resolve()), name)]
            except (OSError, RuntimeError):
                listed.append((_key(path), name))
    for place in places:
        text = _key(place)
        found = [(len(path), name) for path, name in listed if text == path or text.startswith(path.rstrip(os.sep) + os.sep)]
        if found:
            return max(found)[1]
    return None


def ordered(config: PickConfig, group: str, tier: str, kind: str | None = None, *,
            who: str = "main") -> tuple[list[Pool], Rule | None]:
    """The user's order for this work, before anything is known about room."""

    rule = next((rule for rule in config.kinds.get(kind or "", ())
                 if (not rule.groups or group in rule.groups) and (not rule.tiers or tier in rule.tiers)), None)
    row = config.order.get(group, {}).get(tier, ())
    if rule is not None:
        row = rule.order if rule.order is not None else (
            *rule.first, *(name for name in row if name not in rule.first and name not in rule.without))
    pools = [config.pools[name] for name in row]
    if who == "worker":
        pools = [pool for pool in pools if not pool.reserved_for]
    elif who == "subagent":  # of a csa pool kept for the main session it still gets the session's own account
        pools = [pool for pool in pools if pool.reserved_for != "main" or pool.runtime]
    return pools, rule


# Room


@dataclass
class Room:
    """What csa's local records say about one account. `reason` set: it can't take the work now."""

    reason: str | None = None
    until: float | None = None
    window: str | None = None  # the tightest open window
    left: float | None = None  # percent
    resets_at: float | None = None
    observed_at: float | None = None
    week_resets_at: float | None = None

    @property
    def ok(self) -> bool:
        return self.reason is None

    def stale(self, now: float) -> bool:
        return self.left is not None and (self.observed_at is None or now - self.observed_at > STALE_SECONDS)


class _Rooms:
    """Reads each local record once per call. No refresh, no network, no lock waits."""

    def __init__(self, config: Config, now: float) -> None:
        self.config, self.now = config, now
        self.counts = limits.count_active(now)
        self._usage: dict[str, dict[str, Any]] = {}
        self._pools: dict[str, quota.PoolState] = {}
        self.claude_readings: dict[str, dict[str, Any]] = {}
        self._installed: dict[str, bool] = {}

    def usage(self, runtime: str, account: str) -> dict[str, Any]:
        if runtime not in self._usage:
            self._usage[runtime] = accounts.load_usage(runtime)
        record = self._usage[runtime].get(account)
        return record if isinstance(record, dict) else {}

    def installed(self, runtime: RuntimeConfig) -> bool:
        if runtime.runtime not in self._installed:
            from cli_subagents.runtimes import get_runtime

            try:
                self._installed[runtime.runtime] = bool(get_runtime(runtime.runtime).find_binary(runtime))
            except (OSError, ValueError, RuntimeError):
                self._installed[runtime.runtime] = False
        return self._installed[runtime.runtime]

    def _windows(self, runtime: RuntimeConfig, account: Account, model: str | None,
                 record: dict[str, Any]) -> tuple[dict[str, Any], float | None]:
        """(windows, when they were read), from the newest reading csa has."""

        reading = record
        if runtime.runtime == "claude":
            from cli_subagents import claude_usage

            # The pane's `/usage` reading is only merged into the record when a job starts.
            seen = claude_usage.observation(runtime, refresh=False, account=account)
            if seen.get("windows") and (_stamp(seen.get("observed_at")) or 0) > (_stamp(record.get("observed_at")) or 0):
                reading = seen
                if runtime.account_order == "first_reset":
                    reading = {**record, **seen, "windows": accounts.merged_windows(record, seen["windows"])}
            self.claude_readings[account.name] = reading
        windows = dict(reading.get("windows") or {})
        if runtime.runtime == "antigravity":
            windows = dict(accounts.antigravity_group_windows(reading, model or runtime.default_model))
        return windows, _stamp(reading.get("observed_at"))

    def judge(self, runtime: RuntimeConfig, account: Account, model: str | None, effort: str | None,
              *, native: bool) -> Room:
        """Whether `account` can take a job. A native agent skips csa's own switches, caps and slots."""

        name, now = runtime.runtime, self.now
        account_limits = plans.account_limits(runtime, account)
        if not native:
            if not runtime.enabled or not account.enabled:
                return Room("turned off in csa's config")
            if not self.installed(runtime):
                return Room(f"{limits.NAMES[name]} isn't installed")
            if not plans.model_allowed(runtime, account_limits, model):
                return Room(f"the account doesn't offer {model}")
            if plans.cap_effort(effort, account_limits) != effort:
                return Room(f"the account runs at most at {account_limits.max_effort} effort")
        record, pool = self.usage(name, account.name), quota.pool_for(runtime, model)
        pool_record = (record.get("pools") or {}).get(pool.name) if pool else None
        ends = [end for end in (accounts.cooldown_until(record, now), accounts.cooldown_until(pool_record, now)) if end]
        if ends:
            return Room("at its usage limit", until=max(ends))
        windows, observed = self._windows(runtime, account, model, record)
        if accounts.cooldown_probe_due(record, now) or accounts.cooldown_probe_due(pool_record, now):
            windows = {}  # the vendor may have reset these figures early; csa lets the next start find out
        room = Room(observed_at=observed)
        for key, window in windows.items():
            used = _stamp(window.get("utilization")) if isinstance(window, dict) else None
            resets = _stamp(window.get("resets_at")) if used is not None else None
            if used is None or key not in WINDOWS or (resets is not None and resets <= now):
                continue
            if WINDOWS[key] == "week":
                room.week_resets_at = resets
            left = round(max(0.0, min(100.0, (1 - used) * 100)), 1)
            if room.left is None or left < room.left:
                room.window, room.left, room.resets_at = WINDOWS[key], left, resets
            counted = runtime.usage_ceiling_windows is None or key in runtime.usage_ceiling_windows
            # Usage only climbs until the reset, so an old reading of a full window still says "full".
            if used >= 1 or (not native and counted and name != "antigravity" and used >= runtime.usage_ceiling):
                full = "used up" if used >= 1 else f"at csa's usage ceiling ({left:g}% left)"
                if room.ok or (resets or 0) > (room.until or 0):
                    room.reason, room.until = f"{WINDOWS[key]} limit {full}", resets
        if native or not room.ok:
            return room
        room.reason = self._spent(runtime, account) or self._slots(runtime, account, account_limits, pool, model)
        return room

    def _spent(self, runtime: RuntimeConfig, account: Account) -> str | None:
        if spend.configured(account):
            summary = spend.snapshot(runtime, account, now=self.now, wait_for_ledger=False)
            if spend.blocked(account, summary):
                return "its spend cap is reached"
        if account.openrouter_weekly_cap_usd is not None:
            from cli_subagents import openrouter

            used = openrouter.weekly_usage(account, self.now, cached_only=True)
            if used is not None and used >= account.openrouter_weekly_cap_usd:
                return f"${used:.2f} of its ${account.openrouter_weekly_cap_usd:.2f} weekly cap is spent"
        return None

    def _slots(self, runtime: RuntimeConfig, account: Account, account_limits: plans.Limits,
               pool: Any, model: str | None) -> str | None:
        name, counts = runtime.runtime, self.counts
        running = counts.by_runtime.get(name, 0)
        checks = [(counts.total, self.config.max_jobs, "csa jobs"), (running, runtime.max_jobs, f"{limits.NAMES[name]} jobs"),
                  (running, quota.room_cap(runtime, self.now, model, pinned=account.name)[0], f"{limits.NAMES[name]} jobs"),
                  (counts.on_account(name, account.name), account_limits.max_jobs, "job slots")]
        if pool:
            if name not in self._pools:
                self._pools[name] = quota.pool_state(runtime, counts, self.now)
            state = self._pools[name]
            checks += [(state.totals.get(pool.name, 0), pool.total, f"{pool.name} jobs"),
                       (state.running.get((account.name, pool.name), 0), pool.per_account, f"{pool.name} jobs"),
                       (state.budget_used(account.name, pool.name), pool.weekly_jobs, f"{pool.name} starts this week")]
        return next((f"{used} of {cap} {what} taken" for used, cap, what in checks if cap is not None and used >= cap), None)


def _stamp(value: Any) -> float | None:
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


# Options


@dataclass(frozen=True)
class Caller:
    app: str = "unknown"  # "claude", "codex", "antigravity" or "unknown"
    worker: bool = False  # a job csa started
    depth: int = 0
    subagent: bool = False  # said with --subagent: the app's own subagent, which csa can't tell from the main session

    @property
    def who(self) -> str:
        return "worker" if self.worker else "subagent" if self.subagent else "main"


def caller(app: str | None = None, *, subagent: bool = False) -> Caller:
    try:
        depth = int(os.environ.get("CLI_SUBAGENTS_DEPTH") or 0)
    except ValueError:
        depth = 1
    depth = depth or int(bool(os.environ.get("CLI_SUBAGENTS_JOB_ID")))
    return Caller(app or detect_host(), depth > 0, depth, subagent)


@dataclass
class _Option:
    pool: Pool
    effort: str | None
    model: str | None
    how: str  # "native", "csa run", "subagent_start" or "command"
    start: str
    room: Room
    account: str | None = None
    arguments: dict[str, str] | None = None
    notes: tuple[str, ...] = ()


def _claude_family(model: str | None) -> str | None:
    family = re.match(r"claude-([a-z]+)", model or "")
    return family[1] if family else None


def _native_start(app: str, tier: Tier, model: str | None, effort: str | None) -> tuple[str, dict[str, str]]:
    if app == "claude":
        # The Agent tool takes a family name, not a full model ID.
        arguments = {"subagent_type": tier.agent or "general-purpose", "model": _claude_family(model) or model}
        hint = "" if tier.agent else " (it runs at this session's effort)"
        tool = "Agent tool"
    elif app == "codex":
        arguments, tool, hint = {"model": model, "reasoning_effort": effort}, "spawn_agent", ""
    else:
        arguments, tool = {}, "invoke_subagent"
        hint = f" (it uses this session's model: switch to {model} first)" if model else ""
    arguments = {key: value for key, value in arguments.items() if value}
    detail = ", ".join(f"{key}={value}" for key, value in arguments.items())
    return f"{tool}{': ' + detail if detail else ''}{hint}", arguments


def _csa_start(caller: Caller, pool: Pool, account: str | None, model: str | None, effort: str | None,
               access: str, cwd: Path | None) -> tuple[str, str, dict[str, str]]:
    arguments = {"runtime": pool.runtime, "account": account, "model": model,
                 "effort": None if pool.runtime == "antigravity" else effort, "access": access,
                 "cwd": str(cwd) if cwd else None}
    arguments = {key: value for key, value in arguments.items() if value}
    if caller.app in ("claude", "unknown") and caller.who == "main":  # the others can't keep a background command
        flags = " ".join(f"--{key} {shlex.quote(value.replace(os.sep, '/') if key == 'cwd' else value)}"
                         for key, value in arguments.items())
        return "csa run", f"csa run --watch {flags} --prompt-file {TASK_FILE}", arguments
    return "subagent_start", "subagent_start: " + ", ".join(f"{key}={value}" for key, value in arguments.items()), arguments


def _options(pool: Pool, tier: Tier, access: str, caller: Caller, cwd: Path | None, rooms: _Rooms,
             pin: pins.Pin | None = None) -> list[_Option]:
    """One option per account of the pool, or one for the accounts csa chooses from."""

    effort = pool.effort or tier.effort
    model = pool.model.replace("{effort}", effort or "") if pool.model else None
    if pin and (pool.runtime or pin.only):
        try:
            if pool.runtime is None:
                raise pins.PinError(f"the user pinned this task's workers to {pin.text}")
            runtime = rooms.config.runtime(pool.runtime)
            pinned = pin.account(runtime)
            if pinned and pool.accounts and pinned not in {getattr(runtime.find(name), "name", None) for name in pool.accounts}:
                raise pins.PinError(f"the user pinned {pool.runtime} workers to '{pinned}'")
        except pins.PinError as exc:
            return [_Option(pool, effort, model, "csa run", "", Room(str(exc)))]
        if pinned:
            pool = replace(pool, accounts=(pinned,))
    if pool.runtime is None:
        start = pool.start or ""
        for key, value in (("effort", effort), ("model", model), ("tier", tier.name)):
            start = start.replace("{" + key + "}", value or "")
        return [_Option(pool, effort, model, "command", start, Room())]
    model, effort = plans.normalize_model(pool.runtime, model, effort if pool.runtime != "antigravity" else None)
    runtime = rooms.config.runtime(pool.runtime)
    found = [(name, runtime.find(name)) for name in pool.accounts]
    # The list may use an account's other names, or two names of the same account.
    pool = replace(pool, accounts=tuple(dict.fromkeys(account.name if account else name for name, account in found)))
    found = [(name, runtime.find(name)) for name in pool.accounts]
    candidates = [account for _, account in found if account] if pool.accounts else runtime.worker_accounts()
    # A main session and its subagents have the app's native agents; csa's workers start helpers through csa.
    own = (accounts.caller_accounts(runtime, candidates)
           if caller.app == pool.runtime and not caller.worker else set())
    # The start line stays without an override_model, so a pasted one is refused until the user's words are in it.
    broken = model_rules.problem(rooms.config.model_rules, pool.runtime, model, effort, helper=caller.worker)
    notes = (broken,) if broken else ()
    options = [_Option(pool, effort, model, "csa run", "", Room(f"csa has no {pool.runtime} account named '{name}'"), name)
               for name, account in found if account is None]
    mine = next((account for account in candidates if account.name in own), None)
    if mine is not None:
        room = rooms.judge(runtime, mine, model, effort, native=True)
        if not tier.native:
            room = Room(f"it is this session's own account, and {tier.name} has no native agent")
        start, arguments = _native_start(caller.app, tier, model, effort)
        options.append(_Option(pool, effort, model, "native", start, room, mine.name, arguments, notes))
    if caller.who == "subagent" and pool.reserved_for == "main":
        return [option for option in options if option.how == "native"]

    def through_csa(account: str | None, room: Room) -> _Option:
        how, start, arguments = _csa_start(caller, pool, account, model, effort, access, cwd)
        return _Option(pool, effort, model, how, start, room, account, arguments, notes)

    others = [account for account in candidates if account.name not in own]
    judged = [(account, rooms.judge(runtime, account, model, effort, native=False)) for account in others]
    by_reset = (runtime.runtime == "claude" and runtime.account_order == "first_reset"
                and (not pool.accounts or pool.account_order == "first_reset"))
    if by_reset:
        accounts.order_claude_seats(runtime, candidates, rooms.claude_readings, rooms.now, quota.pool_for(runtime, model), effort)
        rank = {account.name: index for index, account in enumerate(candidates)}
    if pool.accounts:
        options += [through_csa(account.name, room) for account, room in judged]
        if by_reset:
            options.sort(key=lambda option: rank.get(option.account or "", len(rank)))
        else:
            options.sort(key=lambda option: _account_key(pool, option))
        return options
    if by_reset:
        # Keep the automatic start unpinned, but show the room on the seat that would take it.
        for account, room in sorted(judged, key=lambda pair: rank[pair[0].name]):
            if room.ok:
                slot = 0 if mine is None or rank[account.name] < rank[mine.name] else len(options)
                options.insert(slot, through_csa(None, room))
                return options
    offering = [room for account, room in judged if plans.model_allowed(runtime, plans.account_limits(runtime, account), model)]
    if offering:  # csa takes the account with the most room; with none free, the first to free up counts
        best = max((room for room in offering if room.ok), key=lambda room: 50 if room.left is None else room.left, default=None)
        options.append(through_csa(None, best or min(offering, key=lambda room: room.until or float("inf"))))
    elif not options:
        options.append(through_csa(None, judged[0][1] if judged else Room(f"csa has no {pool.runtime} account")))
    return options


def _account_key(pool: Pool, option: _Option) -> tuple:
    listed = pool.accounts.index(option.account)
    if pool.account_order == "listed":
        return (listed,)
    # Quota left at a reset is lost: the week that resets first goes first, unless it's nearly used up.
    nearly_used = option.room.left is not None and option.room.left <= LOW_PERCENT
    return nearly_used, option.room.week_resets_at or float("inf"), listed


def _native_tier(config: PickConfig, group: str, level: Tier, pool: Pool) -> Tier:
    """A kind can borrow a Claude pool that normally runs with a different agent at the same effort."""
    row = config.order[group][level.name]
    if (pool.runtime != "claude" or not level.native or not level.agent or not level.effort
            or pool.effort or not pool.model or pool.name in row):
        return level
    family = _claude_family(pool.model)
    # A provider routed through the Claude CLI need not be a native Claude family.
    regular = {_claude_family(config.pools[name].model) for name in row if config.pools[name].runtime == "claude"}
    regular.discard(None)
    if not family or not regular or family in regular:
        return level
    agents = {config.tiers[name].agent for name, names in config.order[group].items()
              if pool.name in names and config.tiers[name].native and config.tiers[name].effort == level.effort}
    if len(agents) == 1 and None not in agents:
        return replace(level, agent=agents.pop())
    return level


def choose(config: PickConfig, csa: Config, *, group: str, tier: str, kind: str | None, caller: Caller,
           access: str | None = None, cwd: Path | None = None, now: float | None = None,
           named_pool: str | None = None) -> dict[str, Any]:
    """The answer as plain data; `render` prints it and `--json` dumps it."""

    now = time.time() if now is None else now
    known_kind = kind is None or kind in config.kinds
    pools, rule = ordered(config, group, tier, kind, who=caller.who)
    if named_pool is not None:
        pools = [pool for pool in pools if pool.name == named_pool]
    level = config.tiers[tier]
    access = access or (rule.access if rule else None)
    answer: dict[str, Any] = {
        "status": "ok", "tier": tier, "group": group, "kind": kind if known_kind else None, "app": caller.app,
        "caller": caller.who, "generated_at": int(now),
        "access": access, "access_open": access is None,
        "notes": [note for note in (level.note, rule.note if rule else None) if note], "options": [], "no_room": [],
    }
    if not known_kind:
        answer["notes"].append(f"no kind named '{kind}' (known: {', '.join(config.kinds) or 'none'}); this is the plain order")
    if caller.worker and caller.depth >= csa.max_depth:
        answer["next"] = f"this job can't start helpers (max_depth = {csa.max_depth}): do the work yourself."
        return answer
    rooms = _Rooms(csa, now)
    pin = pins.find(pins.scope_keys())
    if pin:
        answer["notes"].append(f"the user pinned this session's workers to {pin.text}")
    for pool in pools:
        native_level = _native_tier(config, group, level, pool) if rule and caller.app == "claude" else level
        for option in _options(pool, native_level, access or OPEN_ACCESS, caller, cwd, rooms, pin):
            room = option.room
            if (room.ok and pool.keep_below is not None and room.left is not None and room.left <= pool.keep_below
                    and kind not in pool.keep_for):
                room.reason = f"{room.left:g}% left, kept for {', '.join(pool.keep_for) or 'work that names it'}"
                room.until = room.resets_at
            entry = {
                "pool": pool.name, "label": pool.label, "model": option.model, "effort": option.effort,
                "account": option.account, "how": option.how,
                "room": {"window": room.window, "left_percent": room.left, "resets_at": _whole(room.resets_at),
                         "observed_at": _whole(room.observed_at), "stale": room.stale(now)},
                "notes": [*pool.notes, *option.notes],
            }
            if room.ok:
                answer["options"].append({**entry, "start": option.start, "arguments": option.arguments})
            else:
                answer["no_room"].append({**entry, "reason": room.reason, "until": _whole(room.until)})
    if named_pool is not None and not answer["options"]:
        reason = "has no room" if answer["no_room"] else "isn't offered for this request"
        answer["next"] = f"Pool '{named_pool}' {reason}. Ask the user before switching pools."
    elif answer["options"]:
        choice = (" with --access read (only reading) or edit (changes files)"
                  if OPEN_ACCESS in answer["options"][0]["start"] else "")
        if named_pool is not None:
            answer["next"] = f"start 1{choice}. If refused or limited, ask the user before switching pools."
        else:
            answer["next"] = ("If the user named a pool, model or account, use that exact choice and ask before switching. "
                              f"Otherwise start 1{choice}. If refused or limited, take the next option.")
    elif pin:
        answer["next"] = f"nothing the pin allows has room. {pins.ASK}"
    else:
        fallback = (rule.fallback if rule else None) or level.fallback or config.fallback
        soonest = min((item for item in answer["no_room"] if item["until"]), key=lambda item: item["until"], default=None)
        answer["next"] = "nothing has room. " if answer["no_room"] else "no pool is listed for this. "
        answer["next"] += "If the user named a pool, model or account, ask before switching. Otherwise follow the fallback. "
        answer["next"] += (fallback or "Do the work yourself, or tell your user and wait").rstrip(".") + "."
        if soonest:
            answer["next"] += f" First to free up: {_title(soonest)}, {_when(soonest['until'], now)}."
    return answer


# Output


def _whole(value: float | None) -> int | None:
    return int(value) if value is not None else None


def _when(moment: float, now: float) -> str:
    from cli_subagents.usage_view import reset_text

    return reset_text(moment, now)


def _title(item: dict[str, Any]) -> str:
    account = f"this session's account ({item['account']})" if item["how"] == "native" else item["account"]
    return ", ".join(filter(None, (item["label"], item["effort"], account)))


def _age(item: dict[str, Any], now: float) -> str:
    if not item["room"]["stale"]:
        return ""
    if item["room"]["observed_at"] is None:
        return ", reading of unknown age"
    minutes = round((now - item["room"]["observed_at"]) / 60)
    return f", read {minutes} min ago" if minutes < 90 else f", read {round(minutes / 60)} h ago"


def _room_text(item: dict[str, Any], now: float) -> str:
    room = item["room"]
    if room["left_percent"] is None:
        return "may have room, usage unknown"
    text = f"{room['left_percent']:g}% of the {room['window']} left"
    if room["left_percent"] <= LOW_PERCENT:
        text = "low: " + text + (f", resets {_when(room['resets_at'], now)}" if room["resets_at"] else "")
    return ("may have room: " if room["stale"] else "") + text + _age(item, now)


def render(answer: dict[str, Any], *, show_all: bool = False) -> str:
    now = answer["generated_at"]
    app = HOST_LABELS.get(answer["app"], "unknown app")
    app += {"main": "", "subagent": ", subagent", "worker": ", csa worker"}[answer["caller"]]
    what = ", ".join(filter(None, (answer["tier"], answer["kind"], answer["group"])))
    lines = [f"csa pick: {what} ({app}). Advice only: a model or account your user named comes first."]
    lines += [f"Note: {note}" for note in answer["notes"]]
    shown = answer["options"] if show_all else answer["options"][:SHOWN]
    for number, item in enumerate(shown, 1):
        notes = f" - {'; '.join(item['notes'])}" if item["notes"] else ""
        lines += [f"{number}. {_title(item)} [{_room_text(item, now)}]{notes}", f"   {item['start']}"]
    rest = answer["options"][len(shown):]
    if rest:
        lines.append(f"Then: {'; '.join(_title(item) for item in rest)} (start lines: --all)")
    for item in answer["no_room"]:
        until = f", free {_when(item['until'], now)}" if item["until"] else ""
        lines.append(f"No room: {_title(item)}: {item['reason']}{until}{_age(item, now) if item['until'] else ''}")
    lines.append(f"Next: {answer['next']}")
    return "\n".join(lines)


def log_path() -> Path:
    return state_dir() / "pick-log.jsonl"


def record(answer: dict[str, Any], kind_given: bool) -> None:
    """One line per pick. It holds no folder, prompt or file content; a log that can't be written is skipped."""

    first = answer["options"][0] if answer["options"] else None
    line = {
        "time": datetime.fromtimestamp(answer["generated_at"], timezone.utc).isoformat(), "group": answer["group"],
        "tier": answer["tier"], "kind": answer["kind"] or ("unknown" if kind_given else None), "app": answer["app"],
        "caller": answer["caller"],
        "first": {key: first[key] for key in ("pool", "account", "how")} if first else None,
    }
    from cli_subagents.fsutil import make_private_dir, open_private

    path = log_path()
    try:
        make_private_dir(path.parent)
        if path.exists() and path.stat().st_size > LOG_BYTES:
            os.replace(path, path.with_suffix(".old.jsonl"))
        with open_private(path) as handle:
            handle.write((json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8"))
    except OSError:
        pass  # Codex's sandbox, for one, may not allow writes there


def add_parser(subparsers: Any) -> None:
    parser = subparsers.add_parser("pick", help="Advise which pool should take a piece of work, and how to start it.")
    parser.add_argument("--tier", help="How hard the work is: a tier from pick.toml, for example high.")
    parser.add_argument("--kind", action="append", help="One kind of work from pick.toml, for example debug.")
    parser.add_argument("--pool", action="append", help="Only show this named pool from the applicable order.")
    parser.add_argument("--access", choices=ACCESS,
                        help="Access for the start lines. Without it, and when the kind sets none, they leave it open.")
    parser.add_argument("--group", help="The project group, when the folder doesn't tell.")
    parser.add_argument("--cwd", metavar="FOLDER", help="The project folder (default: the current one).")
    parser.add_argument("--app", choices=HOSTS, help="The calling app, when csa can't tell.")
    parser.add_argument("--subagent", action="store_true",
                        help="The caller is the app's own subagent, not the main session: of the pools reserved for the main "
                        "session it gets only the session's own account. Jobs csa started are recognized without this.")
    parser.add_argument("--all", action="store_true", help=f"Print the start line of every pool, not only the first {SHOWN}.")
    parser.add_argument("--json", action="store_true", help="Print the answer as JSON.")
    parser.add_argument("--config", metavar="FILE", help="Use this file instead of pick.toml in csa's folder.")


def _stop(args: argparse.Namespace, status: str, text: str) -> int:
    print(json.dumps({"status": status, "message": text}, ensure_ascii=False) if args.json else text)
    return 2


def command(args: argparse.Namespace) -> int:
    path = Path(args.config).expanduser() if args.config else default_path()
    if not path.is_file():
        return _stop(args, "no_config", SETUP.format(path=path))
    try:
        config = load(path)
    except (OSError, ValueError) as exc:
        return _stop(args, "bad_config", f"csa pick: {path}: {exc}")
    cwd = Path(os.path.abspath(Path(args.cwd or os.getcwd()).expanduser()))
    group = args.group or group_of(config, cwd)
    if group not in config.order:
        groups = ", ".join(config.order)
        what = f"no order for group '{group}'" if group else f"{cwd} isn't under any folder listed in [groups]"
        return _stop(args, "unknown_group", f"csa pick: {what}. Say which it is: --group with one of: {groups}")
    if args.tier not in config.order[group]:
        what = f"no tier '{args.tier}' for {group}" if args.tier else "say how hard the work is"
        kinds = f" (optional: --kind with one of: {', '.join(config.kinds)})" if config.kinds else ""
        return _stop(args, "unknown_tier", f"csa pick: {what}: --tier with one of: {', '.join(config.order[group])}{kinds}")
    if args.kind and len(args.kind) > 1:
        return _stop(args, "multiple_kinds", "csa pick: pass only one --kind. Choose the most restrictive kind.")
    if args.pool and len(args.pool) > 1:
        return _stop(args, "multiple_pools", "csa pick: pass only one --pool.")
    named_pool = args.pool[0] if args.pool else None
    if named_pool is not None and named_pool not in config.pools:
        return _stop(args, "unknown_pool", f"csa pick: no pool named '{named_pool}' in {path.name}. Check the exact name.")
    answer = choose(config, load_config(config_path()), group=group, tier=args.tier,
                    kind=args.kind[0] if args.kind else None, named_pool=named_pool,
                    caller=caller(args.app, subagent=args.subagent), access=args.access,
                    cwd=cwd if args.cwd else None)
    record(answer, args.kind is not None)
    print(json.dumps(answer, indent=2, ensure_ascii=False) if args.json else render(answer, show_all=args.all))
    return 0
