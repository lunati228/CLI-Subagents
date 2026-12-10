"""`csa`: command-line front end for CLI Subagents."""

from __future__ import annotations

import argparse
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

from cli_subagents import __version__
from cli_subagents.constants import DEFAULT_MAX_WAIT, DEFAULT_WINDOW
from cli_subagents.errors import ToolError

# Parser choices and the account-name pattern, valued here so building the parser (and printing
# --version) does not import config or the runtime adapters. Same values as cli_subagents.config
# (RUNTIMES, NAME_RE) and cli_subagents.runtimes.base.ACCESS_LEVELS; command functions import the
# real modules when they run.
RUNTIMES = ("claude", "codex", "antigravity", "opencode")
ACCESS_LEVELS = ("read", "edit", "full")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _print(value: Any) -> None:
    if isinstance(value, str):
        print(value)
    else:
        print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def _read_stdin() -> str:
    # Some PowerShell pipes prepend a UTF-8 byte order mark; it is never part of the text.
    return sys.stdin.read().removeprefix("﻿")


def _read_file(path: str) -> str:
    """A task or message the caller wrote to a file: UTF-8, a byte order mark dropped."""

    try:
        return Path(path).expanduser().read_text(encoding="utf-8").removeprefix("\ufeff")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from None


def _job_arguments(parser: argparse.ArgumentParser, *, optional_prompt: bool = False) -> None:
    parser.add_argument("prompt", nargs="?" if optional_prompt else None, help="The task. Use '-' to read it from stdin.")
    parser.add_argument("--runtime", default="claude", choices=RUNTIMES)
    parser.add_argument("--account")
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument(
        "--allow-same-account", metavar="USER_WORDS",
        help="No longer starts anything: a seat signed in to the calling session's own account is always "
        "refused, because it is not a separate seat. Accepted so older callers keep working.",
    )
    parser.add_argument(
        "--override", metavar="USER_WORDS",
        help="The user's own words authorizing more parallel jobs. Bypass csa's caps and queueing only; "
        "never set this on your own judgment. Use only when the user asked for more jobs in this conversation "
        "or confirmed after a warning explaining how much of the 5-hour window is left.",
    )
    parser.add_argument("--access", choices=ACCESS_LEVELS)
    parser.add_argument("--max-turns", type=int)
    parser.add_argument("--timeout", type=int, default=1800, help="Seconds (default 1800).")
    parser.add_argument("--add-dir", action="append", default=[])
    parser.add_argument("--resume-job")
    parser.add_argument("--prompt-file", metavar="PATH",
                        help="Read the task from this UTF-8 file (kept as is) instead of the prompt argument.")


def _start(args: argparse.Namespace) -> dict[str, Any]:
    from cli_subagents import jobs

    relay_file = getattr(args, "relay_file", None)
    relay = getattr(args, "relay", False) or relay_file is not None
    if getattr(args, "prompt_file", None) is not None:
        if args.prompt is not None or relay:
            raise ValueError("--prompt-file cannot be combined with a prompt, --relay or --relay-file")
        args.prompt = _read_file(args.prompt_file)
    if relay_file is not None:
        if args.prompt is not None or getattr(args, "relay", False):
            raise ValueError("--relay-file cannot be combined with a prompt or --relay")
        from cli_subagents.relay_input import consume

        prompt = consume(relay_file)
    elif args.prompt is None:
        raise ValueError("a prompt, --prompt-file or --relay-file is required")
    else:
        prompt = None
    if relay and args.prompt == "-" and hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if prompt is None:
        prompt = _read_stdin() if args.prompt == "-" else args.prompt
    if relay:
        if relay_file is None and args.prompt != "-":
            raise ValueError("--relay requires '-' to read the complete relay prompt from stdin")
        options, prompt = _relay_prompt(prompt)
        if "resume" in options:
            return _resume(args, options, prompt)
        for key, value in options.items():
            setattr(args, key, value)
    access = args.access or ("read" if relay and args.runtime != "claude" else "edit")
    return jobs.create_job(
        runtime=args.runtime,
        prompt=prompt,
        cwd=str(Path(args.cwd).resolve()),
        account=args.account,
        model=args.model,
        effort=args.effort,
        override=args.override,
        allow_same_account=getattr(args, "allow_same_account", None),
        access=access,
        max_turns=args.max_turns,
        timeout_seconds=args.timeout,
        add_dirs=[str(Path(item).resolve()) for item in args.add_dir],
        resume_job=args.resume_job,
    )


_RELAY_KEYS = frozenset(("model", "effort", "access", "account", "cwd", "timeout", "window", "override", "resume"))
# Settings taken from the original job, except for an explicit Antigravity model switch.
_RESUME_FIXED = ("model", "effort", "access", "account", "cwd")


def _resume(args: argparse.Namespace, options: dict[str, Any], text: str) -> dict[str, Any]:
    """The relay option `resume=<job>`: continue that job's conversation (or message it while it runs).

    For a relay that has no job of its own yet, e.g. after a PC restart or when the job's
    first relay died. The task text is the follow-up. A stopped Antigravity job accepts an explicit model.
    """
    from cli_subagents import jobs, tools

    job_id = options["resume"]
    status = jobs.read_status(job_id)
    runtime = status.get("runtime")
    if runtime != args.runtime:
        raise ValueError(f"job {job_id} ran in {runtime}; resume it with the cli-subagents-{runtime} relay "
                         f"(or csa run --runtime {runtime})")
    fixed = [key for key in _RESUME_FIXED if key in options and not (key == "model" and runtime == "antigravity")]
    if fixed:
        raise ValueError(f"resume={job_id} continues that job with its own {', '.join(fixed)}; "
                         f"remove the {', '.join(key + '=' for key in fixed)} line(s)")
    for key in ("window", "override", "timeout"):
        if key in options:
            setattr(args, key, options[key])
    result = tools.continue_job(job_id, text, override=options.get("override"),
                                timeout_seconds=options.get("timeout"), model=options.get("model"))
    new_job = result.get("new_job")
    return {"job_id": new_job["job_id"] if new_job else job_id}
_RELAY_OPTION = re.compile(r"([a-zA-Z_][a-zA-Z0-9_-]*)(=|:[ \t]*)(.*)")


def _relay_prompt(text: str) -> tuple[dict[str, Any], str]:
    """Read only the leading option block; values are data, never shell syntax.

    A blank separator after the options is consumed once. From the first task
    line onward, including any later key=value lines, preserve the text exactly.
    Known keys also accept the older `model: value` spelling.
    """

    options: dict[str, Any] = {}
    position = 0
    for line in io.StringIO(text):
        body = line.removesuffix("\n").removesuffix("\r")
        match = _RELAY_OPTION.fullmatch(body)
        if not match or (match[2].startswith(":") and match[1] not in _RELAY_KEYS):
            if options and not body.strip():
                position += len(line)
            break
        key, value = match[1], match[3]
        if key not in _RELAY_KEYS:
            raise ValueError(f"unknown relay option: {key}")
        if key in options:
            raise ValueError(f"duplicate relay option: {key}")
        if not value.strip():
            raise ValueError(f"relay option {key} must not be empty")
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError(f"relay option {key} must not contain control characters")
        if key in ("window", "timeout"):
            if not re.fullmatch(r"[0-9]+", value):
                raise ValueError(f"relay option {key} must be a positive integer")
            value = int(value)
            if key == "window" and value < 1:
                raise ValueError("relay option window must be a positive integer")
            if key == "timeout" and not 30 <= value <= 21600:
                raise ValueError("relay option timeout must be between 30 and 21600")
        elif key == "access" and value not in ACCESS_LEVELS:
            raise ValueError(f"relay option access must be one of {ACCESS_LEVELS}")
        elif key == "account" and not NAME_RE.fullmatch(value):
            raise ValueError("relay option account must be an account name")
        elif key == "resume" and not re.fullmatch(r"[0-9a-z-]{1,64}", value):
            raise ValueError("relay option resume must be a job id")
        options[key] = value
        position += len(line)
    task = text[position:]
    if not task.strip():
        raise ValueError("relay task is empty")
    return options, task


# Accounts --------------------------------------------------------------------


def cmd_accounts(args: argparse.Namespace) -> int:
    from cli_subagents import accounts, setup, tools
    from cli_subagents.config import config_lock, homes_dir, load_config, save_config
    from cli_subagents.fsutil import make_private_dir
    from cli_subagents.runtimes import get_runtime

    config = load_config()
    runtime_config = config.runtime(args.runtime)
    runtime = get_runtime(args.runtime)
    action = args.action or "list"

    if action == "list":
        _print(tools.account_report(args.runtime))
        return 0

    if action == "reset":
        # The primary account can cool down too, so 'primary' is a valid name here.
        if not args.name or runtime_config.find(args.name) is None:
            print(f"No {args.runtime} account named '{args.name or ''}'. See: csa accounts list")
            return 1
        cleared = accounts.clear_cooldown(args.runtime, args.name)
        print(f"{args.runtime} account '{args.name}': " + ("cooldown cleared" if cleared else "had no cooldown"))
        return 0

    if args.runtime == "opencode":
        print("OpenCode uses your existing profile; manage login with opencode auth login. Extra csa accounts are not supported yet.")
        return 2

    if not args.name or not NAME_RE.match(args.name) or args.name == "primary":
        print("Give the account a short name: letters, digits, dot, dash or underscore ('primary' is reserved).")
        return 2

    if action == "add":
        home = Path(args.home).expanduser().resolve() if args.home else homes_dir() / args.runtime / args.name
        with config_lock():
            config = load_config()
            runtime_config = config.runtime(args.runtime)
            if runtime_config.find(args.name):
                print(f"{args.runtime} account '{args.name}' already exists.")
                return 1
            try:
                status, account = setup.register_account(config, args.runtime, args.name, home)
            except ValueError as exc:
                print(exc)
                return 1
            if status == "exists":
                print(f"That folder already belongs to {args.runtime} account '{account.name}'.")
                return 1
            make_private_dir(home)
            save_config(config)
        print(f"Added {args.runtime} account '{args.name}' with folder {home}")
        if getattr(runtime, "add_note", None):
            print(runtime.add_note)
        report = runtime.prepare(runtime_config, account, _probe_spec(args.runtime))
        _print_setup(report)
        if args.no_login:
            print(f"Log in later with: csa accounts login {args.name} --runtime {args.runtime}")
            return 0
        return _login(runtime_config, runtime, account)

    if action in ("remove", "enable", "disable"):
        with config_lock():
            config = load_config()
            runtime_config = config.runtime(args.runtime)
            account = runtime_config.find(args.name)
            if account is None:
                print(f"No {args.runtime} account named '{args.name}'. See: csa accounts list")
                return 1
            if action == "remove":
                runtime_config.accounts = [item for item in runtime_config.accounts if item.name != args.name]
                save_config(config)
                print(f"Removed '{args.name}' from the config. Its folder was left as is: {account.home}")
                return 0
            account.enabled = action == "enable"
            save_config(config)
            print(f"{args.name}: {'enabled' if account.enabled else 'disabled'}")
            return 0

    account = runtime_config.find(args.name)
    if account is None:
        print(f"No {args.runtime} account named '{args.name}'. See: csa accounts list")
        return 1

    if action == "login":
        return _login(runtime_config, runtime, account)
    if action == "sync":
        _print_setup(runtime.prepare(runtime_config, account, _probe_spec(args.runtime, args.cwd)))
        return 0
    print(f"Unknown action: {action}")
    return 2


def _probe_spec(runtime: str, cwd: str | None = None) -> JobSpec:
    from cli_subagents.runtimes.base import JobSpec

    return JobSpec(job_id="probe", runtime=runtime, prompt="", cwd=str(Path(cwd or os.getcwd()).resolve()))


def _print_setup(report: dict[str, Any]) -> None:
    for key, label in (("linked", "Linked"), ("copied", "Copied"), ("removed", "Removed")):
        if report.get(key):
            print(f"{label}: {', '.join(report[key])}")
    if report.get("mcp_servers"):
        print(f"Shared MCP servers: {', '.join(report['mcp_servers'])}")
    if report.get("plugin_dirs"):
        print(f"Shared plugins: {', '.join(Path(item).parts[-2] for item in report['plugin_dirs'])}")
    for key in ("conflicts", "warnings"):
        for message in report.get(key) or []:
            print(f"Note: {message}")


def _login(runtime_config, runtime, account: Account) -> int:
    argv, env = runtime.login_command(runtime_config, account)
    print(f"Opening the {runtime.name} login for '{account.name}'. Sign in with the account this profile should use.")
    if hasattr(runtime, "login_instructions"):
        print(runtime.login_instructions(account))
    cwd = runtime.login_cwd(account) if hasattr(runtime, "login_cwd") else None
    return subprocess.call(argv, env=env, cwd=cwd)


# Setup -----------------------------------------------------------------------


def cmd_setup(args: argparse.Namespace) -> int:
    from cli_subagents import setup
    from cli_subagents.config import load_config

    code, report = setup.run_setup(
        load_config(), args.host or ["auto"], args.account, dry_run=args.dry_run, claude_route=args.claude_route,
        sandbox=not args.no_sandbox, context=not args.no_context,
    )
    print()
    print(setup.format_report(report))
    return code


def cmd_update(args: argparse.Namespace) -> int:
    from cli_subagents import setup
    from cli_subagents.config import load_config

    code, report = setup.run_update(load_config(), args.host or ["auto"], dry_run=args.dry_run, package=not args.no_package,
                                    sandbox=not args.no_sandbox)
    print()
    print(setup.format_report(report, "update"))
    return code


# Doctor ----------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    from cli_subagents import jobs, limits, setup, spend, sync, tools
    from cli_subagents.config import load_config
    from cli_subagents.runtimes import get_runtime

    config = load_config()
    runtime_config = config.runtime(args.runtime)
    runtime = get_runtime(args.runtime)
    report = tools.account_report(args.runtime)
    _print(report)
    problems = 0
    for account in runtime_config.pool_accounts():
        copies = runtime.fallback_copies(account) if hasattr(runtime, "fallback_copies") else sync.fallback_copies(account.home)
        if copies and not account.is_primary:
            print(f"Note: account '{account.name}' has copies instead of links (they don't follow later edits "
                  f"until the next sync): {', '.join(copies)}")
    if args.runtime == "codex" and os.name == "nt":
        from cli_subagents.runtimes.codex import windows_sandbox_summary
        print(windows_sandbox_summary(runtime_config))
    from cli_subagents.sandbox import install as sandbox_install

    sandbox = sandbox_install.status(config.sandbox)
    if args.runtime == "opencode":
        print(sandbox_install.opencode_line(sandbox))
    print("\n" + "\n".join(sandbox_install.describe(sandbox)))
    if sandbox["problems"]:
        problems += 1
    hook_status, hooks_match = setup.claude_sandbox_hook_status(config)
    print("  " + hook_status)
    if not hooks_match:
        problems += 1
        print("Problem: Claude Code sandbox hooks do not match the configured mode. "
              "Run `csa setup` or `csa update`, then restart Claude Code.")
    if args.runtime == "claude":
        rule_status, has_rule = setup.relay_inbox_rule_status(config)
        print("  " + rule_status)
        if not has_rule:
            print("Warning: without that allow rule, auto mode can refuse a relay's task-file write. "
                  "Run `csa setup` or `csa update` to add it.")
    if args.runtime in ("antigravity", "opencode"):
        from cli_subagents.runtimes.reviewers import describe_chain

        own = (lambda: (runtime.find_binary(runtime_config) or [], None)) if args.runtime == "antigravity" else None
        print("Review gate " + "\n".join(describe_chain(runtime_config, own_agy=own)))
    print(f"\nEffective limits ({args.runtime}): when_full={runtime_config.when_full}, usage_ceiling={runtime_config.usage_ceiling}"
          + (f", runtime max_jobs={runtime_config.max_jobs}" if runtime_config.max_jobs else "")
          + (f", global max_jobs={config.max_jobs}" if config.max_jobs else ""))
    if "room_cap" in report.get("limits", {}):
        shown = report["limits"]
        left = shown["remaining_percent"]
        detail = f"{left:g}% left" if left is not None else "no usage data"
        print(f"  max_jobs_by_room: {shown['room_cap']} jobs at a time, {detail}; effective runtime cap {shown['effective_max_jobs']}")
    for entry in report["accounts"]:
        shown = entry.get("limits") or {}
        text = f"  {entry['name']}: up to {shown.get('max_jobs')} jobs ({shown.get('max_jobs_from')})"
        if shown.get("max_effort"):
            text += f", effort up to {shown['max_effort']} ({shown.get('max_effort_from')})"
        if shown.get("models"):
            text += f", models {', '.join(shown['models'])} ({shown.get('models_from')})"
        if shown.get("suggested_plan"):
            text += f"; suggested plan {shown['suggested_plan']}"
        if entry.get("explicit_only"):
            text += "; explicit-only"
        if not entry.get("enabled", True):
            text += "; disabled"
        if entry.get("spend_cap_usd") is not None:
            text += "; " + spend.describe(entry)
        print(text)
        for pool in entry.get("pools", []):
            print(f"    {pool['state']}")
    if not report["binary"]:
        print(f"\nProblem: no {args.runtime} binary found. Install it or set [{args.runtime}] binary in the config.")
        return 1
    for entry in report["accounts"]:
        auth = entry.get("auth") or {}
        if not auth.get("loggedIn") and entry.get("enabled", True):
            problems += 1
            flag = "" if args.runtime == "claude" else f" --runtime {args.runtime}"
            how = f"run: csa accounts login {entry['name']}{flag}"
            if entry["name"] == "primary" and args.runtime in ("claude", "codex", "antigravity", "opencode"):
                # 'primary' is reserved, so `csa accounts login primary` would be refused;
                # sign in with the host CLI itself instead (the same hints setup uses).
                how = setup.primary_login_hint(args.runtime)
            print(f"Problem: account '{entry['name']}' is not logged in. To fix it, {how}")
    if not args.live:
        print("\nAdd --live to start one tiny job per account and compare what each one loads.")
        return 1 if problems else 0

    cwd = str(Path(args.cwd).resolve())
    # Claude's cheapest model is a known alias; other runtimes use their default unless asked.
    model = args.model or ("haiku" if args.runtime == "claude" else None)
    started = []
    for account in runtime_config.pool_accounts():
        try:
            status = jobs.create_job(
                runtime=args.runtime,
                prompt="Reply with exactly: OK",
                cwd=cwd,
                account=account.name,
                model=model,
                access="read",
                max_turns=1,
                timeout_seconds=180,
            )
        except (limits.LimitError, spend.SpendLimitError) as exc:
            # One probe can fill the job cap and refuse the next; record it and keep
            # collecting the probes that did start instead of aborting the whole doctor.
            problems += 1
            print(f"\n[{account.name}] couldn't start a live probe: {exc}")
            continue
        started.append((account.name, status["job_id"]))
    loaded: dict[str, dict[str, Any]] = {}
    for name, job_id in started:
        status = jobs.wait_for(job_id, 200)
        init = status.get("init") or {}
        loaded[name] = init
        print(f"\n[{name}] {status.get('outcome')}: {status.get('message') or ''}")
        if init:
            local = [server["name"] for server in init.get("mcp_servers", []) if server.get("source") != "claudeai"]
            connectors = [server["name"] for server in init.get("mcp_servers", []) if server.get("source") == "claudeai"]
            print(f"  model {init.get('model')}, permission mode {init.get('permission_mode')}")
            print(f"  MCP servers ({len(local)}): {', '.join(sorted(local)) or '-'}")
            print(f"  claude.ai connectors (account-specific): {len(connectors)}")
            print(f"  plugins: {', '.join(sorted(init.get('plugins') or [])) or '-'}")
            print(f"  skills: {len(init.get('skills') or [])}, agents: {len(init.get('agents') or [])}")
        if status.get("outcome") != "success":
            problems += 1
    names = list(loaded)
    if len(names) > 1:
        base = loaded[names[0]]
        for name in names[1:]:
            for key in ("plugins", "skills", "agents"):
                missing = sorted(set(base.get(key) or []) - set(loaded[name].get(key) or []))
                extra = sorted(set(loaded[name].get(key) or []) - set(base.get(key) or []))
                if missing or extra:
                    print(f"Difference in {key} between {names[0]} and {name}: missing {missing}, extra {extra}")
            base_mcp = {s["name"] for s in base.get("mcp_servers", []) if s.get("source") != "claudeai"}
            other_mcp = {s["name"] for s in loaded[name].get("mcp_servers", []) if s.get("source") != "claudeai"}
            if base_mcp != other_mcp:
                print(f"Difference in MCP servers between {names[0]} and {name}: {sorted(base_mcp ^ other_mcp)}")
    return 1 if problems else 0


# Jobs ------------------------------------------------------------------------


def cmd_relay_path(args: argparse.Namespace) -> int:
    from cli_subagents.relay_input import fresh_path

    print(fresh_path(workspace=args.workspace))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from cli_subagents import jobs, tools

    if args.watch and args.follow:
        raise ValueError("--watch and --follow cannot be combined")
    try:
        status = _start(args)
    except (ValueError, RuntimeError, OSError, ToolError) as exc:
        if not args.relay and args.relay_file is None:
            raise
        from cli_subagents.follow import failed_start

        return failed_start(str(exc))
    if args.watch:
        from cli_subagents.watch import watch

        print(f"[csa] started job {status['job_id']}")
        sys.stdout.flush()
        return watch(status["job_id"], every=args.every, max_wait=args.max_wait, result_chars=args.result_chars)
    if args.follow:
        from cli_subagents.follow import follow

        return follow(status["job_id"], None, _follow_wait(args), window=args.window, marker=_relay_marker(args))
    print(f"Started {status['job_id']}", file=sys.stderr)
    status = jobs.wait_for(status["job_id"], _sync_wait_seconds(status["job_id"]))
    result = jobs.read_result(status["job_id"], 1_000_000)
    if result.get("result_truncated"):
        print(f"[csa] result truncated (result_truncated=true): showing the first "
              f"{len(result.get('result') or '')} characters; the full result is at {result.get('result_path')}")
    if result.get("state") == "done":
        jobs.claim_delivery(status["job_id"])
    if result.get("result"):
        print(result["result"])
    print(json.dumps(tools.summarize(result), indent=2, default=str), file=sys.stderr)
    return 0 if result.get("outcome") == "success" else 1


def _follow_wait(args: argparse.Namespace) -> float:
    return DEFAULT_MAX_WAIT if args.max_wait is None else args.max_wait


def _runner_deadline(spec: Any) -> float:
    """The runner's effective deadline for a job: created + timeout + queue wait (runner.Runner)."""

    from cli_subagents.config import load_config
    from cli_subagents.runner import CONTINUATION_QUEUE_SECONDS, QUEUE_TIMEOUT_SECONDS

    queue = CONTINUATION_QUEUE_SECONDS if getattr(spec, "resume_session", None) else QUEUE_TIMEOUT_SECONDS
    deadline = spec.created + spec.timeout_seconds + queue
    # An Antigravity continuation may wait to the end of its resume cache window (runner).
    if (getattr(spec, "runtime", None) == "antigravity" and getattr(spec, "resume_session", None)
            and getattr(spec, "resume_account", None) and not getattr(spec, "account", None)
            and getattr(spec, "resume_activity_at", None) is not None
            and getattr(spec, "resume_from_model", None) is None):
        try:
            config = load_config().runtime(spec.runtime)
            if config.failover == "on-limit":
                model = (getattr(spec, "model", None) or config.default_model or "").lower()
                minutes = (config.opus_resume_cache_minutes if model.startswith("claude-opus-")
                           else config.resume_cache_minutes)
                # Mirror runner.Runner: the cache window extends the queue wait itself, so the
                # deadline is created + timeout + max(queue, ceil(cache_until - created)).
                cache_until = spec.resume_activity_at + minutes * 60
                queue = max(queue, math.ceil(cache_until - spec.created))
                deadline = spec.created + spec.timeout_seconds + queue
        except Exception:
            pass  # a config problem keeps the plain queue bound
    return deadline


def _sync_wait_seconds(job_id: str) -> float:
    """How long a synchronous `csa run` waits: to the runner's deadline, plus a grace minute for
    the final status write. The old timeout+960 cut a queued continuation (45 min queue) short."""

    from cli_subagents import jobs

    return max(0.0, _runner_deadline(jobs.read_spec(job_id)) - time.time()) + 60


def _relay_marker(args: argparse.Namespace) -> str | None:
    """The relay's inbox file name: it appears in the relay's own transcript (identity line)."""

    return Path(args.relay_file).name if getattr(args, "relay_file", None) else None


def cmd_follow(args: argparse.Namespace) -> int:
    from cli_subagents.follow import follow

    if args.from_offset is not None and args.from_offset < 0:
        raise ValueError("--from must be 0 or more")
    return follow(args.job_id, args.from_offset, _follow_wait(args), window=args.window)


def cmd_watch(args: argparse.Namespace) -> int:
    from cli_subagents.watch import watch

    return watch(args.job_id, every=args.every, max_wait=args.max_wait, result_chars=args.result_chars)


def cmd_peek(args: argparse.Namespace) -> int:
    if args.since is not None:
        if not args.json:
            raise ValueError("--since needs --json")
        from cli_subagents import live

        _print(live.feed(args.job_id, args.since, limit=args.limit))
        return 0
    from cli_subagents import peek

    data = peek.snapshot(args.job_id, tool_calls=args.tools, text=not args.no_text)
    _print(data if args.json else peek.render(data))
    return 0


def cmd_message(args: argparse.Namespace) -> int:
    try:
        return _message(args)
    except (ValueError, RuntimeError, OSError, ToolError) as exc:
        if args.relay_file is None:
            raise
        from cli_subagents.follow import failed_start

        return failed_start(str(exc), job_id=args.job_id)


def _message(args: argparse.Namespace) -> int:
    from cli_subagents import tools

    if args.watch and args.follow:
        raise ValueError("--watch and --follow cannot be combined")
    if args.from_offset is not None:
        if not args.follow:
            raise ValueError("--from requires --follow")
        if args.from_offset < 0:
            raise ValueError("--from must be 0 or more")
    if args.text_file is not None:
        if args.text is not None or args.relay_file is not None:
            raise ValueError("--text-file cannot be combined with message text or --relay-file")
        text = _read_file(args.text_file)
    elif args.relay_file is not None:
        if args.text is not None:
            raise ValueError("--relay-file cannot be combined with message text")
        from cli_subagents.relay_input import consume

        text = consume(args.relay_file)
    else:
        if args.text is None:
            raise ValueError("message text or --relay-file is required")
        text = _read_stdin() if args.text == "-" else args.text
    override = args.override
    if args.relay_file is not None and args.reply_to is None:
        found, text = _message_override(text)
        override = override or found
    arguments = {"job_id": args.job_id, "text": text, "reply_to": args.reply_to}
    if override:
        arguments["override"] = override
    if args.no_add_dir and args.add_dir:
        raise ValueError("--no-add-dir cannot be combined with --add-dir")
    if args.access:
        arguments["access"] = args.access
    if args.cwd:
        arguments["cwd"] = str(Path(args.cwd).resolve())
    if args.add_dir or args.no_add_dir:
        arguments["add_dirs"] = [str(Path(item).resolve()) for item in args.add_dir or []]
    result = tools.call("subagent_message", arguments)
    if args.watch:
        from cli_subagents.watch import watch

        new_job = result.get("new_job")
        if result.get("paused"):
            print(f"[csa] job {args.job_id}: {result['delivered']}: job {new_job['job_id']}")
        elif new_job:
            print(f"[csa] job {args.job_id} had stopped; continued its conversation as job {new_job['job_id']}")
        else:
            print(f"[csa] {result.get('delivered')} (message {result.get('message_id')}) · job {result['job_id']}")
        sys.stdout.flush()
        return watch(new_job["job_id"] if new_job else result["job_id"], every=args.every, max_wait=args.max_wait,
                     result_chars=args.result_chars)
    if args.follow:
        from cli_subagents.follow import follow

        new_job = result.get("new_job")
        job_id = new_job["job_id"] if new_job else args.job_id
        # A continuation has its own event log; an old job's offset cannot apply.
        start = None if new_job else args.from_offset
        return follow(job_id, start, _follow_wait(args), window=args.window, marker=_relay_marker(args))
    _print(result)
    return 0


_MESSAGE_OVERRIDE = re.compile(r"override=([^\r\n]*)\r?\n(?:\r?\n)?")


def _message_override(text: str) -> tuple[str | None, str]:
    """A follow-up file may begin with one `override=USER_WORDS` line (then a blank line), for a
    continuation the user authorized beyond the caps. Everything else stays message text."""

    match = _MESSAGE_OVERRIDE.match(text)
    if not match or not match[1].strip() or any(ord(char) < 32 or ord(char) == 127 for char in match[1]):
        return None, text
    rest = text[match.end():]
    return (match[1], rest) if rest.strip() else (None, text)


def cmd_start(args: argparse.Namespace) -> int:
    from cli_subagents import tools

    _print(tools.summarize(_start(args)))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from cli_subagents import jobs, tools

    _print(tools.summarize(jobs.wait_for(args.job_id, args.wait)))
    return 0


def cmd_result(args: argparse.Namespace) -> int:
    from cli_subagents import tools

    _print(tools.call("subagent_result", {"job_id": args.job_id, "max_chars": args.max_chars}))
    return 0


def cmd_wait(args: argparse.Namespace) -> int:
    from cli_subagents import tools

    _print(tools.call("subagent_wait", {"job_ids": args.job_ids, "timeout_seconds": args.timeout}))
    return 0


def cmd_cancel(args: argparse.Namespace) -> int:
    from cli_subagents import jobs, tools

    _print(tools.summarize(jobs.cancel(args.job_id)))
    return 0


def cmd_pause(args: argparse.Namespace) -> int:
    from cli_subagents import jobs, tools

    _print(tools.summarize(jobs.pause(args.job_id)))
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    from cli_subagents import tools

    text = " ".join(args.text or []).strip() or None
    if text == "-":
        text = _read_stdin()
    result = tools.resume_job(args.job_id, text, override=args.override or None)
    if args.watch:
        from cli_subagents.watch import watch

        new_job = result.get("new_job")
        print(f"[csa] job {args.job_id} resumed as job {new_job['job_id']}")
        sys.stdout.flush()
        return watch(new_job["job_id"], every=args.every, max_wait=args.max_wait, result_chars=args.result_chars)
    _print(result)
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    from cli_subagents import usage_view
    from cli_subagents.config import load_config

    if args.json:
        _print(usage_view.json_snapshot(load_config, cached=args.cached, force=args.refresh))
    else:
        _print(usage_view.render(usage_view.snapshot(load_config(), force=args.refresh)))
    return 0


def cmd_jobs(args: argparse.Namespace) -> int:
    from cli_subagents import jobs

    if getattr(args, "json", False):
        from cli_subagents.peek import job_feed

        default_history = args.all and args.session is None and args.limit is None
        limit = 20 if default_history else args.limit
        _print(job_feed(limit, include_finished=args.all, session_id=args.session,
                        include_chain_history=default_history))
        return 0
    listed = jobs.list_jobs(20 if args.limit is None else args.limit, resumable_only=getattr(args, "resumable", False))
    for job in listed:
        created = time.strftime("%m-%d %H:%M", time.localtime(job.get("created_at") or 0))
        override = f"  override={json.dumps(job['override'], ensure_ascii=False)}" if job.get("override") else ""
        chain = ""
        if job.get("continues"):
            chain += f"  continues {job['continues']}"
        if job.get("continued_by"):
            chain += f"  continued by {job['continued_by']}"
        elif job.get("resumable") and job.get("outcome") != "success":
            chain += "  resumable"
        task = f"  {json.dumps(job['task'][:60], ensure_ascii=False)}" if job.get("task") else ""
        print(f"{job['job_id']}  {created}  {job.get('runtime')}  {job.get('state')}/{job.get('outcome') or '-'}  "
              f"{job.get('account') or '-'}{override}{chain}{task}")
    if getattr(args, "resumable", False) and listed:
        print("Continue one with `csa message <job> --watch <text>` (in the background) after `csa peek <job>` "
              "shows it stopped. Never start a new job for the same work.")
    return 0


# Interactive launcher --------------------------------------------------------


def cmd_launch(args: argparse.Namespace, extra: list[str]) -> int:
    """Open an interactive CLI on the account with the most room, with the shared setup."""
    from cli_subagents import accounts
    from cli_subagents.config import load_config
    from cli_subagents.fsutil import batch_argument_problem
    from cli_subagents.runtimes import get_runtime

    config = load_config()
    runtime_config = config.runtime(args.runtime)
    runtime = get_runtime(args.runtime)
    if args.account:
        account = runtime_config.find(args.account)
        if account is None:
            print(f"No {args.runtime} account named '{args.account}'.")
            return 1
    else:
        from cli_subagents import quota

        ranked, _ = accounts.ranked_accounts(runtime_config,
                                             pool=quota.pool_for(runtime_config, runtime_config.default_model))
        if not ranked:
            print(f"Every {args.runtime} account is cooling down after a usage limit.")
            return 1
        account = ranked[0]
    setup = runtime.prepare(runtime_config, account, _probe_spec(args.runtime))
    argv, env = runtime.interactive(runtime_config, account, setup)
    full_argv = [*argv, *extra]
    # The same guard workers get in fsutil.worker_process: a .cmd/.bat shim runs through
    # cmd.exe, which would reinterpret unquoted &, |, %, ... in these arguments.
    problem = batch_argument_problem(full_argv) if os.name == "nt" else None
    if problem:
        print(f"csa: {Path(str(full_argv[0])).name} is a batch file run by cmd.exe and {problem}; "
              "point the runtime's binary setting at the program itself (an .exe, or node with its script)",
              file=sys.stderr)
        return 2
    print(f"Starting {args.runtime} on account '{account.name}'", file=sys.stderr)
    return subprocess.call(full_argv, env=env)


# Entry point -----------------------------------------------------------------


def _positive_seconds(value: str) -> int:
    try:
        seconds = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("--window must be a positive integer") from None
    if seconds < 1:
        raise argparse.ArgumentTypeError("--window must be a positive integer")
    return seconds


def build_parser(*, full_commands: bool = True) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="csa", description="CLI Subagents: run tasks in other agent CLIs under your own accounts.")
    parser.add_argument("--version", action="version", version=f"cli-subagents {__version__}")
    parser.add_argument("--home", dest="csa_home", help="Use this folder instead of ~/.cli-subagents (sets CLI_SUBAGENTS_HOME).")
    sub = parser.add_subparsers(dest="command", required=True)
    if full_commands:
        from cli_subagents import context, rules

        rules.add_parser(sub)
        context.add_parser(sub)
    else:
        # Same names and help lines as rules.add_parser / context.add_parser, without importing
        # those modules (they pull in config and fsutil). parse_args asks for the full parsers
        # whenever the command actually is rules or context, so their options parse as before.
        sub.add_parser("rules", help="Show, install or remove optional delegation rules.")
        sub.add_parser("context", help="Show, install or remove the shared-context block in Codex's and Antigravity's instruction files.")

    mcp_parser = sub.add_parser("mcp", help="Run the MCP server on stdio.")
    mcp_parser.add_argument("--worker", help=argparse.SUPPRESS)
    # A delegating worker's own job tools (see runtimes.base.delegate_server).
    mcp_parser.add_argument("--host", choices=("claude", "codex", "antigravity"), help=argparse.SUPPRESS)
    mcp_parser.add_argument("--neutral", action="store_true", help=argparse.SUPPRESS)

    accounts_parser = sub.add_parser("accounts", help="List, add, log in, sync, reset or remove accounts.")
    accounts_parser.add_argument(
        "action", nargs="?", choices=("list", "add", "login", "sync", "remove", "enable", "disable", "reset"),
        help="reset clears an account's usage-limit cooldown.",
    )
    accounts_parser.add_argument("name", nargs="?")
    accounts_parser.add_argument("--runtime", default="claude", choices=RUNTIMES)
    accounts_parser.add_argument("--home", help="Folder for this account (default ~/.cli-subagents/homes/<runtime>/<name>).")
    accounts_parser.add_argument("--no-login", action="store_true")
    accounts_parser.add_argument("--cwd", default=os.getcwd(), help="Project used to resolve local MCP servers for sync.")

    setup_parser = sub.add_parser(
        "setup", help="Install the plugin into Claude Code, Codex and Antigravity and register existing account folders.",
        description="Installs the cli-subagents plugin through each host's own terminal commands, registers "
        "existing logged-in account folders, and lists what is left for you (logins, restarts). "
        "It never runs a login and never reads credential files.",
    )
    setup_parser.add_argument(
        "--host", action="append", choices=("claude", "codex", "antigravity", "auto"),
        help="Host to install into; repeat for several (default auto: every host that is installed).",
    )
    setup_parser.add_argument(
        "--account", action="append", default=[], metavar="[RUNTIME:]NAME=FOLDER",
        help="Register an existing, logged-in account folder and sync it, e.g. max-2=~/.claude-2 or "
        "codex:plus-2=~/.codex-2 (the runtime is guessed from the folder when left out). Repeatable.",
    )
    setup_parser.add_argument("--dry-run", action="store_true", help="Print the plan; change nothing (read-only checks still run).")
    setup_parser.add_argument(
        "--no-sandbox", action="store_true",
        help="Don't install or check csa's MXC sandbox for workers (Windows; about 540 MB to download once).",
    )
    setup_parser.add_argument(
        "--no-context", action="store_true",
        help="Don't add or refresh the shared-context block that points Codex and Antigravity at your Claude Code "
        "instructions, skills and notes (see `csa context`).",
    )
    setup_parser.add_argument(
        "--claude-route", choices=("auto", "cli", "settings"), default="auto",
        help="auto: `claude plugin ...`, or settings.json when the claude command is missing or fails. "
        "settings: only declare the plugin in settings.json (Claude Code installs it on its next start).",
    )

    update_parser = sub.add_parser(
        "update", help="Reinstall csa from GitHub and update the plugin in every host that has it.",
        description="Reinstalls the csa package with the tool that installed it (pipx, uv or pip) and updates "
        "the cli-subagents plugin through each host's own terminal commands.",
    )
    update_parser.add_argument("--host", action="append", choices=("claude", "codex", "antigravity", "auto"),
                               help="Host to update; repeat for several (default auto: every host that has the plugin).")
    update_parser.add_argument("--no-package", action="store_true", help="Only update the plugins, not the csa package.")
    update_parser.add_argument("--dry-run", action="store_true", help="Print the plan; change nothing (read-only checks still run).")
    update_parser.add_argument("--no-sandbox", action="store_true",
                               help="Don't install, update or check csa's MXC sandbox for workers.")

    doctor = sub.add_parser("doctor", help="Check binaries, logins and shared setup.")
    doctor.add_argument("--runtime", default="claude", choices=RUNTIMES)
    doctor.add_argument("--live", action="store_true", help="Run one tiny job per account (uses a little quota).")
    doctor.add_argument("--model", help="Model for --live jobs (default: haiku for claude, the CLI's default otherwise).")
    doctor.add_argument("--cwd", default=os.getcwd())

    for name, help_text in (("run", "Run a task and print the result."), ("start", "Start a task in the background.")):
        _job_arguments(sub.add_parser(name, help=help_text), optional_prompt=True)  # or --prompt-file
    run_parser = sub.choices["run"]
    run_parser.add_argument("--relay", action="store_true",
                            help="Read leading relay key=value options and the task from stdin ('-').")
    run_parser.add_argument("--relay-file", metavar="PATH",
                            help="Consume a UTF-8 csa inbox file as the complete relay prompt, then delete it.")
    relay_path = sub.add_parser("relay-path", help="Print a fresh absolute filename for a relay's file tool.")
    relay_path.add_argument("--workspace", action="store_true",
                            help="Use the caller's .csa-relay-inbox instead of the csa home inbox.")
    run_parser.add_argument(
        "--follow", action="store_true",
        help="Print the worker's steps as they happen, then the result (see csa follow).",
    )
    run_parser.add_argument("--max-wait", type=float, help="With --follow: stop watching after this many seconds "
                            "(default 540). With --watch: no limit unless given.")
    follow_parser = sub.add_parser(
        "follow", help="Print a job's steps as they happen, then its result.",
        description="Prints one line per worker event and ends with one marker: DONE or FAILED (with the result), "
        "STILL RUNNING (with the command to keep watching) or QUESTION (with the commands to answer and continue).",
    )
    follow_parser.add_argument("job_id")
    follow_parser.add_argument("--from", dest="from_offset", type=int, metavar="OFFSET",
                               help="Continue at this byte offset, as printed by an earlier follow (default: from the start).")
    follow_parser.add_argument("--max-wait", type=float, help="Stop watching after this many seconds (default 540).")

    status = sub.add_parser("status", help="Show a job's state.")
    status.add_argument("job_id")
    status.add_argument("--wait", type=float, default=0)
    result = sub.add_parser("result", help="Show a job's result.")
    result.add_argument("job_id")
    result.add_argument("--max-chars", type=int, default=20000)
    cancel = sub.add_parser("cancel", help="Stop a job.")
    cancel.add_argument("job_id")
    pause_parser = sub.add_parser("pause", help="Pause a running job: stop its worker, keep its conversation.")
    pause_parser.add_argument("job_id")
    resume_parser = sub.add_parser(
        "resume", help="Resume a stopped job (paused, cancelled, or stopped another way).",
        description="Continues the job's conversation as a new job, with optional follow-up text. "
        "A job that still runs is refused; watch or message it instead.",
    )
    resume_parser.add_argument("job_id")
    resume_parser.add_argument("text", nargs="*", help="Optional follow-up text for the resumed worker ('-' reads stdin).")
    resume_parser.add_argument("--override", metavar="USER_WORDS",
                               help="The user's own words authorizing this start beyond csa's caps "
                               "(replaces the original job's override). Never on your own judgment.")
    resume_parser.add_argument("--watch", action="store_true",
                               help="Then wait for the resumed job like `csa watch` (run the command in the background).")
    resume_parser.add_argument("--every", type=float, default=300,
                               help="Watching: one progress line every this many seconds (default 300; 0 for none).")
    resume_parser.add_argument("--result-chars", type=int, default=1500,
                               help="Watching: how much of the result to print at the end (default 1500).")
    resume_parser.add_argument("--max-wait", type=float,
                               help="Exit with STILL RUNNING after this many seconds (default: no limit).")
    wait = sub.add_parser("wait", help="Wait until a job finishes or sends a message.")
    wait.add_argument("job_ids", nargs="+")
    wait.add_argument("--timeout", type=int, default=1800)
    message = sub.add_parser(
        "message", help="Send a follow-up or an answer to a job.",
        description="A running job gets the message as a follow-up; a stopped job continues its conversation as a "
        "new job. --access, --cwd and --add-dir switch the job's access, folder or extra folders, up or down: a "
        "stopped job continues with them, a running job is paused first (its worker stops, its conversation is "
        "kept) and then continues with them. The worker is told what changed.",
    )
    message.add_argument("job_id")
    message.add_argument("text", nargs="?", help="The message. Use '-' to read it from stdin.")
    message.add_argument("--relay-file", metavar="PATH", help="Consume and delete a UTF-8 csa inbox message file.")
    message.add_argument("--reply-to")
    message.add_argument(
        "--override", metavar="USER_WORDS",
        help="Only when the message continues a stopped job: the user's own words authorizing it beyond csa's "
        "caps (replaces the original job's override). Never on your own judgment.",
    )
    message.add_argument("--follow", action="store_true",
                         help="Follow the running job or its new continuation, with an authenticated header and status.")
    message.add_argument("--from", dest="from_offset", type=int, metavar="OFFSET",
                         help="With --follow: continue at this event offset if the same job is still running; "
                         "a new continuation always starts from the beginning.")
    message.add_argument("--max-wait", type=float,
                         help="With --follow: stop watching after this many seconds (default 540). "
                         "With --watch: no limit unless given.")
    message.add_argument("--text-file", metavar="PATH", help="Read the message from this UTF-8 file (kept as is).")
    message.add_argument("--access", choices=ACCESS_LEVELS,
                         help="Continue with this access (read, edit, or full only when the user asked). Pauses a "
                         "running job first.")
    message.add_argument("--cwd", metavar="PATH", help="Continue in this project folder (Claude Code and Codex jobs). "
                         "Pauses a running job first.")
    message.add_argument("--add-dir", action="append", metavar="PATH",
                         help="Replace the job's extra folders (repeatable). Pauses a running job first.")
    message.add_argument("--no-add-dir", action="store_true", help="Drop the job's extra folders.")
    for watcher in (run_parser, follow_parser, message):
        watcher.add_argument("--window", type=_positive_seconds, nargs="?", const=DEFAULT_WINDOW, metavar="SECONDS",
                             help="Relay mode: print only the worker's messages, return as soon as a new one is "
                             "complete or after this many seconds, and repeat the window in continuations "
                             f"(bare --window: {DEFAULT_WINDOW}; omitted: print every event, keep --max-wait behavior).")
    watch_parser = sub.add_parser(
        "watch", help="Wait quietly for a job; exit when it ends or asks something (run it in the background).",
        description="The heartbeat for a manager: no model calls, one short neutral line every --every seconds, "
        "and an exit with a short summary and the next command when the job finishes, fails, is cancelled or "
        "asks the manager a question. Run it as a background task; it never exits early while the job runs.",
    )
    watch_parser.add_argument("job_id")
    watch_parser.add_argument("--max-wait", type=float,
                              help="Exit with STILL RUNNING after this many seconds (default: no limit; for hosts "
                              "whose background tasks have a time limit).")
    peek_parser = sub.add_parser(
        "peek", help="Read-only look at a job: state, liveness, current step, last tool calls, last message.",
        description="Never disturbs the job: no inbox writes, no delivery, no locks. Shows whether the job (or the "
        "newest job of its chain) still runs, so check it before you resume a job.",
    )
    peek_parser.add_argument("job_id")
    peek_parser.add_argument("--tools", type=int, default=8, help="How many recent tool calls to show (default 8).")
    peek_parser.add_argument("--no-text", action="store_true", help="Leave out the worker's own words (messages, notes).")
    peek_parser.add_argument("--json", action="store_true", help="Print the snapshot as JSON.")
    peek_parser.add_argument(
        "--since", metavar="CURSOR",
        help="With --json: only what is new since CURSOR (0 for the first read), for live views that poll. "
        "See docs/live-feed.md.")
    peek_parser.add_argument("--limit", type=int, default=100, help="With --since: at most this many items (default 100).")
    for parser_with_watch in (run_parser, message, watch_parser):
        if parser_with_watch is not watch_parser:
            parser_with_watch.add_argument(
                "--watch", action="store_true",
                help="Then wait for the job like `csa watch` (run the command in the background).")
        parser_with_watch.add_argument(
            "--every", type=float, default=300,
            help="Watching: one progress line every this many seconds (default 300; 0 for none).")
        parser_with_watch.add_argument(
            "--result-chars", type=int, default=1500,
            help="Watching: how much of the result to print at the end (default 1500).")
    jobs_parser = sub.add_parser("jobs", help="List recent jobs.")
    jobs_parser.add_argument("--limit", type=int)
    jobs_parser.add_argument("--all", action="store_true", help="With --json, include recent finished jobs.")
    jobs_parser.add_argument("--session", help="With --json, include only jobs in this host session and their helpers.")
    jobs_format = jobs_parser.add_mutually_exclusive_group()
    jobs_format.add_argument("--json", action="store_true", help="Print active jobs as JSON.")
    jobs_format.add_argument("--resumable", action="store_true",
                             help="Only stopped jobs that can be continued and that no later job continued.")
    usage_parser = sub.add_parser("usage", help="Show account usage and spend caps.")
    usage_parser.add_argument("--json", action="store_true", help="Print usage as JSON.")
    usage_mode = usage_parser.add_mutually_exclusive_group()
    usage_mode.add_argument("--cached", action="store_true", help="With --json, use the last saved usage snapshot.")
    usage_mode.add_argument("--refresh", action="store_true", help="Refresh provider usage even when cached figures are recent.")

    launcher = sub.add_parser("launch", help="Open an interactive session on the best account with the shared setup.")
    launcher.add_argument("--runtime", default="claude", choices=RUNTIMES)
    launcher.add_argument("--account")

    hook = sub.add_parser("hook", help="Claude Code hook commands (see hooks/hooks.json).")
    hook.add_argument(
        "action", choices=("await", "pending", "inbox", "relay-write", "claude-sandbox",
                           "claude-sandbox-start", "claude-sandbox-end"),
        help="await: wake the main session when a job finishes or asks something. "
        "pending: list uncollected results at session start. inbox: a worker's follow-ups. "
        "relay-write: allow a relay's new Write inside the csa inbox only. "
        "claude-sandbox/start/end: opt-in main-session PowerShell containment.",
    )
    hook.add_argument("job_id", nargs="?", help="The worker's job (inbox only).")

    runner = sub.add_parser("_runner", help=argparse.SUPPRESS)
    runner.add_argument("job_id")
    return parser


def _prescan(argv: list[str]) -> tuple[str | None, str | None]:
    """The first of --version/-h/--help before the subcommand, and the subcommand token.

    Mirrors argparse's order well enough to answer --version (and to know whether the full
    rules/context parsers are needed) before the parser exists: global options come first,
    `--home` takes the next token as its value, and `--` ends option scanning. Long options
    may be abbreviated to any unique prefix (`--ver`, `--he`, `--hom`), as argparse allows;
    an ambiguous prefix (`--h`) or an explicit value on --help/--version is an error in
    argparse, so it blocks any later --version fast path and the real parser reports it.
    """

    long_globals = ("--help", "--version", "--home")
    special: str | None = None
    blocked = False  # an error-firing token came first; argparse would exit 2 there
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            return special, argv[index + 1] if index + 1 < len(argv) else None
        if token.startswith("--"):
            name, separator, _value = token.partition("=")
            matches = [option for option in long_globals if option.startswith(name)]
            if len(matches) > 1:
                blocked = True
                index += 1
                continue
            if matches == ["--home"]:
                if separator:
                    index += 1  # --home=<v> is one token
                elif index + 1 < len(argv) and argv[index + 1] == "--":
                    blocked = True  # `--` is the separator, not a value: argparse errors (rc2)
                    index += 1
                else:
                    index += 2  # --home eats the next token as its value
                continue
            if matches == ["--version"]:
                if separator:
                    blocked = True
                elif special is None and not blocked:
                    special = "version"
            elif matches == ["--help"]:
                if separator:
                    blocked = True
                elif special is None and not blocked:
                    special = "help"
            index += 1  # unique --version/--help above, or an unknown long option argparse collects
            continue
        if token.startswith("-") and token != "-":
            if special is None and not blocked and "h" in token[1:]:
                special = "help"  # -h, alone or in a short cluster, fires when argparse reaches it
            index += 1
            continue
        return special, token
    return special, None


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse csa's arguments the same way on every supported Python."""

    special, subcommand = _prescan(argv)
    if special == "version":
        # The argparse version action, answered without building the parser (or importing
        # what the parser's subcommands pull in) just to print the version.
        print(f"cli-subagents {__version__}")
        raise SystemExit(0)
    parser = build_parser(full_commands=subcommand in ("rules", "context"))
    args, unknown = parser.parse_known_args(argv)
    # Python 3.11's argparse fills `message`'s optional text before later options, so in
    # `csa message JOB --follow -` the trailing text comes back unparsed. Take it back here.
    if (args.command == "message" and args.text is None and len(unknown) == 1
            and (unknown[0] == "-" or not unknown[0].startswith("-"))):
        args.text = unknown.pop()
    if unknown:
        parser.error("unrecognized arguments: " + " ".join(unknown))
    return args


def _split_launch_passthrough(argv: list[str]) -> tuple[list[str], list[str]]:
    """Split `csa [global options] launch [options] -- <args for the launched CLI>`.

    The subcommand is the first non-option token once the global options before it
    (`--home <folder>`, `--home=<folder>`, flag-only options) are skipped, so
    `csa --home state launch -- --model x` passes `--model x` through like
    `csa launch -- --model x` does.
    """

    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--home":
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        break
    if index >= len(argv) or argv[index] != "launch" or "--" not in argv[index + 1 :]:
        return argv, []
    cut = argv.index("--", index + 1)
    return argv[:cut], argv[cut + 1 :]


def _rules_command(args: argparse.Namespace) -> int:
    from cli_subagents import rules

    return rules.command(args)


def _context_command(args: argparse.Namespace) -> int:
    from cli_subagents import context

    return context.command(args)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # Everything after `csa launch [options] --` goes to the launched CLI.
    argv, extra = _split_launch_passthrough(argv)
    args = parse_args(argv)
    if args.command == "jobs" and args.session is not None and not args.json:
        print("csa: jobs --session requires --json", file=sys.stderr)
        return 2
    if args.command == "usage" and args.cached and not args.json:
        print("csa: usage --cached requires --json", file=sys.stderr)
        return 2
    if getattr(args, "csa_home", None):
        # CLI-22: pin --home to an absolute path now, against the invoking folder, so a later
        # chdir (or a worker started elsewhere) can't silently move config, jobs and state.
        os.environ["CLI_SUBAGENTS_HOME"] = str(Path(args.csa_home).expanduser().resolve())
    if args.command == "hook":
        from cli_subagents.hooks import main as run_hook

        return run_hook(args.action, args.job_id)
    try:
        if args.command == "mcp":
            from cli_subagents.mcp_server import main as serve

            return serve(args.worker, host=args.host, neutral=args.neutral)
        if args.command == "_runner":
            from cli_subagents.runner import main as run_job

            return run_job(args.job_id)
        handlers = {
            "rules": _rules_command,
            "context": _context_command,
            "accounts": cmd_accounts,
            "setup": cmd_setup,
            "update": cmd_update,
            "doctor": cmd_doctor,
            "run": cmd_run,
            "start": cmd_start,
            "status": cmd_status,
            "result": cmd_result,
            "cancel": cmd_cancel,
            "pause": cmd_pause,
            "resume": cmd_resume,
            "jobs": cmd_jobs,
            "usage": cmd_usage,
            "wait": cmd_wait,
            "message": cmd_message,
            "follow": cmd_follow,
            "watch": cmd_watch,
            "peek": cmd_peek,
            "relay-path": cmd_relay_path,
        }
        if args.command == "launch":
            return cmd_launch(args, extra)
        return handlers[args.command](args)
    except (ValueError, RuntimeError, ToolError) as exc:
        print(f"csa: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
