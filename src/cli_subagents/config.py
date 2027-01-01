"""User configuration (`~/.cli-subagents/config.toml`) and state locations."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import json
import math
import os
from pathlib import Path
import re
import sys
import tomllib
from typing import Any, Iterator

from cli_subagents.records import object_or_empty
from cli_subagents.launch_options import NAME_RE, RUNTIMES
from cli_subagents.fsutil import file_lock, write_private, write_text

# Runtimes whose extra accounts are "use at your own risk" (Antigravity: Google's FAQ says
# consumer plans don't support automated account rotation). Failover is on by default, as for
# the others; with failover = "off", unpinned jobs run on the primary account only.
OPT_IN_FAILOVER = ("antigravity",)
FAILOVER_MODES = ("off", "on-limit")
WHEN_FULL_MODES = ("refuse", "queue")
# The review gate (Antigravity and OpenCode read/edit jobs): who judges what its fixed rules
# can't settle. A chain of reviewers, tried in order until one gives a verdict.
GATED_RUNTIMES = ("antigravity", "opencode")
REVIEWERS = ("agy", "claude", "codex", "off")  # values of the one-entry `reviewer` key
# Provider names in [[review.reviewers]] -> the gate's reviewer kinds. OpenCode is not a
# reviewer: its free models' data terms, and the worker would judge itself.
REVIEW_PROVIDERS = {"claude": "claude", "antigravity": "agy", "agy": "agy", "codex": "codex"}
LEGACY_DEFAULT_KIND = {"antigravity": "agy", "opencode": "claude"}  # `reviewer_model` alone meant this kind
WEB_SEARCH_MODES = ("disabled", "cached", "indexed", "live")
WINDOWS_SANDBOX_MODES = ("unelevated", "elevated", "off")
REASONING_SUMMARY_MODES = ("detailed", "concise", "auto", "none", "off")
SPEND_PERIODS = ("day", "week", "month", "total")


# A relative CLI_SUBAGENTS_HOME binds to the folder the process started in: resolving it on
# every call would let a later chdir silently move config, jobs and state to another folder.
# One pin per relative folder, keyed by its normalized spelling, so "state", "./state" and
# "state/" share the binding made at first use.
_RELATIVE_HOME_CACHE: dict[str, Path] = {}


def home() -> Path:
    """Root folder for config, job records and per-account homes (always absolute)."""

    override = os.environ.get("CLI_SUBAGENTS_HOME")
    if not override:
        return Path.home() / ".cli-subagents"
    path = Path(override).expanduser()
    if path.is_absolute():
        return path.resolve()
    key = os.path.normcase(os.path.normpath(override))
    if key not in _RELATIVE_HOME_CACHE:
        _RELATIVE_HOME_CACHE[key] = path.resolve()
    return _RELATIVE_HOME_CACHE[key]


def config_path() -> Path:
    return home() / "config.toml"


def jobs_dir() -> Path:
    return home() / "jobs"


def state_dir() -> Path:
    return home() / "state"


def cache_dir() -> Path:
    return home() / "cache"


def homes_dir() -> Path:
    return home() / "homes"


def default_primary(runtime: str) -> Path:
    if runtime == "claude":
        configured = os.environ.get("CLAUDE_CONFIG_DIR")
        return Path(configured).expanduser() if configured else Path.home() / ".claude"
    if runtime == "codex":
        configured = os.environ.get("CODEX_HOME")
        return Path(configured).expanduser() if configured else Path.home() / ".codex"
    if runtime == "antigravity":
        return Path.home() / ".gemini" / "antigravity-cli"
    if runtime == "opencode":
        return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"
    raise ValueError(f"unknown runtime: {runtime}")


@dataclass
class SpendCap:
    amount_usd: float
    window: str  # rolling duration, e.g. "24h" or "7d"


@dataclass
class Account:
    name: str
    home: Path
    enabled: bool = True
    is_primary: bool = False
    fallback: bool = False  # used only when every other account is busy, cooling down or excluded
    # Limits (see plans.py). None means "not set": the plan preset, then the runtime default, decide.
    plan: str | None = None
    max_jobs: int | None = None
    max_effort: str | None = None
    models: list[str] | None = None
    # True: `models` and `max_effort` are the user's own rules, not what the account offers; override_model passes them.
    soft_model_limits: bool = False
    explicit_only: bool = False  # only a start that names this account may use it
    # How the account is paid for (see account_kind): "subscription", "api" or "openrouter".
    # None: detected from the account's settings.json.
    kind: str | None = None
    label: str | None = None  # display name in `csa usage` and the pane; None: the account name
    # Pane section for the account's OpenRouter key spend, e.g. "DeepSeek (OpenRouter)"; None: "Other accounts".
    section: str | None = None
    spend_cap_usd: float | None = None
    spend_period: str = "month"
    spend_since: str | None = None  # UTC date or ISO datetime; starts a new accounting window
    spend_caps: list[SpendCap] = field(default_factory=list)
    # The caps above only refuse new starts: no running job gets a budget from them, and override_spend passes them.
    soft_spend_caps: bool = False
    # Soft weekly cap on the OpenRouter key in the account's own settings.json (see openrouter.py).
    # It refuses new starts like a quota step; override_spend lets one through.
    openrouter_weekly_cap_usd: float | None = None
    # Most one job may spend: its --max-budget-usd, so one job can't reserve the whole cap.
    job_budget_usd: float | None = None
    # Per-account overrides of the runtime's `proxy` and `on_limit` (see "Proxy and usage-limit
    # hooks" in docs/configuration.md). None: the runtime's value applies.
    proxy: str | None = None
    on_limit: str | None = None
    on_limit_timeout: int | None = None
    on_limit_retries: int | None = None
    # Other names it answers to, for example the one it had before a rename (see account_names.py).
    aliases: list[str] = field(default_factory=list)


ACCOUNT_KINDS = ("subscription", "api", "openrouter")
_API_ENV_KEYS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
_detected_kinds: dict[str, tuple[int, str]] = {}


def account_kind(account: Account) -> str:
    """How an account is paid for: its configured kind, else what its settings.json says.

    An OpenRouter base URL means "openrouter", any other API endpoint, key or key helper
    means "api", and anything else is a subscription login.
    """

    if account.kind:
        return account.kind
    path = account.home.expanduser() / "settings.json"
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return "subscription"
    cached = _detected_kinds.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        settings = None
    kind = "subscription"
    if isinstance(settings, dict):
        env = object_or_empty(settings.get("env"))
        if "openrouter.ai" in str(env.get("ANTHROPIC_BASE_URL") or "").lower():
            kind = "openrouter"
        elif any(str(env.get(key) or "").strip() for key in _API_ENV_KEYS) or settings.get("apiKeyHelper"):
            kind = "api"
    _detected_kinds[str(path)] = (stamp, kind)
    return kind


@dataclass
class QuotaPool:
    name: str
    models: list[str]
    per_account: int | None = None
    total: int | None = None
    weekly_jobs: int | None = None
    cooldown_minutes: int | None = None


@dataclass
class ModelRule:
    """One [[model_rules]] entry: the efforts the user lets some models run at (see model_rules.py)."""

    models: list[str]  # globs, or a plain family name such as "opus"; "*" for every model no other rule names
    efforts: list[str] | None = None  # None: any; empty: never without the user's words
    default: str | None = None  # the effort of a start that names none
    instead: str | None = None  # what a refusal suggests besides the allowed efforts
    helpers: bool = True  # False: a job csa started may not start these models itself

    @property
    def default_effort(self) -> str | None:
        return self.default or (self.efforts[0] if self.efforts and len(self.efforts) == 1 else None)


@dataclass
class ReviewerEntry:
    """One reviewer in the review gate's chain."""

    kind: str  # "claude", "agy" or "codex"
    model: str | None = None  # None: the provider's reviewer default
    account: str | None = None  # an account of that provider; None: the primary (agy in an Antigravity job: the job's own)
    timeout: int | None = None  # seconds for this reviewer; None: an even share of the gate's time
    effort: str | None = None  # claude and codex only; None: the reviewer's default (claude's CLI default, codex low)

    @property
    def provider(self) -> str:
        return "antigravity" if self.kind == "agy" else self.kind


REVIEW_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")

# Entries whose CLI or account is unavailable are skipped quietly (`csa doctor` lists them).
DEFAULT_REVIEWERS = (
    ReviewerEntry("claude", "haiku", effort="medium"),
    ReviewerEntry("codex", "gpt-6-luna", account="primary", effort="medium"),
)


@dataclass
class RuntimeConfig:
    runtime: str
    primary: Path
    binary: str | None = None
    include_primary: bool = False
    failover: str = "on-limit"
    max_jobs_per_account: int = 1
    connectors: str = "account"
    edit_permission_mode: str = "auto"
    default_model: str | None = None
    cooldown_minutes: int = 60
    queue_minutes: int = 15  # how long a new job waits for a free slot before it ends as no_account
    # Worker proxy and the usage-limit hook, for every runtime (docs/configuration.md).
    proxy: str | None = None
    on_limit: str | None = None
    on_limit_timeout: int = 120  # seconds the hook may run before it counts as failed
    on_limit_retries: int = 3  # hook-driven resumes of one job on the same account
    on_limit_for_errors: bool = False  # also run on_limit when a connection, server or capacity error stops a job
    resume_cache_minutes: int = 60  # [antigravity]: Gemini prompt cache
    opus_resume_cache_minutes: int = 5  # [antigravity]: claude-opus-* prompt cache
    capacity_retries: int = 3
    capacity_retry_seconds: int = 30  # initial delay; doubles for each retry
    auto_continue_with_helpers: bool = True  # resume the same job in place when its turn ends but its helpers still run
    auto_continue_max_turns: int = 20  # most automatic continues for one job (0 = never; bounds the loop)
    windows_sandbox: str = "unelevated"  # [codex] only
    reasoning_summary: str = "detailed"  # [codex] only; off leaves the CLI default alone
    share_parent_mcp: bool = True  # [codex] and [antigravity]: give workers started from Claude Code its MCP servers
    # [antigravity] and [opencode]: the review gate for read and edit jobs (docs/configuration.md#review-gate).
    # `reviewers` ([[name.reviewers]]) wins; else the one-entry form `reviewer` ("agy", "claude", "codex"
    # or "off") with `reviewer_model` and `reviewer_account`; else the shared [review] list; else the defaults.
    reviewers: list[ReviewerEntry] | None = None
    reviewer: str = ""
    reviewer_model: str | None = None
    reviewer_account: str | None = None
    shared_reviewers: list[ReviewerEntry] | None = None  # [review] reviewers, filled in by load_config
    sandbox: bool = True  # run edit jobs with agy --sandbox
    # Limits. `plan` and the primary_* keys describe the primary account.
    plan: str | None = None
    primary_max_jobs: int | None = None
    primary_max_effort: str | None = None
    primary_models: list[str] | None = None
    primary_soft_model_limits: bool = False
    primary_name: str = "primary"  # what the primary account is called; it answers to "primary" in any case
    primary_aliases: list[str] = field(default_factory=list)
    max_jobs: int | None = None  # runtime-wide cap on running jobs
    usage_ceiling: float = 0.95  # accounts at or above this share of a usage window get no new jobs
    usage_ceiling_windows: tuple[str, ...] | None = None  # windows the ceiling counts; None counts every window
    when_full: str = "refuse"
    max_jobs_by_room: list[list[float | int]] = field(default_factory=list)
    pools: list[QuotaPool] = field(default_factory=list)
    web_search: str | None = None  # [codex] only; unset preserves Codex's default
    worker_context: bool = False
    network_access: bool = True  # [codex] only: network inside the sandbox for edit jobs (local test sockets too)
    accounts: list[Account] = field(default_factory=list)
    enabled: bool = True  # [opencode]: auto-discover unless explicitly disabled
    account_order: str = "usage"  # [claude] fresh workers only

    def review_chain(self) -> tuple[list[ReviewerEntry], bool]:
        """(reviewers in order, True when they are the built-in defaults). An empty list means off."""

        if self.reviewers is not None:
            return list(self.reviewers), False
        if self.reviewer == "off":
            return [], False
        if self.reviewer or self.reviewer_model or self.reviewer_account:
            kind = self.reviewer or LEGACY_DEFAULT_KIND.get(self.runtime, "claude")
            return [ReviewerEntry(kind, self.reviewer_model, self.reviewer_account)], False
        if self.shared_reviewers is not None:
            return list(self.shared_reviewers), False
        return list(DEFAULT_REVIEWERS), True

    def primary_account(self) -> Account:
        return Account(
            name=self.primary_name, home=self.primary, aliases=self.primary_aliases, is_primary=True, plan=self.plan, max_jobs=self.primary_max_jobs,
            max_effort=self.primary_max_effort, models=self.primary_models,
            soft_model_limits=self.primary_soft_model_limits,
        )

    def worker_accounts(self) -> list[Account]:
        """Accounts that unpinned jobs may use, in configuration order."""

        if self.runtime in OPT_IN_FAILOVER and self.failover == "off":
            return [self.primary_account()]
        accounts = [account for account in self.accounts if account.enabled and not account.explicit_only]
        if self.include_primary or not accounts:
            accounts.insert(0, self.primary_account())
        return accounts

    def pool_accounts(self) -> list[Account]:
        """Accounts that may run workers, pinned or not (doctor --live checks these)."""

        if self.runtime in OPT_IN_FAILOVER:
            return [self.primary_account(), *(account for account in self.accounts if account.enabled)]
        accounts = [account for account in self.accounts if account.enabled]
        if self.include_primary or any(account.is_primary for account in self.worker_accounts()):
            accounts.insert(0, self.primary_account())
        return accounts

    def listed_accounts(self) -> list[Account]:
        """Configured accounts, including disabled and explicit-only accounts, plus the active primary."""

        show_primary = self.runtime in OPT_IN_FAILOVER or any(account.is_primary for account in self.worker_accounts())
        return ([self.primary_account()] if show_primary else []) + self.accounts

    def find(self, name: str) -> Account | None:
        """The account with this name or alias."""

        if name in ("primary", self.primary_name, *self.primary_aliases):
            return self.primary_account()
        return next((account for account in self.accounts if name == account.name or name in account.aliases), None)


@dataclass
class ClaudeSandboxSettings:
    mode: str = "off"
    additional_dirs: list[Path] = field(default_factory=list)
    timeout_seconds: int = 120


@dataclass
class SandboxSettings:
    """`[sandbox]`: csa's OS sandbox for commands (Microsoft MXC on Windows; see docs/sandbox.md)."""

    enabled: bool | None = None  # None: on where this system supports it
    path: Path | None = None  # wxc-exec.exe to use instead of csa's own install
    claude: ClaudeSandboxSettings = field(default_factory=ClaudeSandboxSettings)


@dataclass
class Config:
    runtimes: dict[str, RuntimeConfig]
    job_retention_days: int = 7
    max_depth: int = 1
    max_jobs: int | None = None  # cap on running jobs across all runtimes
    sandbox: SandboxSettings = field(default_factory=SandboxSettings)
    reviewers: list[ReviewerEntry] | None = None  # [review] reviewers: the shared review chain
    model_rules: list[ModelRule] = field(default_factory=list)
    scratch_folder: Path | None = None  # [scratch] folder: where `csa scratch make` puts copies
    # Load-time warnings (M1): shared account homes warn here and on stderr in load_config
    # instead of raising, so repair commands (`csa accounts ...`) stay usable. Derived, not saved.
    warnings: list[str] = field(default_factory=list, compare=False)

    def runtime(self, name: str) -> RuntimeConfig:
        if name not in self.runtimes:
            raise ValueError(f"unknown runtime '{name}'. Known: {', '.join(RUNTIMES)}")
        return self.runtimes[name]


# A literal "$" is written "$$"; Windows also expands %NAME%, so "%" is written "%%" there.
_ESCAPED_RE = re.compile(r"(\$\$|%%)" if os.name == "nt" else r"(\$\$)")


def _path(value: Any, fallback: Path) -> Path:
    if isinstance(value, str) and value.strip():
        parts = _ESCAPED_RE.split(value)  # every second part is an escape
        return Path("".join(part[0] if index % 2 else os.path.expandvars(part)
                            for index, part in enumerate(parts))).expanduser()
    return fallback


def _path_text(path: Path) -> str:
    """The text `_path` reads back as exactly this folder, whatever variables the environment has."""

    text = str(path).replace("$", "$$")
    return text.replace("%", "%%") if os.name == "nt" else text


def _opt_int(value: Any, minimum: int = 1) -> int | None:
    return max(minimum, int(value)) if value is not None else None


def _opt_text(value: Any) -> str | None:
    """A config keyword (an effort or plan name): trimmed and lowercased."""
    return str(value).strip().lower() or None if value is not None else None


def _opt_trimmed(value: Any) -> str | None:
    """An opaque string (a model or account name): trimmed, case kept — account lookup is case-sensitive."""
    return str(value).strip() or None if value is not None else None


def _opt_command(value: Any, label: str) -> str | None:
    """A `proxy` or `on_limit` setting: trimmed text, or None when unset or empty."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    return value.strip() or None


def _checked_int(value: Any, label: str, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{label} must be an integer at least {minimum}")
    return value


def _opt_models(value: Any) -> list[str] | None:
    if value is None:
        return None
    items = [value] if isinstance(value, str) else list(value)
    return [str(item).strip() for item in items if str(item).strip()] or None


def _scratch_folder(value: Any) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"folder"}:
        raise ValueError("[scratch] takes only folder")
    folder = value.get("folder")
    if folder is None:
        return None
    if not isinstance(folder, str) or not folder.strip() or not (path := _path(folder, Path())).is_absolute():
        raise ValueError("[scratch] folder must be the full path of a folder")
    return path


def _model_rules(value: Any) -> list[ModelRule]:
    """[[model_rules]] tables. A typo must not leave a rule without effect, so everything is checked."""

    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("model_rules must be a list of tables ([[model_rules]])")
    rules = []
    for index, item in enumerate(value, 1):
        where = f"[[model_rules]] {index}"
        unknown = sorted(set(item) - {"models", "efforts", "default", "instead", "helpers"})
        if unknown:
            raise ValueError(f"{where}: unknown keys {', '.join(unknown)} (known: models, efforts, default, instead, helpers)")
        for key in ("models", "efforts"):
            if key in item and (not isinstance(item[key], list)
                                or not all(isinstance(entry, str) and entry.strip() for entry in item[key])):
                raise ValueError(f"{where}: {key} must be a list of names")
        models = [entry.strip() for entry in item.get("models", [])]
        if not models:
            raise ValueError(f"{where} needs models")
        efforts = [entry.strip().lower() for entry in item["efforts"]] if "efforts" in item else None
        default, instead = _opt_text(item.get("default")), item.get("instead")
        for effort in [*(efforts or []), *([default] if default else [])]:
            if effort not in REVIEW_EFFORTS:
                raise ValueError(f"{where}: no effort named '{effort}' (known: {', '.join(REVIEW_EFFORTS)})")
        if default and efforts is not None and default not in efforts:
            raise ValueError(f"{where}: default '{default}' isn't one of its efforts")
        if instead is not None and (not isinstance(instead, str) or not instead.strip()
                                    or any(ord(char) < 32 for char in instead)):
            raise ValueError(f"{where}: instead must be text on one line")
        helpers = item.get("helpers", True)
        if not isinstance(helpers, bool):
            raise ValueError(f"{where}: helpers must be true or false")
        rules.append(ModelRule(models, efforts, default, instead.strip() if instead else None, helpers))
    return rules


def _room_steps(name: str, value: Any) -> list[list[float | int]]:
    if value is None:
        return []
    if not isinstance(value, list) or not value:
        raise ValueError(f"[{name}] max_jobs_by_room needs descending [percent, jobs] steps")
    previous, previous_cap = 101.0, None
    steps = []
    for step in value:
        if (not isinstance(step, list) or len(step) != 2
                or type(step[0]) not in (int, float) or not 0 <= step[0] <= 100
                or type(step[1]) is not int or step[1] < 0
                or step[0] >= previous or (previous_cap is not None and step[1] > previous_cap)):
            raise ValueError(f"[{name}] max_jobs_by_room needs descending percentages and nonnegative job caps")
        steps.append(list(step))
        previous, previous_cap = step
    if steps[-1][0] != 0:
        raise ValueError(f"[{name}] max_jobs_by_room must end with a 0 percent step")
    return steps


def _quota_pools(name: str, value: Any) -> list[QuotaPool]:
    if not isinstance(value, list):
        raise ValueError(f"[{name}] pools must be an array of tables")
    pools = []
    names = set()
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not NAME_RE.fullmatch(item["name"]):
            raise ValueError(f"[{name}] pool entries need a simple name")
        pool_name = item["name"]
        if pool_name.casefold() in names:
            raise ValueError(f"[{name}] duplicate pool name '{pool_name}' (pool names must not collide under casefold)")
        names.add(pool_name.casefold())
        models = item.get("models")
        if not isinstance(models, list) or not models or any(not isinstance(m, str) or not m.strip() for m in models):
            raise ValueError(f"[{name}] pool '{pool_name}' needs a nonempty models glob list")
        fields = {}
        for key in ("per_account", "total", "weekly_jobs", "cooldown_minutes"):
            value = item.get(key)
            if value is not None:
                if type(value) is not int or value < 1:
                    raise ValueError(f"[{name}] pool '{pool_name}' {key} must be a positive integer")
                fields[key] = value
        pools.append(QuotaPool(pool_name, [m.strip() for m in models], **fields))
    return pools


def _spend_amount(label: str, key: str, value: Any) -> float:
    try:
        if type(value) not in (int, float) or not math.isfinite(float(value)) or value <= 0:
            raise ValueError
        return float(value)
    except (OverflowError, ValueError):
        raise ValueError(f"{label} {key} must be a positive finite number") from None


def _account_spend(runtime: str, account: str, item: dict[str, Any]) -> dict[str, Any]:
    """Validate spend settings before any account can be selected or run."""

    label = f"[{runtime}] account '{account}'"
    keys = ("spend_cap_usd", "spend_period", "spend_since", "spend_caps", "soft_spend_caps", "job_budget_usd")
    if runtime != "claude" and any(key in item for key in keys):
        raise ValueError(f"{label}: spend caps are supported for Claude accounts only")
    cap = item.get("spend_cap_usd")
    if cap is not None:
        cap = _spend_amount(label, "spend_cap_usd", cap)
    caps = []
    if "spend_caps" in item:
        if "spend_cap_usd" in item:
            raise ValueError(f"{label}: use spend_caps or spend_cap_usd, not both")
        values = item["spend_caps"]
        if not isinstance(values, list) or not values:
            raise ValueError(f"{label} spend_caps must be a nonempty array of amount_usd/window tables")
        for value in values:
            if not isinstance(value, dict) or set(value) != {"amount_usd", "window"}:
                raise ValueError(f"{label} spend_caps entries need amount_usd and window only")
            amount = _spend_amount(label, "spend_caps amount_usd", value["amount_usd"])
            window = value["window"]
            matched = re.fullmatch(r"([1-9][0-9]*)(h|d)", window) if isinstance(window, str) else None
            if not matched:
                raise ValueError(f"{label} spend_caps window must be a positive number of hours or days, for example '24h' or '7d'")
            if len(matched[1]) > 6 or int(matched[1]) * (24 if matched[2] == "d" else 1) > 36500 * 24:
                raise ValueError(f"{label} spend_caps window must be at most 36500 days")
            caps.append(SpendCap(amount, window))
    soft_caps = item.get("soft_spend_caps", False)
    if type(soft_caps) is not bool:
        raise ValueError(f"{label} soft_spend_caps must be true or false")
    period = item.get("spend_period", "month")
    if period not in SPEND_PERIODS:
        raise ValueError(f"{label} spend_period must be one of {SPEND_PERIODS}")
    since = item.get("spend_since")
    if since is not None:
        try:
            if not isinstance(since, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T.+)?", since):
                raise ValueError
            if "T" in since:
                parsed = datetime.fromisoformat(since.replace("Z", "+00:00"))
                if parsed.utcoffset() not in (None, timedelta(0)):
                    raise ValueError
            else:
                date.fromisoformat(since)
        except (TypeError, ValueError):
            raise ValueError(f"{label} spend_since must be an ISO UTC date or datetime (for example 2026-10-23 or 2026-10-23T12:00:00Z)") from None
    soft = item.get("openrouter_weekly_cap_usd")
    if soft is not None:
        if runtime != "claude":
            raise ValueError(f"{label}: openrouter_weekly_cap_usd is supported for Claude accounts only")
        soft = _spend_amount(label, "openrouter_weekly_cap_usd", soft)
    job = item.get("job_budget_usd")
    if job is not None:
        job = _spend_amount(label, "job_budget_usd", job)
    return {"spend_cap_usd": cap, "spend_period": period, "spend_since": since, "spend_caps": caps,
            "soft_spend_caps": soft_caps, "openrouter_weekly_cap_usd": soft, "job_budget_usd": job}


def _reviewer_entries(section: str, value: Any) -> list[ReviewerEntry]:
    """[[<section>.reviewers]] tables: provider (claude, antigravity or codex), optional model, account, timeout, effort."""

    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"[{section}] reviewers must be a list of tables ([[{section}.reviewers]])")
    entries = []
    for index, item in enumerate(value, 1):
        unknown = set(item) - {"provider", "model", "account", "timeout", "effort"}
        if unknown:
            raise ValueError(f"[{section}] reviewer {index}: unknown keys {sorted(unknown)}")
        provider = str(item.get("provider") or "").strip().lower()
        if provider not in REVIEW_PROVIDERS:
            raise ValueError(f"[{section}] reviewer {index}: provider must be claude, antigravity or codex"
                             + (" (OpenCode can't be a reviewer)" if provider == "opencode" else ""))
        timeout = item.get("timeout")
        if timeout is not None and (type(timeout) is not int or timeout < 10):
            raise ValueError(f"[{section}] reviewer {index}: timeout must be a whole number of seconds, at least 10")
        # Canonicalize the provider first ("agy" -> the antigravity kind), so the effort check
        # and the serializer (which writes "antigravity") agree on every entry that loads.
        kind = REVIEW_PROVIDERS[provider]
        effort = _opt_text(item.get("effort"))
        if effort is not None:
            if kind == "agy":
                raise ValueError(f"[{section}] reviewer {index}: antigravity reviewers take their level from the "
                                 "model ID (for example gemini-4-hydrogen-medium), not from effort")
            if effort not in REVIEW_EFFORTS:
                raise ValueError(f"[{section}] reviewer {index}: effort must be one of {', '.join(REVIEW_EFFORTS)}")
        entries.append(ReviewerEntry(kind, _opt_trimmed(item.get("model")),
                                     _opt_trimmed(item.get("account")), timeout, effort))
    return entries


def _aliases(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and NAME_RE.fullmatch(item) for item in value):
        raise ValueError(f"{where} must be a list of simple names")
    return list(value)


def _own_names(name: str, data: dict[str, Any]) -> dict[str, str]:
    """{every name and alias of a runtime's accounts: the account's own name}; one used twice is an error."""

    main = data.get("primary_name", "primary")
    if not isinstance(main, str) or not NAME_RE.fullmatch(main):
        raise ValueError(f"[{name}] primary_name must be a simple name")
    # "primary" stays the main login's, whatever it's called, so its older records are never orphaned.
    found = {"primary": main}
    listed = [(main, [other for other in (main, *_aliases(data.get("primary_aliases"), f"[{name}] primary_aliases"))
                      if other != "primary"])]
    for item in data.get("accounts", []) or []:
        own = str(item["name"])
        listed.append((own, [own, *_aliases(item.get("aliases"), f"[{name}] account '{own}' aliases")]))
    for own, names in listed:
        for each in names:
            if each in found:
                raise ValueError(f"[{name}] '{each}' is used twice, by account '{found[each]}' and by account '{own}'; "
                                 "a name or alias can belong to one account only")
            found[each] = own
    return found


def read_aliases(path: Path) -> dict[str, dict[str, str]]:
    """{runtime: {other name: own name}} from a config file. Raises like load_config, without its warnings."""

    data = _read_toml(path)
    return {name: {other: own for other, own in _own_names(name, data[name]).items() if other != own}
            for name in RUNTIMES if isinstance(data.get(name), dict)}


def _account_home(runtime: str, name: str, others: list[str]) -> Path:
    """Where an account without `home` lives: under its name, or still under the one it had before."""

    root = homes_dir() / runtime
    return next((root / each for each in (name, *others) if (root / each).is_dir()), root / name)


def _runtime_from(name: str, data: dict[str, Any]) -> RuntimeConfig:
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError(f"[{name}] enabled must be true or false")
    if name == "opencode" and data.get("accounts"):
        raise ValueError("[opencode] uses your own OpenCode profile; extra accounts are not supported yet")
    accounts: list[Account] = []
    for item in data.get("accounts", []) or []:
        if not isinstance(item, dict) or not NAME_RE.match(str(item.get("name", ""))):
            raise ValueError(f"[{name}] account entries need a simple name")
        account_name = str(item["name"])
        if account_name == "primary":
            raise ValueError("'primary' is reserved for the main setup")
        others = _aliases(item.get("aliases"), f"[{name}] account '{account_name}' aliases")
        explicit_only = item.get("explicit_only", False)
        if not isinstance(explicit_only, bool):
            raise ValueError(f"[{name}] account '{account_name}' explicit_only must be true or false")
        kind = _opt_trimmed(item.get("kind"))
        if kind is not None and kind not in ACCOUNT_KINDS:
            raise ValueError(f"[{name}] account '{account_name}' kind must be one of {ACCOUNT_KINDS}")
        proxy = _opt_command(item.get("proxy"), f"[{name}] account '{account_name}' proxy")
        on_limit = _opt_command(item.get("on_limit"), f"[{name}] account '{account_name}' on_limit")
        on_limit_timeout = item.get("on_limit_timeout")
        if on_limit_timeout is not None:
            on_limit_timeout = _checked_int(on_limit_timeout, f"[{name}] account '{account_name}' on_limit_timeout", 1)
        on_limit_retries = item.get("on_limit_retries")
        if on_limit_retries is not None:
            on_limit_retries = _checked_int(on_limit_retries, f"[{name}] account '{account_name}' on_limit_retries", 0)
        accounts.append(
            Account(
                name=account_name,
                home=_path(item.get("home"), _account_home(name, account_name, others)),
                aliases=others,
                enabled=_flag(item.get("enabled", True), f"[{name}] account '{account_name}' enabled"),
                fallback=_flag(item.get("fallback", False), f"[{name}] account '{account_name}' fallback"),
                plan=_opt_text(item.get("plan")),
                max_jobs=_opt_int(item.get("max_jobs")),
                max_effort=_opt_text(item.get("max_effort")),
                models=_opt_models(item.get("models")),
                soft_model_limits=_flag(item.get("soft_model_limits", False),
                                        f"[{name}] account '{account_name}' soft_model_limits"),
                explicit_only=explicit_only,
                kind=kind,
                label=_opt_trimmed(item.get("label")),
                section=_opt_trimmed(item.get("section")),
                proxy=proxy,
                on_limit=on_limit,
                on_limit_timeout=on_limit_timeout,
                on_limit_retries=on_limit_retries,
                **_account_spend(name, account_name, item),
            )
        )
    _own_names(name, data)
    opt_in = name in OPT_IN_FAILOVER
    account_order = data.get("account_order", "usage") if name == "claude" else "usage"
    if account_order not in ("usage", "first_reset"):
        raise ValueError("[claude] account_order must be usage or first_reset")
    # On by default everywhere; for Antigravity, "off" keeps unpinned jobs on the primary account.
    failover = str(data.get("failover", "off" if name == "opencode" else "on-limit"))
    if failover not in FAILOVER_MODES:
        raise ValueError(f"[{name}] failover must be one of {FAILOVER_MODES}")
    connectors = str(data.get("connectors", "account"))
    if connectors not in ("account", "off"):
        raise ValueError(f"[{name}] connectors must be 'account' or 'off'")
    windows_sandbox = str(data.get("windows_sandbox", "unelevated"))
    if windows_sandbox not in WINDOWS_SANDBOX_MODES:
        raise ValueError(f"[{name}] windows_sandbox must be one of {WINDOWS_SANDBOX_MODES}")
    reasoning_summary = data.get("reasoning_summary", "detailed")
    if reasoning_summary not in REASONING_SUMMARY_MODES or ("reasoning_summary" in data and name != "codex"):
        raise ValueError(f"[{name}] reasoning_summary must be under [codex] and one of {REASONING_SUMMARY_MODES}")
    when_full = str(data.get("when_full", "refuse"))
    if when_full not in WHEN_FULL_MODES:
        raise ValueError(f"[{name}] when_full must be one of {WHEN_FULL_MODES}")
    reviewer = str(data.get("reviewer") or "")
    if reviewer and reviewer not in REVIEWERS:
        raise ValueError(f"[{name}] reviewer must be one of {REVIEWERS}")
    reviewers = None
    if "reviewers" in data:
        if name not in GATED_RUNTIMES:
            raise ValueError(f"[{name}] has no review gate; reviewers belong under [review], [antigravity] or [opencode]")
        if any(key in data for key in ("reviewer", "reviewer_model", "reviewer_account")):
            raise ValueError(f"[{name}] sets both reviewers and reviewer/reviewer_model/reviewer_account; keep one")
        reviewers = _reviewer_entries(name, data["reviewers"])
    web_search = data.get("web_search")
    if web_search is not None and (name != "codex" or web_search not in WEB_SEARCH_MODES):
        raise ValueError(f"[{name}] web_search must be under [codex] and one of {WEB_SEARCH_MODES}")
    if "worker_context" in data and name not in ("codex", "antigravity"):
        raise ValueError("worker_context belongs under [codex] or [antigravity]")
    worker_context = _flag(data.get("worker_context", False), f"[{name}] worker_context")
    network_access = data.get("network_access", True)
    if not isinstance(network_access, bool) or ("network_access" in data and name != "codex"):
        raise ValueError(f"[{name}] network_access must be true or false, under [codex] only")
    ceiling = float(data.get("usage_ceiling", 0.95))
    if not 0 < ceiling <= 1:
        raise ValueError(f"[{name}] usage_ceiling must be above 0 and at most 1")
    ceiling_windows = data.get("usage_ceiling_windows")
    if ceiling_windows is not None:
        if (not isinstance(ceiling_windows, list) or not ceiling_windows
                or any(not isinstance(item, str) or not item.strip() for item in ceiling_windows)):
            raise ValueError(f"[{name}] usage_ceiling_windows must be a non-empty list of window names")
        ceiling_windows = tuple(item.strip() for item in ceiling_windows)
    capacity_retries = data.get("capacity_retries", 3)
    capacity_retry_seconds = data.get("capacity_retry_seconds", 30)
    for key, value, minimum in (("capacity_retries", capacity_retries, 0),
                                ("capacity_retry_seconds", capacity_retry_seconds, 1)):
        if type(value) is not int or value < minimum:
            raise ValueError(f"[{name}] {key} must be an integer at least {minimum}")
    queue_minutes = _checked_int(data.get("queue_minutes", 15), f"[{name}] queue_minutes", 1)
    auto_continue_max_turns = data.get("auto_continue_max_turns", 20)
    if type(auto_continue_max_turns) is not int or auto_continue_max_turns < 0:
        raise ValueError(f"[{name}] auto_continue_max_turns must be an integer at least 0")
    proxy = _opt_command(data.get("proxy"), f"[{name}] proxy")
    on_limit = _opt_command(data.get("on_limit"), f"[{name}] on_limit")
    on_limit_timeout = _checked_int(data.get("on_limit_timeout", 120), f"[{name}] on_limit_timeout", 1)
    on_limit_retries = _checked_int(data.get("on_limit_retries", 3), f"[{name}] on_limit_retries", 0)
    on_limit_for_errors = _flag(data.get("on_limit_for_errors", False), f"[{name}] on_limit_for_errors")
    return RuntimeConfig(
        runtime=name,
        enabled=enabled,
        primary=_path(data.get("primary"), default_primary(name)),
        binary=data.get("binary") or None,
        # These runtimes rotate through the primary account too, unless told otherwise.
        include_primary=_flag(data.get("include_primary", opt_in), f"[{name}] include_primary"),
        failover=failover,
        account_order=account_order,
        max_jobs_per_account=max(1, int(data.get("max_jobs_per_account", 1))),
        connectors=connectors,
        edit_permission_mode=str(data.get("edit_permission_mode", "accept-edits" if name == "antigravity" else "auto")),
        default_model=data.get("default_model") or None,
        cooldown_minutes=max(1, int(data.get("cooldown_minutes", 60))),
        queue_minutes=queue_minutes,
        proxy=proxy,
        on_limit=on_limit,
        on_limit_timeout=on_limit_timeout,
        on_limit_retries=on_limit_retries,
        on_limit_for_errors=on_limit_for_errors,
        resume_cache_minutes=max(0, int(data.get("resume_cache_minutes", 60))) if name == "antigravity" else 60,
        opus_resume_cache_minutes=max(0, int(data.get("opus_resume_cache_minutes", 5))) if name == "antigravity" else 5,
        capacity_retries=capacity_retries,
        capacity_retry_seconds=capacity_retry_seconds,
        auto_continue_with_helpers=_flag(data.get("auto_continue_with_helpers", True),
                                         f"[{name}] auto_continue_with_helpers"),
        auto_continue_max_turns=auto_continue_max_turns,
        windows_sandbox=windows_sandbox,
        reasoning_summary=reasoning_summary,
        share_parent_mcp=_flag(data.get("share_parent_mcp", True), f"[{name}] share_parent_mcp"),
        reviewers=reviewers,
        reviewer=reviewer,
        reviewer_model=str(data.get("reviewer_model") or "").strip() or None,
        reviewer_account=str(data.get("reviewer_account") or "").strip() or None,
        sandbox=_flag(data.get("sandbox", True), f"[{name}] sandbox"),
        plan=_opt_text(data.get("plan")),
        primary_max_jobs=_opt_int(data.get("primary_max_jobs")),
        primary_max_effort=_opt_text(data.get("primary_max_effort")),
        primary_models=_opt_models(data.get("primary_models")),
        primary_soft_model_limits=_flag(data.get("primary_soft_model_limits", False), f"[{name}] primary_soft_model_limits"),
        primary_name=data.get("primary_name", "primary"),
        primary_aliases=[other for other in _aliases(data.get("primary_aliases"), f"[{name}] primary_aliases")
                         if other != "primary"],
        max_jobs=_opt_int(data.get("max_jobs")),
        usage_ceiling=ceiling,
        usage_ceiling_windows=ceiling_windows,
        when_full=when_full,
        max_jobs_by_room=_room_steps(name, data.get("max_jobs_by_room")),
        pools=_quota_pools(name, data.get("pools", [])),
        web_search=web_search,
        worker_context=worker_context,
        network_access=network_access,
        accounts=accounts,
    )


def _sandbox_from(data: Any) -> SandboxSettings:
    if data is None:
        return SandboxSettings()
    if not isinstance(data, dict):
        raise ValueError("[sandbox] must be a table")
    unknown = sorted(set(data) - {"enabled", "path", "claude"})
    if unknown:
        raise ValueError(f"[sandbox] has unknown keys: {', '.join(unknown)} (known: enabled, path, claude)")
    enabled = data.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        raise ValueError("[sandbox] enabled must be true or false")
    path = data.get("path")
    resolved_path: Path | None = None
    if path is not None:
        if not isinstance(path, str) or not path.strip() or "\0" in path:
            raise ValueError("[sandbox] path must be the full path of wxc-exec.exe")
        resolved_path = _path(path, Path())
        if not resolved_path.is_absolute():
            raise ValueError("[sandbox] path must be the full path of wxc-exec.exe")
    claude = data.get("claude", {})
    if not isinstance(claude, dict) or set(claude) - {"mode", "additional_dirs", "timeout_seconds"}:
        raise ValueError("[sandbox.claude] accepts mode, additional_dirs and timeout_seconds")
    mode = claude.get("mode", "off")
    if mode not in ("off", "powershell", "block-bash"):
        raise ValueError('[sandbox.claude] mode must be "off", "powershell" or "block-bash"')
    directories = claude.get("additional_dirs", [])
    if not isinstance(directories, list) or not all(isinstance(p, str) and p and "\0" not in p and Path(p).is_absolute()
                                                  for p in directories):
        raise ValueError("[sandbox.claude] additional_dirs must be a list of absolute paths")
    timeout = claude.get("timeout_seconds", 120)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 86400:
        raise ValueError("[sandbox.claude] timeout_seconds must be an integer from 1 to 86400")
    return SandboxSettings(enabled=enabled, path=resolved_path,
                           claude=ClaudeSandboxSettings(mode, [Path(p) for p in directories], timeout))


def _check_account_homes(runtimes: dict[str, RuntimeConfig], explicit_primaries: set[str]) -> list[str]:
    """Warnings for a folder serving two runtimes: not as two primaries, not as an extra account
    on a primary folder (its own runtime's included), and not as extra accounts under two runtimes.
    They'd share a settings manifest and synced files while using separate locks. Folders are
    compared resolved (case-normalized on Windows), so a junction or symlink alias in
    hand-edited TOML can't slip past. Two primaries collide only when both are written in the
    config (`explicit_primaries`): the built-in defaults are distinct folders by construction,
    and env-derived primaries are the environment's own business.

    M1: at load time these are warnings, not errors — raising here bricked every command,
    including `csa accounts` (list/remove), the repair path. Registration (`setup.register_account`)
    still refuses new collisions."""

    def key(folder: Path) -> str:
        return os.path.normcase(str(Path(folder).resolve()))

    warnings: list[str] = []
    seen: list[tuple[str, str, str]] = []  # (runtime, account name or "primary", resolved key)
    for name in RUNTIMES:
        primary = runtimes[name].primary
        for other_name, other_label, other_key in seen:
            if other_label == "primary" and other_name in explicit_primaries and name in explicit_primaries \
                    and other_key == key(primary):
                warnings.append(f"[{name}] primary {primary} is also used as the primary folder of "
                                f"[{other_name}]; one folder can't be the primary setup of two runtimes")
        seen.append((name, "primary", key(primary)))
    for name in RUNTIMES:
        for account in runtimes[name].accounts:
            for other_name, other_label, other_key in seen:
                if other_key != key(account.home):
                    continue
                if other_label == "primary":
                    warnings.append(f"[{name}] account '{account.name}' home {account.home} is also used by "
                                    f"the [{other_name}] primary folder; an extra account needs its own folder")
                elif other_name != name:
                    warnings.append(f"[{name}] account '{account.name}' home {account.home} is also used by "
                                    f"[{other_name}] account '{other_label}'; "
                                    "one folder can't be registered under two runtimes")
            seen.append((name, account.name, key(account.home)))
    return warnings


def _read_toml(path: Path) -> dict[str, Any]:
    # PowerShell 5.1 and some editors save UTF-8 with a byte order mark, which TOML doesn't allow.
    return tomllib.loads(path.read_bytes().removeprefix(b"\xef\xbb\xbf").decode("utf-8"))


def load_config(path: Path | None = None) -> Config:
    path = path or config_path()
    data = _read_toml(path) if path.exists() else {}
    runtimes = {name: _runtime_from(name, data.get(name, {}) or {}) for name in RUNTIMES}
    explicit_primaries = {name for name in RUNTIMES
                          if isinstance(data.get(name), dict) and "primary" in data[name]}
    warnings = _check_account_homes(runtimes, explicit_primaries)
    for warning in warnings:
        print(f"csa: warning: {warning}", file=sys.stderr)
    review = data.get("review", {}) or {}
    if not isinstance(review, dict) or set(review) - {"reviewers"}:
        raise ValueError("[review] takes only reviewers ([[review.reviewers]])")
    shared = _reviewer_entries("review", review["reviewers"]) if "reviewers" in review else None
    for name in GATED_RUNTIMES:
        runtimes[name].shared_reviewers = shared
    return Config(
        runtimes=runtimes,
        job_retention_days=max(1, int(data.get("job_retention_days", 7))),
        max_depth=max(0, int(data.get("max_depth", 1))),
        max_jobs=_opt_int(data.get("max_jobs")),
        sandbox=_sandbox_from(data.get("sandbox")),
        reviewers=shared,
        model_rules=_model_rules(data.get("model_rules")),
        scratch_folder=_scratch_folder(data.get("scratch")),
        warnings=warnings,
    )


def _flag(value: Any, where: str) -> bool:
    """A TOML boolean. bool("false") is True, so a quoted value would silently mean the opposite."""

    if not isinstance(value, bool):
        raise ValueError(f"{where} must be true or false (without quotes)")
    return value


def _toml_string(text: str) -> str:
    """A TOML basic string. json.dumps won't do: it escapes characters above U+FFFF as
    surrogate pairs and leaves U+007F raw, and TOML rejects both."""

    escaped = []
    for char in text:
        if char in '"\\':
            escaped.append("\\" + char)
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            escaped.append(f"\\u{ord(char):04X}")
        else:
            escaped.append(char)
    return '"' + "".join(escaped) + '"'


def _toml_strings(items: Any) -> str:
    return "[" + ", ".join(_toml_string(str(item)) for item in items) + "]"


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return _toml_string(str(value))


def _reviewer_lines(section: str, entries: list[ReviewerEntry]) -> list[str]:
    lines: list[str] = []
    for entry in entries:
        lines += ["", f"[[{section}.reviewers]]", f"provider = {_toml_value(entry.provider)}"]
        for key, value in (("model", entry.model), ("account", entry.account), ("timeout", entry.timeout),
                           ("effort", entry.effort)):
            if value is not None:
                lines.append(f"{key} = {_toml_value(value)}")
    return lines


def dump_config(config: Config) -> str:
    """Serialize the config back to TOML (only the keys this tool understands)."""

    lines = [
        "# CLI Subagents configuration. See docs/configuration.md.",
        f"job_retention_days = {config.job_retention_days}",
        f"max_depth = {config.max_depth}",
    ]
    if config.max_jobs:
        lines.append(f"max_jobs = {config.max_jobs}")
    if config.sandbox.enabled is not None or config.sandbox.path:
        lines += ["", "[sandbox]"]
        if config.sandbox.enabled is not None:
            lines.append(f"enabled = {_toml_value(config.sandbox.enabled)}")
        if config.sandbox.path:
            lines.append(f"path = {_toml_value(_path_text(config.sandbox.path))}")
    claude = config.sandbox.claude
    if claude != ClaudeSandboxSettings():
        lines += ["", "[sandbox.claude]", f"mode = {_toml_value(claude.mode)}",
                  f"additional_dirs = {_toml_strings(claude.additional_dirs)}",
                  f"timeout_seconds = {claude.timeout_seconds}"]
    if config.reviewers is not None:
        lines += ["", "[review]"] + (["reviewers = []"] if not config.reviewers else [])
        lines += _reviewer_lines("review", config.reviewers)
    for name in RUNTIMES:
        runtime = config.runtimes[name]
        lines += [
            "",
            f"[{name}]",
            f"primary = {_toml_value(_path_text(runtime.primary))}",
            f"include_primary = {_toml_value(runtime.include_primary)}",
            f"failover = {_toml_value(runtime.failover)}",
            f"max_jobs_per_account = {runtime.max_jobs_per_account}",
            f"connectors = {_toml_value(runtime.connectors)}",
            f"edit_permission_mode = {_toml_value(runtime.edit_permission_mode)}",
            f"cooldown_minutes = {runtime.cooldown_minutes}",
            f"capacity_retries = {runtime.capacity_retries}",
            f"capacity_retry_seconds = {runtime.capacity_retry_seconds}",
        ]
        if name == "claude" and runtime.account_order != "usage":
            lines.append(f"account_order = {_toml_value(runtime.account_order)}")
        if runtime.queue_minutes != 15:
            lines.append(f"queue_minutes = {runtime.queue_minutes}")
        if runtime.proxy:
            lines.append(f"proxy = {_toml_value(runtime.proxy)}")
        if runtime.on_limit:
            lines.append(f"on_limit = {_toml_value(runtime.on_limit)}")
        if runtime.on_limit_timeout != 120:
            lines.append(f"on_limit_timeout = {runtime.on_limit_timeout}")
        if runtime.on_limit_retries != 3:
            lines.append(f"on_limit_retries = {runtime.on_limit_retries}")
        if runtime.on_limit_for_errors:
            lines.append("on_limit_for_errors = true")
        if not runtime.auto_continue_with_helpers:
            lines.append("auto_continue_with_helpers = false")
        if runtime.auto_continue_max_turns != 20:
            lines.append(f"auto_continue_max_turns = {runtime.auto_continue_max_turns}")
        if runtime.binary:
            lines.append(f"binary = {_toml_value(runtime.binary)}")
        if not runtime.enabled:
            lines.append("enabled = false")
        if runtime.default_model:
            lines.append(f"default_model = {_toml_value(runtime.default_model)}")
        if name == "codex" and runtime.windows_sandbox != "unelevated":
            lines.append(f"windows_sandbox = {_toml_value(runtime.windows_sandbox)}")
        if name == "codex" and runtime.reasoning_summary != "detailed":
            lines.append(f"reasoning_summary = {_toml_value(runtime.reasoning_summary)}")
        if name in ("codex", "antigravity", "opencode") and not runtime.share_parent_mcp:
            lines.append("share_parent_mcp = false")
        if name in GATED_RUNTIMES:
            if runtime.reviewers == []:
                lines.append("reviewers = []")
            elif runtime.reviewers is None:
                for key, value in (("reviewer", runtime.reviewer), ("reviewer_model", runtime.reviewer_model),
                                   ("reviewer_account", runtime.reviewer_account)):
                    if value:
                        lines.append(f"{key} = {_toml_value(value)}")
        if name == "antigravity":
            lines += [f"resume_cache_minutes = {runtime.resume_cache_minutes}",
                      f"opus_resume_cache_minutes = {runtime.opus_resume_cache_minutes}"]
            if not runtime.sandbox:
                lines.append("sandbox = false")
        for key, value in (
            ("plan", runtime.plan), ("primary_max_jobs", runtime.primary_max_jobs),
            ("primary_max_effort", runtime.primary_max_effort), ("max_jobs", runtime.max_jobs),
        ):
            if value is not None:
                lines.append(f"{key} = {_toml_value(value)}")
        if runtime.primary_models:
            lines.append(f"primary_models = {_toml_strings(runtime.primary_models)}")
        if runtime.primary_name != "primary":
            lines.append(f"primary_name = {_toml_value(runtime.primary_name)}")
        if runtime.primary_aliases:
            lines.append(f"primary_aliases = {_toml_strings(runtime.primary_aliases)}")
        if runtime.primary_soft_model_limits:
            lines.append("primary_soft_model_limits = true")
        if runtime.usage_ceiling != 0.95:
            lines.append(f"usage_ceiling = {runtime.usage_ceiling}")
        if runtime.usage_ceiling_windows:
            lines.append(f"usage_ceiling_windows = {_toml_strings(runtime.usage_ceiling_windows)}")
        if runtime.when_full != "refuse":
            lines.append(f"when_full = {_toml_value(runtime.when_full)}")
        if runtime.max_jobs_by_room:
            lines.append(f"max_jobs_by_room = {json.dumps(runtime.max_jobs_by_room)}")
        if name == "codex" and runtime.web_search is not None:
            lines.append(f"web_search = {_toml_value(runtime.web_search)}")
        if name in ("codex", "antigravity") and runtime.worker_context:
            lines.append("worker_context = true")
        if name == "codex" and not runtime.network_access:
            lines.append("network_access = false")
        lines += _reviewer_lines(name, runtime.reviewers or [])
        for pool in runtime.pools:
            lines += ["", f"[[{name}.pools]]", f"name = {_toml_value(pool.name)}", f"models = {_toml_strings(pool.models)}"]
            for key in ("per_account", "total", "weekly_jobs", "cooldown_minutes"):
                value = getattr(pool, key)
                if value is not None:
                    lines.append(f"{key} = {value}")
        for account in runtime.accounts:
            lines += [
                "",
                f"[[{name}.accounts]]",
                f"name = {_toml_value(account.name)}",
                f"home = {_toml_value(_path_text(account.home))}",
                f"enabled = {_toml_value(account.enabled)}",
            ]
            if account.aliases:
                lines.append(f"aliases = {_toml_strings(account.aliases)}")
            if account.fallback:
                lines.append("fallback = true")
            if account.explicit_only:
                lines.append("explicit_only = true")
            for key in ("kind", "label", "section"):
                if getattr(account, key) is not None:
                    lines.append(f"{key} = {_toml_value(getattr(account, key))}")
            if account.spend_cap_usd is not None:
                lines.append(f"spend_cap_usd = {_toml_value(account.spend_cap_usd)}")
            if account.spend_period != "month":
                lines.append(f"spend_period = {_toml_value(account.spend_period)}")
            if account.spend_since is not None:
                lines.append(f"spend_since = {_toml_value(account.spend_since)}")
            if account.spend_caps:
                entries = ", ".join(
                    f"{{ amount_usd = {_toml_value(cap.amount_usd)}, window = {_toml_value(cap.window)} }}"
                    for cap in account.spend_caps
                )
                lines.append(f"spend_caps = [{entries}]")
            if account.soft_spend_caps:
                lines.append("soft_spend_caps = true")
            if account.openrouter_weekly_cap_usd is not None:
                lines.append(f"openrouter_weekly_cap_usd = {_toml_value(account.openrouter_weekly_cap_usd)}")
            if account.job_budget_usd is not None:
                lines.append(f"job_budget_usd = {_toml_value(account.job_budget_usd)}")
            if account.proxy is not None:
                lines.append(f"proxy = {_toml_value(account.proxy)}")
            if account.on_limit is not None:
                lines.append(f"on_limit = {_toml_value(account.on_limit)}")
            if account.on_limit_timeout is not None:
                lines.append(f"on_limit_timeout = {account.on_limit_timeout}")
            if account.on_limit_retries is not None:
                lines.append(f"on_limit_retries = {account.on_limit_retries}")
            for key, value in (("plan", account.plan), ("max_jobs", account.max_jobs), ("max_effort", account.max_effort)):
                if value is not None:
                    lines.append(f"{key} = {_toml_value(value)}")
            if account.models:
                lines.append(f"models = {_toml_strings(account.models)}")
            if account.soft_model_limits:
                lines.append("soft_model_limits = true")
    if config.scratch_folder is not None:
        lines += ["", "[scratch]", f"folder = {_toml_value(_path_text(config.scratch_folder))}"]
    for rule in config.model_rules:
        lines += ["", "[[model_rules]]", f"models = {_toml_strings(rule.models)}"]
        if rule.efforts is not None:
            lines.append(f"efforts = {_toml_strings(rule.efforts)}")
        for key, value in (("default", rule.default), ("instead", rule.instead)):
            if value is not None:
                lines.append(f"{key} = {_toml_value(value)}")
        if not rule.helpers:
            lines.append("helpers = false")
    return "\n".join(lines) + "\n"


# save_config keeps the file it replaces as config.toml.<YYYYMMDD-HHMMSS-micro>.bak beside it.
CONFIG_BACKUPS = 5
BACKUP_STAMP_RE = re.compile(r"\d{8}-\d{6}-\d{6}")


@contextlib.contextmanager
def config_lock(path: Path | None = None) -> Iterator[None]:
    """Serialize load-mutate-save transactions on config.toml across concurrent csa commands."""

    target = path or config_path()
    lock_path = state_dir() / "config.lock" if path is None else target.with_name(f".{target.name}.lock")
    with file_lock(lock_path, timeout=30):
        yield


def save_config(config: Config, path: Path | None = None) -> None:
    """Write the config from the settings csa knows, after backing up the file it replaces.

    The rewrite drops comments and keys csa doesn't know; the backup keeps them. A save
    that doesn't change the file needs no backup. If the backup fails, the file is left alone.
    """

    target = path or config_path()
    text = dump_config(config)
    try:
        current = target.read_bytes()
    except FileNotFoundError:
        current = None
    if current is not None and current != text.encode("utf-8"):
        _backup_config(target, current)
    write_text(target, text)


def _backup_config(target: Path, data: bytes) -> None:
    """Save `data` as a timestamped backup beside `target` and keep the newest CONFIG_BACKUPS."""

    now = datetime.now()
    backup = target.with_name(f"{target.name}.{now:%Y%m%d-%H%M%S-%f}.bak")
    while backup.exists():  # a coarse clock: two saves in the same tick
        now += timedelta(microseconds=1)
        backup = target.with_name(f"{target.name}.{now:%Y%m%d-%H%M%S-%f}.bak")
    write_private(backup, data)
    prefix = target.name + "."
    backups = sorted(item for item in target.parent.iterdir()
                     if item.name.startswith(prefix) and item.name.endswith(".bak")
                     and BACKUP_STAMP_RE.fullmatch(item.name[len(prefix):-len(".bak")]))
    for old in backups[:-CONFIG_BACKUPS]:
        try:
            old.unlink()
        except OSError:
            pass  # an old backup that can't be removed now goes on a later save
