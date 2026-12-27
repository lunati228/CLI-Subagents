"""Types shared by runtime adapters."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import copy
import hashlib
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Hashable, Protocol, TypeVar

from cli_subagents.config import Account, RuntimeConfig
from cli_subagents.constants import ACCESS_LEVELS as ACCESS_LEVELS

# Antigravity model names end in their reasoning effort; peek and cost accounting strip it.
EFFORT_SUFFIX_RE = re.compile(r"-(minimal|low|medium|high|xhigh|max)$")

# Outcomes a finished attempt can have.
SUCCESS = "success"
USAGE_LIMIT = "usage_limit"
AUTH = "auth"
ERROR = "error"
TIMEOUT = "timeout"
CANCELLED = "cancelled"
PAUSED = "paused"
MAX_TURNS = "max_turns"
BUDGET = "budget"
NO_ACCOUNT = "no_account"
LOST = "lost"


class AccountSetupBusy(TimeoutError):
    """An account's setup lock could not be acquired before the worker started."""

# Environment variables that identify or authenticate the *host* session.
# A worker must never inherit them, or it may run as the host's account.
HOST_ENV_PREFIXES = ("CLAUDE", "ANTHROPIC_", "OPENCODE_", "CODEX_COMPANION_", "CODEX_THREAD", "CLI_SUBAGENTS_", "AGY_REVIEW_")
HOST_ENV_EXACT = {
    "ANTIGRAVITY_AGENT",
    "CODEX_HOME",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "OPENAI_ORGANIZATION",
    "OPENAI_PROJECT",
    "CODEX_API_KEY",
    "MCP_CONNECTION_NONBLOCKING",
    "MCP_SERVER_CONNECTION_BATCH_SIZE",
}
KEEP_ENV = {"CLAUDE_CODE_GIT_BASH_PATH", "CLI_SUBAGENTS_HOME"}


PARENT_SERVER = "csa-parent"


def parent_server(job_id: str) -> dict[str, Any]:
    """MCP server entry that gives a worker message_parent, ask_parent and check_parent_messages."""

    import sys
    from pathlib import Path

    from cli_subagents.config import home

    package_root = str(Path(__file__).resolve().parents[2])
    return {
        "command": sys.executable,
        "args": ["-I", str(Path(package_root) / "cli_subagents" / "__main__.py"), "mcp", "--worker", job_id],
        "env": {"PYTHONPATH": package_root, "CLI_SUBAGENTS_HOME": str(home())},
    }


def delegate_server(job_id: str, depth: int, host: str) -> dict[str, Any]:
    """MCP server entry with the job tools, for a worker that may start helpers of its own.

    The depth counter and the parent job id travel in the entry itself, so they reach the
    server whether or not the worker's CLI passes its own environment on. `--host` names that
    CLI (its MCP call timeout caps the waits); `--neutral` keeps the product name out of
    everything the server says.
    """

    import sys
    from pathlib import Path

    from cli_subagents.config import home

    package_root = str(Path(__file__).resolve().parents[2])
    return {
        "command": sys.executable,
        "args": ["-I", str(Path(package_root) / "cli_subagents" / "__main__.py"), "mcp", "--host", host, "--neutral"],
        "env": {
            "PYTHONPATH": package_root,
            "CLI_SUBAGENTS_HOME": str(home()),
            "CLI_SUBAGENTS_DEPTH": str(depth),
            "CLI_SUBAGENTS_JOB_ID": job_id,
        },
    }


WORKER_TOOLS_NOTE = (
    " You can talk to the main session using message_parent for short progress "
    "notes or early findings, ask_parent only when you truly can't decide something from the task and "
    "the files, and check_parent_messages between major steps to pick up follow-up instructions."
)
DELEGATE_NOTE = (
    " You may start helper subagents of your own with the cli-subagents tools (subagent_start, then "
    "subagent_wait and subagent_result) when that clearly helps. Your helpers can't start subagents, and "
    "can't get more access than you have. Choose their models by the user's delegation rules."
)
# The same for workers that must not see the product name (Antigravity). It names the server,
# since agy calls an MCP tool by server and tool name.
NEUTRAL_DELEGATE_NOTE = (
    " You may start helper subagents when that clearly helps, with the tools of the {server} server: "
    "subagent_start (a complete task, an absolute cwd, access) returns a job id; subagent_wait returns when "
    "a helper finishes or asks something, so call it again while helpers run; subagent_peek shows what one "
    "is doing without disturbing it; subagent_message answers its question (reply_to) or sends a follow-up; "
    "subagent_result gives its final answer. Helpers get at most your access and folders and can't start "
    "helpers of their own. Choose their models by the user's delegation rules."
)
# DeepSeek writes its reasoning into the visible text between tool calls ("Let me check...
# Actually..."), where Claude models keep it in thinking blocks: 56% of 1,343 paid DeepSeek
# messages against 5% of 877 Opus 5.5 ones (2026-11-24). That visible reasoning drew
# `reasoning_extraction` refusals from Anthropic when copied on (2026-11-22/23).
STATUS_NOTE = (
    " Between tool calls, write at most one short status line for the user, like \"Found the date bug "
    "in parser.py; running its tests next.\" Keep your reasoning in your thinking: no \"Let me\", "
    "\"Actually\", \"Wait\", self-corrections or repeated lines in what you write."
)


def thinks_aloud(model: str | None) -> bool:
    """Workers that write their reasoning as visible text between steps: DeepSeek, paid or free."""

    return "deepseek" in (model or "").lower()


def clean_environment(source: dict[str, str] | None = None) -> dict[str, str]:
    """Copy of the environment without host-session identity or credentials."""

    source = dict(os.environ if source is None else source)
    result: dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if upper in KEEP_ENV:
            result[key] = value
            continue
        if upper in HOST_ENV_EXACT or upper.startswith(HOST_ENV_PREFIXES):
            continue
        result[key] = value
    return result


def effective_proxy(config: RuntimeConfig, account: Account) -> str | None:
    """The proxy for a worker: the account's own `proxy` setting, else the runtime's."""

    for value in (getattr(account, "proxy", None), getattr(config, "proxy", None)):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def apply_proxy_env(env: dict[str, str], proxy: str | None) -> dict[str, str]:
    """Point a worker's environment at `proxy`, merging any existing NO_PROXY/no_proxy.

    Sets HTTP_PROXY/HTTPS_PROXY and their lowercase forms; NO_PROXY and no_proxy both
    become the merged list (existing entries first, then localhost, 127.0.0.1 and ::1
    when missing). An empty or missing proxy changes nothing.
    """

    if not isinstance(proxy, str) or not proxy.strip():
        return env
    value = proxy.strip()
    merged: list[str] = []
    seen: set[str] = set()
    for key in ("NO_PROXY", "no_proxy"):
        for part in re.split(r"[,\s]+", str(env.get(key) or "")):
            part = part.strip()
            if part and part.casefold() not in seen:
                seen.add(part.casefold())
                merged.append(part)
    for required in ("localhost", "127.0.0.1", "::1"):
        if required not in seen:
            merged.append(required)
            seen.add(required)
    for key in list(env):
        if key.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
            del env[key]
    env["HTTP_PROXY"] = env["http_proxy"] = value
    env["HTTPS_PROXY"] = env["https_proxy"] = value
    env["NO_PROXY"] = env["no_proxy"] = ",".join(merged)
    return env


# Version/auth probes spawn a subprocess per call, and account_report/doctor ask per
# account, per call. 60s: a version or login only changes when the user installs or
# signs in, so bursts within a minute share one spawn, while a long-lived MCP server
# still re-probes within a minute of any change. Failures are never cached (callers
# pass cacheable): a missing binary installed or a login completed mid-process must
# be seen on the very next call, not a minute later.
PROBE_TTL_SECONDS = 60.0

_probe_cache: dict[Hashable, tuple[float, Any]] = {}
_probe_lock = threading.Lock()  # guards the dicts only; never held across a probe
_probe_key_locks: dict[Hashable, threading.Lock] = {}
T = TypeVar("T")


def env_fingerprint(env: dict[str, str]) -> str:
    """Short hash of an env dict, for probe cache keys: the probe ran with this env."""

    digest = hashlib.sha256()
    for key in sorted(env):
        digest.update(key.encode())
        digest.update(b"=")
        digest.update(str(env[key]).encode())
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def cached_probe(key: Hashable, probe: Callable[[], T], *, ttl: float = PROBE_TTL_SECONDS,
                 cacheable: Callable[[T], bool] | None = None) -> T:
    """Run `probe` (usually a subprocess spawn) unless a fresh-enough result is cached.

    Single-flight is per key: concurrent callers for the same key share one spawn,
    but a slow probe for one key never blocks probes for other keys (the global
    lock is held only for dict lookups, never across the probe). Results are
    deep-copied in and out: a caller mutating a returned dict must not poison the
    cache. A result `cacheable` rejects is returned but not stored.
    """

    def fresh() -> tuple[bool, Any]:
        with _probe_lock:
            hit = _probe_cache.get(key)
            if hit is not None and time.monotonic() < hit[0]:
                return True, copy.deepcopy(hit[1])
            return False, None

    found, value = fresh()
    if found:
        return value
    with _probe_lock:
        key_lock = _probe_key_locks.setdefault(key, threading.Lock())
    with key_lock:
        found, value = fresh()  # another caller may have probed while we waited
        if found:
            return value
        value = probe()
        if cacheable is None or cacheable(value):
            with _probe_lock:
                _probe_cache[key] = (time.monotonic() + ttl, copy.deepcopy(value))
        return value


def clear_probe_cache() -> None:
    with _probe_lock:
        _probe_cache.clear()


def require_local_execution(fields: dict[str, Any]) -> None:
    """Check before a tool or a saved job discards unknown fields."""
    if fields.get("execution", "local") != "local" or "cloud_env" in fields or "cloud" in fields:
        raise ValueError("This entry point supports local execution only. Use codex exec --cloud directly on your own approved login or csa cloud for another eligible account.")


@dataclass
class JobSpec:
    job_id: str
    runtime: str
    prompt: str
    cwd: str
    account: str | None = None
    model: str | None = None
    effort: str | None = None
    access: str = "edit"
    max_turns: int | None = None
    timeout_seconds: int = 1800
    add_dirs: list[str] = field(default_factory=list)
    resume_session: str | None = None
    resume_account: str | None = None  # account folder that holds resume_session
    parent: dict[str, Any] | None = None  # host CLI of the main session and its context paths
    depth: int = 1
    can_delegate: bool = False  # depth < max_depth: the worker keeps csa's tools and may start helpers
    created: float = 0.0
    # The user's own words for this start, one field per kind of limit (constants.OVERRIDES).
    override: str | None = None  # the number of jobs and the usage ceiling
    override_spend: str | None = None  # soft spend caps
    override_model: str | None = None  # model rules and soft model limits
    max_budget_usd: float | None = None  # internal: granted per-attempt reservation, never caller-controlled
    sandbox: bool = False  # internal: shell commands use csa's sandbox (set by the runner)
    sandbox_backend: dict[str, Any] | None = None
    resume_activity_at: float | None = None  # last recorded turn in the conversation being resumed
    resume_from_model: str | None = None  # explicit Antigravity model switch; empty if the old model is unknown
    excluded_accounts: list[str] = field(default_factory=list)  # caller's own account names for this start
    parent_job: str | None = None
    host_session_id: str | None = None  # Claude Code session that started this job
    # The calling session that owns this top-level job, stable across app restarts and
    # rewinds where the host offers such an id (the desktop app's session id), else the
    # host CLI's own session or thread id. Helpers have none: their root job's owner counts.
    owner_session: str | None = None
    title: str | None = None  # original task, inherited by continuations
    strict_pins: bool = False
    read_first: list[str] = field(default_factory=list)

    @classmethod
    def probe(cls, runtime: str, cwd: str | None = None) -> "JobSpec":
        return cls(job_id="probe", runtime=runtime, prompt="", cwd=str(Path(cwd or os.getcwd()).resolve()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobSpec":
        require_local_execution(data)
        known = {name for name in cls.__dataclass_fields__}
        return cls(**{key: value for key, value in data.items() if key in known})


@dataclass
class Launch:
    argv: list[str]
    env: dict[str, str]
    stdin: str
    session_id: str | None
    warnings: list[str] = field(default_factory=list)



@dataclass
class AttemptResult:
    outcome: str
    message: str = ""
    text: str = ""
    session_id: str | None = None
    resets_at: float | None = None
    cost_usd: float | None = None
    usage: dict[str, Any] | None = None
    num_turns: int | None = None
    error_text: str = ""  # the error output the outcome was judged from (Retry-After hints and the like)
    before_start: bool = False  # ended by a runtime's preflight check; the worker never ran
    at_capacity: bool = False  # terminal provider overload; stays ERROR, never a quota cooldown
    interruption: str = ""  # why the provider dropped a run that may simply continue ("connection lost"); stays ERROR
    no_rotation: bool = False  # shared provider limits cannot be solved with another account
    messages_seen: int = 0  # messages from the main session the CLI reported adding while the worker ran
    account_cooldown: bool = True  # False: the limit covers some models only (OpenCode's free tier)


class Parser(Protocol):
    session_id: str | None
    last_text: str

    def feed(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Consume one event. May return a usage update for the account pool."""

    def progress(self) -> dict[str, Any]:
        ...

    def finish(self, exit_code: int | None, stderr_tail: str) -> AttemptResult:
        ...


class Runtime(Protocol):
    name: str

    def find_binary(self, config: RuntimeConfig) -> list[str] | None:
        ...

    def version(self, config: RuntimeConfig) -> str | None:
        ...

    def auth_status(self, config: RuntimeConfig, account: Account) -> dict[str, Any]:
        ...

    def prepare(self, config: RuntimeConfig, account: Account, spec: JobSpec) -> dict[str, Any]:
        ...

    def launch(
        self, config: RuntimeConfig, account: Account, spec: JobSpec, prompt: str, setup: dict[str, Any]
    ) -> Launch:
        ...

    def new_parser(self) -> Parser:
        ...

    def login_command(self, config: RuntimeConfig, account: Account) -> tuple[list[str], dict[str, str]]:
        ...
