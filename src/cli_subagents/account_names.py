"""An account's own name behind the other names it answers to (`aliases` in config.toml).

Records keep the name an account had when they were written: job folders, usage and cooldowns, the
OpenRouter cache. Nothing is migrated. Every reader looks the name up here, in config.toml as it is
now, so records from before a rename count for the same account, and so do those of a process that
started before it and still writes the old name. Accounts without aliases never get past `aliases()`.

The spend ledger and the job slots don't need this: they are keyed by the account's folder.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from cli_subagents.config import config_path, read_aliases

_read: dict[str, tuple[tuple[int, int], dict[str, dict[str, str]]]] = {}


def aliases(runtime: Any) -> dict[str, str]:
    """{other name: own name} for one runtime; empty when no account there has another name."""

    path = config_path()
    try:
        found = path.stat()
        stamp = (found.st_mtime_ns, found.st_size)
        known = _read.get(str(path))
        if known is None or known[0] != stamp:
            try:
                names = read_aliases(path)
            except (ValueError, KeyError, TypeError, AttributeError):
                # A config that doesn't load right now: go on with the names of the last one that did.
                names = known[1] if known else {}
            known = _read[str(path)] = (stamp, names)
    except OSError:
        return {}
    return known[1].get(runtime, {}) if isinstance(runtime, str) else {}


def own_name(runtime: Any, name: Any) -> Any:
    return aliases(runtime).get(name, name) if isinstance(name, str) else name


def job_record(record: dict[str, Any], runtime: Any = None) -> dict[str, Any]:
    """A job's status, spec or closing record, just read, with every account under its own name."""

    names = aliases(runtime or record.get("runtime"))
    if not names:
        return record

    def rename(item: dict[str, Any], *keys: str) -> None:
        for key in keys:
            if isinstance(item.get(key), str):
                item[key] = names.get(item[key], item[key])

    rename(record, "account", "assigned_account", "resume_account")
    if isinstance(record.get("excluded_accounts"), list):
        record["excluded_accounts"] = [names.get(name, name) if isinstance(name, str) else name
                                       for name in record["excluded_accounts"]]
    for attempt in record["attempts"] if isinstance(record.get("attempts"), list) else ():
        if isinstance(attempt, dict):
            rename(attempt, "account", "continued_from")
    return record


class Records(dict):
    """One runtime's records by account name. `get` also finds them by an account's other names."""

    def __init__(self, runtime: str, data: dict[str, Any], join: Callable[[Any, Any], Any]) -> None:
        """`join` makes one record of two that belong to the same account."""

        super().__init__()
        self.runtime = runtime
        names = aliases(runtime)
        for name, record in data.items():
            name = names.get(name, name)
            self[name] = join(self[name], record) if name in self else record

    def get(self, name: Any, default: Any = None) -> Any:
        return super().get(own_name(self.runtime, name), default)
