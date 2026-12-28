"""The review gate's reviewer chain, shared by the Antigravity and OpenCode runtimes.

The gate (cli_subagents.agy_review) calls the reviewers itself; this module turns
the configured chain (config.ReviewerEntry, see RuntimeConfig.review_chain) into
the `reviewers` list of a job's review context: which CLI, model, account folder
and environment each tool-less reviewer call uses.

A reviewer whose CLI isn't installed or set up is left out. For the built-in
defaults that happens quietly (`csa doctor` lists it); for a reviewer the user
configured, the job gets a warning.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
from typing import Any, Callable, Iterable

from cli_subagents.account_names import own_name
from cli_subagents.config import DEFAULT_REVIEWERS, Account, ReviewerEntry, RuntimeConfig, load_config
from cli_subagents.fsutil import make_private_dir

REVIEW_TIMEOUT = 75  # seconds for one reviewer call, before the chain's time budget cuts it
CLAUDE_REVIEWER_MODEL = "haiku"
# Seconds the whole chain may take for one gate check. agy gives its hook 90 s
# (agy_review.install.HOOK_TIMEOUT); OpenCode's plugin waits REVIEW_HOOK_SECONDS.
AGY_REVIEW_BUDGET = 80
OPENCODE_REVIEW_BUDGET = 240

# (command, reviewer folder or None) for an agy entry without `account` in an Antigravity
# job: the job's own account, whose reviewer folder its prepare step made.
OwnAgy = tuple[list[str], str | None]


class Unavailable(Exception):
    """This reviewer can't run here (CLI missing, account unknown, login not usable)."""


def _canonical_command(command: list[str]) -> list[str]:
    """Use the canonical resolved path for host reviewer executables so pinning and launch match."""

    if not command:
        raise Unavailable("reviewer executable is empty")
    result = list(command)
    first = result[0]
    if not os.path.isabs(first):
        found = shutil.which(first)
        if not found:
            raise Unavailable(f"cannot resolve reviewer executable '{first}'")
        first = found
    try:
        result[0] = str(Path(first).resolve())
    except OSError:
        result[0] = first
    if len(result) > 1 and os.path.isabs(result[1]) and Path(result[1]).is_file():
        try:
            result[1] = str(Path(result[1]).resolve())
        except OSError:
            pass
    return result


def _find_account(config: RuntimeConfig, entry: ReviewerEntry, provider: str) -> Account:
    """The named reviewer account, or Unavailable when unknown or disabled (RT-27).

    Mirrors RuntimeConfig.worker_accounts(): a disabled account is never selected,
    and the shared _resolve path lets doctor and build_chain report/skip it alike.
    `provider` is the account noun phrase ("Claude account", "Antigravity account", ...).
    """

    name = entry.account or "primary"
    article = "an" if provider[:1].upper() in "AEIOU" else "a"
    account = config.find(name)
    if account is None:
        raise Unavailable(f"'{entry.account}' is not {article} {provider}")
    if not account.enabled:
        raise Unavailable(f"'{name}' is {article} {provider} but it is disabled")
    return account


def _own_account(entry: ReviewerEntry) -> str | None:
    """The entry's account under its own name; its runtime is the entry's CLI."""

    return own_name(entry.provider, entry.account)


def label(entry: ReviewerEntry) -> str:
    text = entry.provider + (f" {entry.model}" if entry.model else "")
    return text + (f" (account {_own_account(entry)})" if entry.account else "")


def _claude(entry: ReviewerEntry, base: dict[str, Any], *, home: str | None, unset_env: Iterable[str],
            dry: bool) -> dict[str, Any]:
    from cli_subagents.runtimes.claude import ClaudeRuntime

    claude_config = load_config().runtime("claude")
    account = _find_account(claude_config, entry, "Claude account")
    runtime = ClaudeRuntime()
    command = runtime.find_binary(claude_config)
    if not command:
        raise Unavailable("the claude CLI isn't installed")
    if dry:
        return {}
    command = _canonical_command(command)
    env = {key: value for key, value in runtime.account_env(claude_config, account).items() if key == "CLAUDE_CONFIG_DIR"}
    if home:
        env.update(HOME=home, USERPROFILE=home)
    result = {**base, "command": command, "model": entry.model or CLAUDE_REVIEWER_MODEL, "env": env}
    if entry.effort:
        result["effort"] = entry.effort
    unset = list(unset_env)
    if unset:
        result["unset_env"] = unset
    return result


def _agy(entry: ReviewerEntry, base: dict[str, Any], *, own: OwnAgy | None, dry: bool,
         warnings: list[str]) -> dict[str, Any]:
    model = {"model": entry.model} if entry.model else {}
    if entry.account is None and own is not None:
        own_command, own_home = own
        if not own_command:
            raise Unavailable("the agy CLI isn't installed")
        if not dry and not own_home:
            raise Unavailable("its reviewer folder could not be prepared")
        env = {"HOME": own_home, "USERPROFILE": own_home} if own_home else {}
        return {} if dry else {**base, **model, "command": _canonical_command(own_command), "env": env}
    from cli_subagents.runtimes.antigravity import AntigravityRuntime, GOOGLE_LOGIN_ENV, SSH_ENV, XDG_ENV, file_login_env

    agy_config = load_config().runtime("antigravity")
    account = _find_account(agy_config, entry, "Antigravity account")
    runtime = AntigravityRuntime()
    command = runtime.find_binary(agy_config)
    if not command:
        raise Unavailable("the agy CLI isn't installed")
    if runtime.worker_home(agy_config, account) is None:
        raise Unavailable("its login is a token file in your home folder, so it can't run from a reviewer folder")
    if dry:
        return {}
    folder = runtime.standalone_reviewer_home(agy_config, account, warnings)
    if folder is None:
        raise Unavailable("its reviewer folder could not be prepared")
    env = ({"HOME": str(folder), "USERPROFILE": str(folder)} if account.is_primary else file_login_env(folder))
    return {**base, **model, "command": _canonical_command(command), "env": env,
            "unset_env": [*GOOGLE_LOGIN_ENV, *SSH_ENV, *XDG_ENV]}


def _codex(entry: ReviewerEntry, base: dict[str, Any], *, home: str | None, unset_env: Iterable[str],
           dry: bool, warnings: list[str]) -> dict[str, Any]:
    from cli_subagents.runtimes.codex import CodexRuntime

    codex_config = load_config().runtime("codex")
    account = _find_account(codex_config, entry, "Codex account")
    runtime = CodexRuntime()
    command = runtime.find_binary(codex_config)
    if not command:
        raise Unavailable("the codex CLI isn't installed")
    codex_home = Path(account.home).expanduser()
    if not codex_home.is_dir():
        raise Unavailable(f"its folder {account.home} doesn't exist")
    if dry:
        return {}
    env = {"CODEX_HOME": str(codex_home)}
    if home:
        env.update(HOME=home, USERPROFILE=home)
    result = {**base, "command": _canonical_command(command), "args": runtime._auth_args(account), "env": env}
    if entry.model:
        result["model"] = entry.model
    if entry.effort:
        result["effort"], note = runtime.fit_effort(codex_config, account, entry.effort, entry.model)  # RT-31
        if note:
            warnings.append(f"reviewer {label(entry)}: {note}")
    unset = [key for key in unset_env if key != "CODEX_HOME"]
    if unset:
        result["unset_env"] = unset
    return result


def _resolve(entry: ReviewerEntry, base: dict[str, Any], *, own_agy: OwnAgy | None, home: str | None,
             unset_env: Iterable[str], dry: bool, warnings: list[str]) -> dict[str, Any]:
    if entry.kind == "claude":
        return _claude(entry, base, home=home, unset_env=unset_env, dry=dry)
    if entry.kind == "agy":
        return _agy(entry, base, own=own_agy, dry=dry, warnings=warnings)
    if entry.kind == "codex":
        return _codex(entry, base, home=home, unset_env=unset_env, dry=dry, warnings=warnings)
    raise Unavailable(f"{entry.kind} can't be a reviewer")


def build_chain(config: RuntimeConfig, job: Path, warnings: list[str], *, own_agy: OwnAgy | None = None,
                home: str | None = None, unset_env: Iterable[str] = ()) -> list[dict[str, Any]]:
    """The context's `reviewers` list for one job. `home` and `unset_env` give the reviewers the
    real home folder when the worker runs with a managed one (Antigravity)."""

    entries, defaults = config.review_chain()
    if not entries:
        return []
    work = job / "reviewer"
    make_private_dir(work)
    unset = list(unset_env)
    chain = []
    for entry in entries:
        base = {"kind": entry.kind, "timeout": entry.timeout or REVIEW_TIMEOUT, "work_dir": str(work)}
        if entry.account:
            base["account"] = _own_account(entry)
        try:
            chain.append(_resolve(entry, base, own_agy=own_agy, home=home, unset_env=unset, dry=False, warnings=warnings))
        except (Unavailable, OSError) as exc:
            # RT-28: one reviewer's preparation failure (a read-only folder, a lock
            # timeout) leaves that entry out instead of discarding the whole chain.
            # describe_chain already reports the same reason per entry.
            if not defaults:
                warnings.append(f"reviewer {label(entry)} is left out: {exc}")
    if not chain:
        warnings.append("no reviewer is available, so actions the review gate's fixed rules can't settle are denied"
                        + ("" if not defaults else " (install and log in to claude or agy, or configure [review])"))
    return chain


def describe_chain(config: RuntimeConfig, *, own_agy: Callable[[], OwnAgy | None] | None = None) -> list[str]:
    """One line per configured reviewer for `csa doctor`: ready, or why it is skipped."""

    entries, defaults = config.review_chain()
    if not entries:
        return ["reviewer: off (actions the fixed rules can't settle are denied)"]
    lines = [f"reviewer chain ({'defaults' if defaults else 'configured'}):"]
    for index, entry in enumerate(entries, 1):
        try:
            own = own_agy() if own_agy and entry.kind == "agy" and entry.account is None else None
            _resolve(entry, {}, own_agy=own, home=None, unset_env=(), dry=True, warnings=[])
            state = "ready"
        except Unavailable as exc:
            state = f"skipped, {exc}"
        except Exception as exc:  # doctor must not fail on a broken config
            state = f"skipped, {type(exc).__name__}: {exc}"
        lines.append(f"  {index}. {label(entry)}: {state}")
    return lines


__all__ = ["AGY_REVIEW_BUDGET", "CLAUDE_REVIEWER_MODEL", "DEFAULT_REVIEWERS", "OPENCODE_REVIEW_BUDGET", "REVIEW_TIMEOUT",
           "build_chain", "describe_chain"]
