"""Run a configured recovery command once for concurrent usage limits on one account."""

from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import time
from typing import Any

from cli_subagents.account_names import own_name
from cli_subagents.config import Account, RuntimeConfig, state_dir
from cli_subagents.fsutil import file_lock, open_private, read_json, worker_process, write_json
from cli_subagents.job_logs import read_tail
from cli_subagents.runtimes.base import (
    USAGE_LIMIT, AttemptResult, JobSpec, apply_proxy_env, clean_environment, effective_proxy,
)

ON_LIMIT_OUTPUT_TAIL_BYTES = 64 * 1024  # bound on the tail read back for the last output line
ON_LIMIT_POLL_SECONDS = 0.1  # wait slice between output-size checks of a running hook


def split_on_limit_command(command: str) -> list[str]:
    """Split an `on_limit` command for shell-less execution, with a small tokenizer.

    Whitespace separates words except inside '...' or "..." spans, and the quote
    characters themselves are removed, so `"C:\\a b\\tool.exe"` is one token and
    `--msg="hello world"` stays one token (`--msg=hello world`). Inside double
    quotes, `\\"` is a literal quote and `\\\\` a literal backslash; every other
    backslash is literal, so Windows paths survive. Single quotes are literal
    inside double quotes and vice versa; a single quote starts a span only at a
    word's start or after `=`, so `don't` stays one word. An unterminated quote
    raises ValueError. No shell features: no pipes, chaining, redirection or
    variable expansion.
    """

    tokens: list[str] = []
    current = ""
    started = False
    quote: str | None = None
    index = 0
    while index < len(command):
        char = command[index]
        if quote == "'":
            if char == "'":
                quote = None
            else:
                current += char
            index += 1
            continue
        if quote == '"':
            if char == '"':
                quote = None
                index += 1
                continue
            if char == "\\" and index + 1 < len(command) and command[index + 1] in "\"\\":
                current += command[index + 1]
                index += 2
                continue
            current += char
            index += 1
            continue
        if char.isspace():
            if started:
                tokens.append(current)
                current = ""
                started = False
            index += 1
            continue
        if char == '"':
            quote = '"'
            started = True
        elif char == "'" and (not started or current.endswith("=")):
            quote = "'"
            started = True
        else:
            current += char
            started = True
        index += 1
    if quote is not None:
        raise ValueError(f"unterminated quote in on_limit command: {command!r}")
    if started:
        tokens.append(current)
    return tokens


def strip_proxy_userinfo(value: str) -> str:
    """A proxy URL with any userinfo removed (`scheme://host:port` only)."""

    if "://" in value:
        scheme, rest = value.split("://", 1)
        if "@" in rest:
            return f"{scheme}://{rest.rsplit('@', 1)[1]}"
        return value
    if "@" in value:
        return value.rsplit("@", 1)[1]
    return value


def run(
    account: Account, result: AttemptResult, settings: tuple[str | None, int, int], *,
    spec: JobSpec, runtime: RuntimeConfig, job_id: str, folder: Path, attempt: dict[str, Any], output_cap: int,
) -> tuple[bool, dict[str, Any]]:
    """Run the configured command for a usage-limited attempt, at most once per account
    until it next succeeds. Returns (should_resume, info for the attempt record).

    Jobs limited together share the work: while one holds the per-(runtime, account)
    lock in the state folder, another waits; when it gets the lock and the recorded
    last success is after its own attempt started, it resumes without running the
    command again.
    """

    def info(exit_code, output, skipped, detail):
        return {"exit_code": exit_code, "output": output, "skipped": skipped, "detail": detail}

    command, timeout, retries = settings
    if not command:
        return False, info(None, "", False, "on_limit is not configured")
    try:
        started_at = float(attempt.get("started_at") or attempt.get("attempted_at") or time.time())
    except (TypeError, ValueError):
        started_at = time.time()
    stamp = state_dir() / f"on-limit-{spec.runtime}-{own_name(spec.runtime, account.name)}.json"
    env = clean_environment()
    apply_proxy_env(env, effective_proxy(runtime, account))
    # The hook is not the worker: its last output line is recorded in the job log, so a
    # hook that echoes its environment must not persist proxy credentials there. Workers
    # keep the configured proxy URL as-is; only this copy loses the userinfo.
    for key in list(env):
        if key.upper() in ("HTTP_PROXY", "HTTPS_PROXY"):
            env[key] = strip_proxy_userinfo(env[key])
    env.update({
        "CSA_LIMIT_RUNTIME": spec.runtime,
        "CSA_LIMIT_ACCOUNT": account.name,
        "CSA_LIMIT_MODEL": spec.model or runtime.default_model or "",
        "CSA_LIMIT_JOB": job_id,
        "CSA_LIMIT_AT": str(int(started_at)),
        "CSA_LIMIT_MESSAGE": result.message or "",
        "CSA_LIMIT_KIND": "usage_limit" if result.outcome == USAGE_LIMIT else "error",
    })
    if result.resets_at:
        env["CSA_LIMIT_RESETS_AT"] = str(int(result.resets_at))
    lock_path = stamp.with_suffix(".lock")
    # Acquire the dedupe lock in short slices: after each failed slice the success stamp
    # is re-checked, so a waiter whose attempt started before a success recorded meanwhile
    # resumes without running the hook again (and without the lock). The total wait is
    # bounded generously (each prior run can take up to the hook timeout); on expiry the
    # hook counts as failed and the job follows the usual usage-limit path.
    wait_bound = timeout + 60 + retries * timeout
    wait_deadline = time.monotonic() + wait_bound

    def already_succeeded() -> bool:
        saved = read_json(stamp, {}) or {}
        succeeded_at = saved.get("succeeded_at") if isinstance(saved, dict) else None
        return (isinstance(succeeded_at, (int, float)) and not isinstance(succeeded_at, bool)
                and succeeded_at > started_at)

    lock_stack = ExitStack()
    try:
        while True:
            if already_succeeded():
                return True, info(None, "", True,
                                  "on_limit already succeeded after this attempt started")
            if time.monotonic() >= wait_deadline:
                return False, info(None, "", False,
                                   f"could not acquire the on_limit lock within {wait_bound} seconds")
            try:
                lock_stack.enter_context(file_lock(lock_path, timeout=2.0))
                break
            except TimeoutError:
                continue
        if already_succeeded():
            return True, info(None, "", True, "on_limit already succeeded after this attempt started")
        try:
            argv = split_on_limit_command(command)
        except ValueError as exc:
            return False, info(None, "", False, f"could not parse the on_limit command: {exc}")
        if not argv:
            return False, info(None, "", False, "on_limit command is empty")
        try:
            process, timed_out, over_cap, line = _execute(argv, spec.cwd, env, folder, timeout, output_cap)
        except OSError as exc:
            return False, info(None, "", False, f"could not start: {exc}")
        if over_cap:
            detail = f"output exceeded the cap of {output_cap} bytes"
            if line:
                detail += f": {line}"
            return False, info(None, line, False, detail)
        if timed_out:
            detail = f"timed out after {timeout} seconds" + (f": {line}" if line else "")
            return False, info(None, line, False, detail)
        if process.returncode != 0:
            detail = f"exit code {process.returncode}" + (f": {line}" if line else "")
            return False, info(process.returncode, line, False, detail)
        try:
            write_json(stamp, {"succeeded_at": time.time(), "runtime": spec.runtime,
                               "account": account.name})
        except OSError:
            pass  # the hook succeeded; a lost stamp only costs a later re-run
        return True, info(0, line, False, "exit code 0")
    except (OSError, TimeoutError) as exc:
        return False, info(None, "", False, f"could not run; {exc}")
    finally:
        lock_stack.close()


def _execute(argv: list[str], cwd: str, env: dict[str, str], folder: Path, timeout: int, output_cap: int):
    # Synchronous containment: stdout/stderr go to files in the job folder, not
    # pipes, and we wait on the process itself in slices. A helper the hook spawns
    # that inherits stdout therefore cannot delay exit detection (a pipe would stay
    # open until the helper exits). Leaving worker_process ends the hook's whole
    # tree: when the hook exits or times out, helpers it left running end too. The
    # slices also bound how much a spewing hook can write before it is ended.
    out_path = folder / "on-limit.stdout.log"
    err_path = folder / "on-limit.stderr.log"

    def output_size() -> int:
        total = 0
        for path in (out_path, err_path):
            try:
                total += os.path.getsize(path)
            except OSError:
                pass
        return total

    with open_private(out_path, append=False) as out_handle, \
            open_private(err_path, append=False) as err_handle, \
            worker_process(
                argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=out_handle, stderr=err_handle,
            ) as process:
        timed_out = False
        over_cap = False
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            try:
                process.wait(timeout=min(ON_LIMIT_POLL_SECONDS,
                                          max(0.0, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                pass
            if process.poll() is not None:
                break
            if time.monotonic() >= deadline:
                timed_out = True
                break
            if output_size() > output_cap:
                over_cap = True
                break
        if not timed_out and not over_cap and output_size() > output_cap:
            over_cap = True  # exited fast, but already over the cap
    # stderr follows stdout in the recorded diagnostic, regardless of write order.
    tail = ON_LIMIT_OUTPUT_TAIL_BYTES // 4
    output = read_tail(out_path, tail) + "\n" + read_tail(err_path, tail)
    line = next((part.strip() for part in reversed(output.splitlines()) if part.strip()), "")
    return process, timed_out, over_cap, line
