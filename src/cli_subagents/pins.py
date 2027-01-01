"""The account the user chose for one session's workers (`csa pin`), and who has to respect it.

A pin belongs to one host session and says which account new workers of a runtime run on. It is a
small file in the state folder, named by a hash of the session's id, so sessions never see each
other's pins. `csa` checks it in create_job, which every CLI and MCP start, continuation and helper
passes through, and before a remote dispatch. The apps' own subagent tools are checked by a
PreToolUse hook (`native_guard.py`, and `csa hook inbox account-pin` in Claude Code).

Helpers find the pin through the job that started them: its record names the session at the top of
the chain. Nothing is copied, so setting or clearing a pin also counts for the next helper of a
worker that already runs. Running workers themselves are never touched.

A missing pin changes nothing. A pin that exists but can't be read, or an account that can't be
confirmed, refuses the start: the user named an account, so guessing another is the one wrong answer.
"""

from __future__ import annotations

import argparse
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import TYPE_CHECKING, Any, Iterable, Mapping

if TYPE_CHECKING:
    from cli_subagents.config import Account, RuntimeConfig

# The id of the top-level session first: a Codex subagent has a thread id of its own, and the
# desktop app's id outlives Claude Code's.
SESSION_VARS = {
    "claude": ("CLAUDE_CODE_HOST_SESSION_ID", "CLAUDE_CODE_SESSION_ID"),
    "codex": ("CODEX_SESSION_ID", "CODEX_THREAD_ID"),
    "antigravity": ("ANTIGRAVITY_CONVERSATION_ID",),
}
NATIVE_TOOLS = {
    "claude": ("Agent", "Task", "Workflow"),
    "codex": ("spawn_agent",),
    "antigravity": ("invoke_subagent",),
}
START_TOOLS = ("subagent_start", "subagent_resume", "subagent_message")
KEY = re.compile(r"[0-9a-f]{24}")
# Claude Code's shells name only the session, also in a subagent. Its hook input has the subagent's own id.
SHELL_TOOLS = ("Bash", "PowerShell")
CHANGE = re.compile(r"""\bcsa(?:\.exe)?["']?\s+(?:--home[=\s]\S+\s+)?pin\s+(?:set|clear|hooks\b[^|;&\n]*--(?:install|remove))\b""")
ASK = "Wait for it or ask the user. Only the user's own words may change the pin."
CHILD = "A subagent can't change the user's account pin. Report to the session that started you."

# Session keys an MCP client sent with the call now being handled (Codex names the session there).
_calling: ContextVar[tuple[str, ...]] = ContextVar("csa_calling_session", default=())


class PinError(ValueError):
    """A start that would leave the account the user pinned, or a pin that can't be read or changed here."""


def scope_key(host: str, session: str) -> str:
    return hashlib.sha256(f"{host}\0{session}".encode("utf-8")).hexdigest()[:24]


def env_keys(env: Mapping[str, str] | None = None, *, skip: str | None = None) -> list[str]:
    """Keys of the session ids in the environment.

    A session opened from another session's shell inherits that one's ids and counts as part of it.
    """

    env = os.environ if env is None else env
    return [scope_key(host, env[name]) for host, names in SESSION_VARS.items() if host != skip
            for name in names if env.get(name)]


def folder() -> Path:
    from cli_subagents.config import state_dir

    return state_dir() / "pins"


def _read(key: str) -> dict[str, Any] | None:
    path = folder() / f"{key}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise PinError(f"The user's account pin for this session can't be read ({path}: {type(exc).__name__}), so no "
                       "worker was started. Ask the user which account to use, then set it again with `csa pin set`.") from None
    if isinstance(data, dict):
        if isinstance(data.get("scope"), str) and KEY.fullmatch(data["scope"]):
            return data
        pins = data.get("pins")
        if (isinstance(pins, dict) and pins and type(data.get("only", False)) is bool
                and all(isinstance(item, dict) and isinstance(item.get("account"), str) for item in pins.values())):
            return data
    raise PinError(f"The user's account pin for this session is damaged ({path}), so no worker was started. Ask the "
                   "user which account to use, then set it again with `csa pin set`.")


def _root_path(key: str) -> Path:
    return folder() / "roots" / f"{key}.json"


def _root(key: str) -> str | None:
    """The main conversation of an Antigravity subagent, as its hook reported it."""

    path = _root_path(key)
    try:
        root = json.loads(path.read_text(encoding="utf-8"))["root"]
        if KEY.fullmatch(root):
            return root
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise PinError(f"csa can't read which conversation this subagent belongs to ({path}), so no worker was started. "
                   "Ask the user which account to use.")


@dataclass(frozen=True)
class Pin:
    key: str
    pins: dict[str, dict[str, Any]]
    only: bool = False

    @property
    def text(self) -> str:
        named = ", ".join(f"{runtime}:{item['account']}" for runtime, item in sorted(self.pins.items()))
        return named + (" and nothing else" if self.only else "")

    def account(self, runtime: RuntimeConfig) -> str | None:
        """The account this runtime's workers must use, or None when the pin leaves it open."""

        entry = self.pins.get(runtime.runtime)
        if entry is None:
            if self.only:
                raise PinError(f"The user pinned this task's workers to {self.text}, so no {runtime.runtime} worker "
                               f"may start. {ASK}")
            return None
        account = runtime.find(entry["account"])
        if account is None or not account.enabled:
            raise PinError(f"The user pinned {runtime.runtime} workers to '{entry['account']}', which is "
                           f"{'disabled' if account else 'not configured'} now. {ASK}")
        # The name has to mean what it meant to the user: the same folder and, where csa can read it, the same login.
        if entry.get("home", _home_of(account)) != _home_of(account) or (
                entry.get("seat") and seat_of(runtime, account) != entry["seat"]):
            raise PinError(f"csa can't confirm that '{account.name}' is still the login the user pinned {runtime.runtime} "
                           "workers to, so no worker was started. Ask the user, then set the pin again.")
        return account.name

    def check(self, runtime: RuntimeConfig, name: str | None) -> str | None:
        """The pinned account; refuses any other `name`."""

        pinned = self.account(runtime)
        named = runtime.find(name) if name else None
        name = named.name if named else name
        if pinned and name and name != pinned:
            raise PinError(f"The user pinned this task's {runtime.runtime} workers to '{pinned}', so '{name}' can't be "
                           f"used. Start it with account '{pinned}'. If '{pinned}' is busy: {ASK[0].lower()}{ASK[1:]}")
        return pinned


def find(keys: Iterable[str]) -> Pin | None:
    for key in keys:
        key = _root(key) or key
        seen: set[str] = set()
        while key not in seen:
            seen.add(key)
            record = _read(key)
            if record and "pins" in record:
                return Pin(key, record["pins"], bool(record.get("only")))
            if record:
                key = record["scope"]
    return None


def _job_keys(job_id: str) -> list[str]:
    """The session a worker belongs to: the one its record names, else that of the job that started it."""

    from cli_subagents import jobs

    spec: dict[str, Any] = {}
    seen: set[str] = set()
    current: Any = job_id
    while isinstance(current, str) and current and current not in seen:
        seen.add(current)
        try:
            spec = jobs._read_record(jobs.job_dir(current) / "spec.json")
        except ValueError:
            spec = {}
        if spec.get("pin_scope"):
            return [str(spec["pin_scope"])]
        if not spec and any(folder().glob("*.json")):
            raise PinError(f"The record of job {current} can't be read, so csa can't tell whether the user pinned an account "
                           "for this task. No worker was started. Ask the user.")
        current = spec.get("parent_job")
    # Jobs started by a csa without pins recorded only the host's own session ids.
    host = str((spec.get("parent") or {}).get("host") or "")
    return [scope_key(host, str(spec[name])) for name in ("owner_session", "host_session_id") if spec.get(name)]


def check_conversation(runtime: str, pinned: str, job: str, holder: str | None, *, named: bool, movable: bool) -> None:
    """Refuse to continue a conversation that another account holds, unless the caller asked to move it."""

    if not holder or holder == pinned or (named and movable):
        return
    way = (f"Name account '{pinned}' to move the conversation there" if movable
           else f"{runtime} can't move a conversation, so start the task fresh on '{pinned}'")
    raise PinError(f"Job {job} holds its conversation on '{holder}', but the user pinned this task's {runtime} workers "
                   f"to '{pinned}'. {way}, or ask the user.")


def limit_refusal(runtime: str, pinned: str, text: str) -> str:
    """A limit's refusal without its advice to take another account or runtime."""

    head, _, room = text.partition("\n")
    head = re.sub(r"Start this with runtime [^.]*?, or (\w)", lambda found: found[1].upper(), head)
    return (f"{head} The user pinned this task's {runtime} workers to '{pinned}': don't take another account or runtime "
            f"instead. {ASK}" + (f"\n{room}" if room else ""))


def scope_keys(pin: str | None = None) -> list[str]:
    """Every key the calling session may have, the most reliable source first.

    `pin` is a key a refusal handed to the model, for a server that can't tell its session. It only
    fills that gap: it never replaces a session the server knows or a pin that session has.
    """

    if job := os.environ.get("CLI_SUBAGENTS_JOB_ID"):
        return _job_keys(job)
    if called := _calling.get():
        return list(called)
    own = env_keys()
    if pin:
        if not KEY.fullmatch(str(pin)) or find([str(pin)]) is None:
            raise PinError(f"No account pin '{pin}' exists. Leave `pin` out unless a refusal named it.")
        mine = find(own)
        if mine is None and not os.environ.get("CLAUDE_CODE_HOST_SESSION_ID"):
            return [str(pin)]  # Claude Code's own id goes stale in a server after /clear
        if mine is None or mine.key != pin:
            raise PinError(f"Pin '{pin}' belongs to another session than the one this server runs in. Use `csa run` "
                           "from the session's own shell.")
    return own


def calling(client_meta: Any):
    """Remember the session ids Codex sends with each MCP call; returns the token for `done`."""

    meta = client_meta if isinstance(client_meta, dict) else {}
    ids = [meta[name] for name in ("sessionId", "threadId") if isinstance(meta.get(name), str) and meta[name]]
    return _calling.set(tuple(scope_key("codex", item) for item in ids))


def done(token: Any) -> None:
    _calling.reset(token)


# Which account the calling app is signed in to


def _home_of(account: Account) -> str:
    return hashlib.sha256(os.path.normcase(os.path.abspath(account.home.expanduser())).encode("utf-8")).hexdigest()[:24]


def seat_of(runtime: RuntimeConfig, account: Account) -> str | None:
    """A hash of the login and organization a Claude account folder holds; None when unknown."""

    if runtime.runtime != "claude":
        return None
    from cli_subagents import desktop_seat, plans
    from cli_subagents.config import account_kind
    from cli_subagents.fsutil import same_path

    if account_kind(account) != "subscription":
        return None
    home = account.home.expanduser()
    default = account.is_primary and same_path(home, Path.home() / ".claude")
    return desktop_seat._fingerprint(plans.claude_account_id(home, default_location=default))


def _session_seat() -> str | None:
    from cli_subagents import desktop_seat, plans
    from cli_subagents.config import default_primary

    direct = desktop_seat._fingerprint(plans.claude_caller_id())
    if direct:
        return direct
    if os.environ.get("CLAUDE_CODE_HOST_SESSION_ID") or os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "claude-desktop":
        return None  # the app can be on another login than the one cached in ~/.claude
    return desktop_seat._fingerprint(plans.claude_account_id(
        default_primary("claude"), default_location=not os.environ.get("CLAUDE_CONFIG_DIR")))


def session_uses(runtime: RuntimeConfig, name: str, transcript: str | None = None) -> bool | None:
    """Whether the calling session is signed in to account `name`; None when nothing proves it."""

    from cli_subagents import accounts

    account = runtime.find(name)
    if account is None:
        return None
    if job := os.environ.get("CLI_SUBAGENTS_JOB_ID"):
        from cli_subagents import jobs

        status = jobs.load_status(jobs.job_dir(job), repair=False) or {}
        attempts = status.get("attempts") or [{}]
        current = attempts[-1].get("account") or status.get("account") or status.get("assigned_account")
        return None if not current else status.get("runtime") == runtime.runtime and current == name
    if runtime.runtime == "claude":
        session, pinned = _session_seat(), seat_of(runtime, account)
        return session == pinned if session and pinned else None
    if runtime.runtime == "antigravity":
        # The app, the CLI and the IDE sign in separately and keep their data in different folders.
        parts = Path(transcript).expanduser().parts if transcript else ()
        if "brain" not in parts:
            return None
        data = Path(*parts[:len(parts) - 1 - parts[::-1].index("brain")])
        home = account.home.expanduser()
        if not account.is_primary:
            home = home / ".gemini" / "antigravity-cli"
        elif home.name != "antigravity-cli":
            home = home / "antigravity-cli"
        return accounts._same_login_home(data, home)
    return name in accounts.caller_accounts(runtime, [account])


def native_refusal(host: str, pin: Pin, transcript: str | None = None) -> str | None:
    """Why the app's own subagent tool may not start a worker now, and what to do instead."""

    from cli_subagents.config import load_config
    from cli_subagents.hosts import NATIVE_SUBAGENTS

    runtime = load_config().runtime(host)
    try:
        name = pin.account(runtime)
    except PinError as exc:
        return str(exc)
    if name is None:
        return None
    same = session_uses(runtime, name, transcript)
    if same:
        return None
    why = ("This session is signed in to another account" if same is False
           else f"csa can't confirm that this session is signed in to '{name}'")
    return (f"The user pinned this task's {host} workers to '{name}'. {why}, so {NATIVE_SUBAGENTS[host]} would run on the "
            f"wrong one and nothing was started. Start the same task with `csa run --watch --runtime {host} --account {name} "
            "--model MODEL --effort EFFORT --access read|edit --cwd FOLDER --prompt-file FILE`, or call subagent_start with the "
            f"same values. If '{name}' is busy: {ASK[0].lower()}{ASK[1:]}")


# The hook


def _event(host: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any], list[str]]:
    """(tool name, its arguments, the session keys the app itself reported)."""

    if host == "antigravity":
        call = payload.get("toolCall")
        call = call if isinstance(call, dict) else {}
        name, arguments = str(call.get("name") or ""), call.get("args")
        ids = [payload.get("rootConversationId"), payload.get("conversationId")]
        if name == "call_mcp_tool" and isinstance(arguments, dict):
            name, arguments = str(arguments.get("ToolName") or ""), arguments.get("Arguments")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = {}
    else:
        name, arguments = str(payload.get("tool_name") or ""), payload.get("tool_input")
        ids = [payload.get("session_id")]
    keys = [scope_key(host, item) for item in ids if isinstance(item, str) and item]
    return name, arguments if isinstance(arguments, dict) else {}, keys


def _start_tool(name: str) -> bool:
    return any(name == tool or name.endswith("_" + tool) for tool in START_TOOLS)


def guard(host: str, payload: dict[str, Any]) -> str | None:
    """The reason to deny this tool call, or None."""

    name, arguments, keys = _event(host, payload)
    native, start = name in NATIVE_TOOLS[host], _start_tool(name)
    if host == "codex":  # the tool's configurable namespace comes first, without a separator
        native = name.endswith(NATIVE_TOOLS[host]) and not name.startswith("mcp__")
    if host == "claude" and name in SHELL_TOOLS:
        return CHILD if payload.get("agent_id") and CHANGE.search(str(arguments.get("command") or "")) else None
    worker = bool(os.environ.get("CLI_SUBAGENTS_JOB_ID"))
    try:
        # One Codex or Antigravity process serves many chats: an id of its own in its environment
        # would be the chat it was launched from, not the one that is calling.
        pin = find(scope_keys() if worker else [*keys, *env_keys(skip=None if host == "claude" else host)])
        if pin is None:
            return None
        if host == "antigravity" and not worker and len(keys) == 2 and keys[1] not in (keys[0], pin.key):
            # A subagent's shell only knows its own conversation id. This names the main conversation, not
            # the pin, so it stays true when the pin is lifted or set again.
            try:
                known = _root(keys[1])
            except PinError:
                known = None  # a damaged note is written again
            if known != keys[0]:
                _write(f"roots/{keys[1]}", {"root": keys[0]})
                (folder() / f"{keys[1]}.json").unlink(missing_ok=True)
        if native:
            return native_refusal(host, pin, payload.get("transcriptPath"))
        # These servers keep the session id they were started with, or get none at all, so the
        # call itself has to name the pin. Codex sends the id with every call.
        if start and host != "codex" and not worker and arguments.get("pin") != pin.key:
            return (f"The user pinned this task's workers to {pin.text}. Call it again with pin '{pin.key}' so the server "
                    "knows; leave the account out or name the pinned one.")
        return None
    except Exception as exc:
        if not (native or start):
            return None
        return str(exc) if isinstance(exc, PinError) else (
            f"The user's account pin couldn't be checked ({type(exc).__name__}: {exc}), so nothing was started. Ask the user.")


def notice(host: str, session: Any) -> str:
    """One line for the start of a session, a resume or a compaction, so the pin isn't forgotten."""

    if os.environ.get("CLI_SUBAGENTS_JOB_ID"):
        return ""
    try:
        pin = find([*([scope_key(host, session)] if isinstance(session, str) and session else []),
                    *env_keys(skip=None if host == "claude" else host)])
    except PinError as exc:
        return str(exc)
    if pin is None:
        return ""
    return (f"The user pinned this session's workers and their helpers to {pin.text}. csa refuses other accounts. Don't "
            f"switch on a full or refused account, ask. For MCP starts pass pin '{pin.key}'. When the user lifts it: "
            "`csa pin clear --words \"<their words>\"`.")


# Setting and clearing


def _write(key: str, data: dict[str, Any]) -> None:
    from cli_subagents.fsutil import write_json

    write_json(folder() / f"{key}.json", data)


def _refuse_children() -> None:
    """Only the main session changes a pin. Claude Code's subagents share its ids, so its hook covers them."""

    env = os.environ
    worker = env.get("CLI_SUBAGENTS_JOB_ID") or env.get("CLI_SUBAGENTS_DEPTH") not in (None, "", "0")
    # In Codex's main thread both ids are the same.
    session, thread = env.get("CODEX_SESSION_ID"), env.get("CODEX_THREAD_ID")
    conversation = env.get("ANTIGRAVITY_CONVERSATION_ID")
    if worker or (session and thread and session != thread) or (
            conversation and _root(scope_key("antigravity", conversation))):
        raise PinError(CHILD)


def _own_keys() -> list[str]:
    _refuse_children()
    keys = env_keys()
    if not keys:
        raise PinError("This shell names no Claude Code, Codex or Antigravity session, so a pin would belong to nobody. "
                       "Run the command from the session's own shell tool.")
    return keys


def _words(words: str | None) -> str:
    if not words or not words.strip():
        raise PinError("--words must hold the user's own words")
    return words.strip()


def set_pin(targets: list[str], words: str, *, only: bool = False) -> Pin:
    from cli_subagents.config import load_config
    from cli_subagents.fsutil import file_lock

    keys, words = _own_keys(), _words(words)
    config = load_config()
    added: dict[str, dict[str, Any]] = {}
    for target in targets:
        name, _, wanted = target.partition(":")
        if not wanted or name not in config.runtimes:
            raise PinError(f"Name the pin as RUNTIME:ACCOUNT, for example claude:work, not '{target}'")
        if name in added:
            raise PinError(f"{name} can be pinned to one account only")
        runtime = config.runtime(name)
        account = runtime.find(wanted)
        if account is None or not account.enabled:
            raise PinError(f"No enabled {name} account is named '{wanted}'. Configured: "
                           + ", ".join(item.name for item in runtime.listed_accounts() if item.enabled))
        added[name] = {"account": account.name, "home": _home_of(account), "seat": seat_of(runtime, account)}
    with file_lock(folder().parent / "pins.lock"):
        try:
            current = find(keys)
        except PinError:
            current = None  # a damaged pin is replaced by what the user just said
        key = current.key if current else keys[0]
        pins = {**(current.pins if current else {}), **added}
        pin = Pin(key, pins, only or bool(current and current.only))
        _write(key, {"pins": pins, "only": pin.only, "words": words, "at": time.time()})
        for other in keys:
            if other != key:
                _write(other, {"scope": key})
    return pin


def clear_pin(runtimes: list[str], words: str) -> Pin | None:
    """Drop the whole pin, or only these runtimes. Returns what is left."""

    from cli_subagents.fsutil import file_lock

    keys, words = _own_keys(), _words(words)
    with file_lock(folder().parent / "pins.lock"):
        try:
            current = find(keys)
        except PinError:
            if runtimes:
                raise
            current = None
        left = {name: item for name, item in current.pins.items() if name not in runtimes} if current and runtimes else {}
        if current and left:
            pin = Pin(current.key, left, current.only)
            _write(current.key, {"pins": left, "only": pin.only, "words": words, "at": time.time()})
            return pin
        gone = {*keys, *([current.key] if current else [])}
        for path in folder().glob("*.json"):
            # Ids the session had before a /clear or restart still point at this pin.
            try:
                record = _read(path.stem) or {}
            except PinError:
                continue
            if record.get("scope") in gone:
                gone.add(path.stem)
        for key in gone:
            (folder() / f"{key}.json").unlink(missing_ok=True)
    return None


def add_parser(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "pin", help="Keep this session's new workers on the account the user named.",
        description="A pin covers this session's new workers and their helpers. Running workers, other sessions and "
        "unpinned runtimes are unaffected. Nothing falls back to another account while it is set.")
    actions = parser.add_subparsers(dest="pin_action", required=True)
    add = actions.add_parser("set", help="Pin one or more runtimes, each to one account.")
    add.add_argument("targets", nargs="+", metavar="RUNTIME:ACCOUNT")
    add.add_argument("--only", action="store_true", help="Also refuse workers of every runtime without a pin.")
    add.add_argument("--words", required=True, metavar="USER_WORDS", help="The user's own words that ask for it.")
    clear = actions.add_parser("clear", help="Lift the pin, or only the named runtimes.")
    clear.add_argument("runtimes", nargs="*", metavar="RUNTIME")
    clear.add_argument("--words", required=True, metavar="USER_WORDS", help="The user's own words that lift it.")
    actions.add_parser("show", help="Say what is pinned here.")
    check = actions.add_parser("check", help="For other launchers: exit 0 if this account may be used, else 2.")
    check.add_argument("target", metavar="RUNTIME:ACCOUNT")
    hooks = actions.add_parser("hooks", help="Guard the apps' own subagent tools in Codex and Antigravity.")
    mode = hooks.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="Say where the hook is installed (the default).")
    mode.add_argument("--install", action="store_true")
    mode.add_argument("--remove", action="store_true")
    hooks.add_argument("--target", choices=("all", "codex", "antigravity"), default="all")
    hooks.add_argument("--dry-run", action="store_true", help="Print what would change; write nothing.")


def _describe(pin: Pin | None) -> str:
    from cli_subagents import native_guard
    from cli_subagents.config import load_config
    from cli_subagents.hosts import NATIVE_SUBAGENTS, detect_host

    if pin is None:
        return "No account pin is set for this session."
    lines = [f"This session's new workers and their helpers are pinned to {pin.text}."]
    host = detect_host()
    if host in NATIVE_SUBAGENTS and host in pin.pins:
        config = load_config()
        name = pin.account(config.runtime(host))
        # Antigravity proves its login only inside the hook, so nothing is claimed for it here.
        same = session_uses(config.runtime(host), str(name)) if host != "antigravity" else None
        tool = NATIVE_SUBAGENTS[host]
        lines.append(f"{tool}: this session is on '{name}', so use it." if same else
                     f"{tool}: not confirmed on '{name}', so start workers with `csa run --runtime {host} --account {name}`.")
        if host != "claude" and not native_guard.installed(config, host):
            lines.append(f"{tool} isn't guarded yet: `csa pin hooks --install --target {host}`.")
    lines.append(f"MCP starts that ask for it: pin '{pin.key}'.")
    return "\n".join(lines)


def command(args: argparse.Namespace) -> int:
    if args.pin_action == "set":
        print(_describe(set_pin(args.targets, args.words, only=args.only)))
    elif args.pin_action == "clear":
        print(_describe(clear_pin(args.runtimes, args.words)))
    elif args.pin_action == "show":
        print(_describe(find(scope_keys())))
    elif args.pin_action == "check":
        from cli_subagents.config import load_config

        name, _, wanted = args.target.partition(":")
        runtime = load_config().runtime(name)
        account = runtime.find(wanted)
        if account is None:
            raise PinError(f"no {name} account named '{wanted}'")
        pin = find(scope_keys())
        if pin:
            pin.check(runtime, account.name)
        print(f"{name}:{account.name} may be used" + (f" (pinned to {pin.text})" if pin else " (no pin)"))
    else:
        from cli_subagents import native_guard
        from cli_subagents.config import load_config

        targets = native_guard.TARGETS if args.target == "all" else (args.target,)
        config = load_config()
        if args.install or args.remove:
            if not args.dry_run:
                _refuse_children()
            print("\n".join(native_guard.update(config, targets, args.install, args.dry_run)))
        else:
            print("\n".join(native_guard.status(config, targets)))
    return 0
