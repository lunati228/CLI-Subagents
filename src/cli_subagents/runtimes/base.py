"""Types shared by runtime adapters."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
import re
from typing import Any, Protocol

from cli_subagents.config import Account, RuntimeConfig

# Antigravity model names end in their reasoning effort; peek and cost accounting strip it.
EFFORT_SUFFIX_RE = re.compile(r"-(minimal|low|medium|high|xhigh|max)$")
ACCESS_LEVELS = ("read", "edit", "full")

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
# messages against 5% of 877 Opus 5.5 ones (2026-11-24). Relays copy that text, and
# Anthropic's reasoning_extraction classifier refused relay turns over it (2026-11-22/23).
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
    override: str | None = None  # user's words authorizing this start to exceed csa's caps
    max_budget_usd: float | None = None  # internal: granted per-attempt reservation, never caller-controlled
    sandbox: bool = False  # internal: shell commands use csa's sandbox (set by the runner)
    sandbox_backend: dict[str, Any] | None = None
    resume_activity_at: float | None = None  # last recorded turn in the conversation being resumed
    resume_from_model: str | None = None  # explicit Antigravity model switch; empty if the old model is unknown
    excluded_accounts: list[str] = field(default_factory=list)  # caller's own account names for this start
    parent_job: str | None = None
    host_session_id: str | None = None  # Claude Code session that started this job
    title: str | None = None  # original task, inherited by continuations

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobSpec":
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
    no_rotation: bool = False  # shared provider limits cannot be solved with another account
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
