"""Plan presets and the effective limits of one account.

A preset is a recommended default. It applies only when the user sets `plan = "..."`
on an account (or on the runtime, for the primary account). Without a plan nothing
new is capped. Explicit keys (`max_jobs`, `max_effort`, `models`) always win over a preset.

Vendors publish usage windows, not concurrency numbers. Where a preset's job count is
our estimate and not a published figure, docs/research/limits.md says so.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re

from cli_subagents.config import Account, RuntimeConfig
from cli_subagents.fsutil import read_json, same_path

EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class Preset:
    max_jobs: int
    max_effort: str | None = None  # highest reasoning effort the plan offers; None = no cap
    models: tuple[str, ...] | None = None  # models the plan offers; None = no list


PRESETS: dict[str, dict[str, Preset]] = {
    "codex": {
        "free": Preset(1, max_effort="high"),
        "go": Preset(1, max_effort="high"),
        "plus": Preset(4),
        "pro": Preset(8),
        "business": Preset(6),
        "enterprise": Preset(8),
    },
    "claude": {
        "free": Preset(1, max_effort="medium"),
        "pro": Preset(2),
        "max-5x": Preset(4),
        "max-20x": Preset(8),
        "team": Preset(3),
        "enterprise": Preset(6),
    },
    "antigravity": {
        "free": Preset(1),
        "pro": Preset(2),
        "ultra": Preset(4),
    },
}

ALIASES = {
    "max": "max-5x", "max5": "max-5x", "max5x": "max-5x", "max-5": "max-5x",
    "max20": "max-20x", "max20x": "max-20x", "max-20": "max-20x",
    "chatgpt-plus": "plus", "chatgpt-pro": "pro", "chatgpt-free": "free",
    "ai-pro": "pro", "ai-ultra": "ultra", "google-ai-pro": "pro", "google-ai-ultra": "ultra",
}


def normalize_plan(plan: str | None) -> str | None:
    if not plan:
        return None
    key = str(plan).strip().lower().replace(" ", "-").replace("_", "-")
    return ALIASES.get(key, key) or None


def preset_for(runtime: str, plan: str | None) -> Preset | None:
    return PRESETS.get(runtime, {}).get(normalize_plan(plan) or "")


@dataclass
class Limits:
    """What one account may do, and where each number comes from."""

    max_jobs: int
    max_jobs_source: str
    max_effort: str | None = None
    max_effort_source: str | None = None
    models: list[str] | None = None
    models_source: str | None = None
    soft: bool = False  # the user's own models and max_effort, which an override passes

    def describe(self) -> dict[str, object]:
        data: dict[str, object] = {"max_jobs": self.max_jobs, "max_jobs_from": self.max_jobs_source}
        if self.max_effort:
            data.update(max_effort=self.max_effort, max_effort_from=self.max_effort_source)
        if self.models:
            data.update(models=self.models, models_from=self.models_source)
        if self.soft:
            data["soft_model_limits"] = True
        return data


CLAUDE_TIERS = (("max_20x", "max-20x"), ("max_5x", "max-5x"), ("enterprise", "enterprise"), ("team", "team"), ("pro", "pro"))


def _claude_oauth_account(path: Path) -> dict[str, object]:
    try:
        state = read_json(path)
    except OSError:
        return {}
    account = state.get("oauthAccount") if isinstance(state, dict) else None
    return account if isinstance(account, dict) else {}


def _seat_id(account: object, organization: object) -> str | None:
    if not isinstance(account, str) or not account.strip():
        return None
    org = organization.strip().lower() if isinstance(organization, str) else ""
    # One person can hold seats in several organizations (a Team seat and a personal Pro plan);
    # each has its own quota, so a seat is the account and the organization together.
    return f"{account.strip().lower()}|{org}"


def claude_account_id(home: Path, *, default_location: bool) -> str | None:
    """Local sign-in metadata for one Claude home: account and organization, for comparison only."""

    paths = [home / ".claude.json"]
    if default_location:
        paths.insert(0, Path.home() / ".claude.json")
    for path in paths:
        account = _claude_oauth_account(path)
        seat = _seat_id(account.get("accountUuid"), account.get("organizationUuid"))
        if seat:
            return seat
    return None


def claude_caller_id() -> str | None:
    """The seat of the Claude Code session that runs csa, from the variables Claude Code sets.

    The Claude desktop app signs its sessions in itself and passes the account and organization
    in these variables; its sign-in is not in ~/.claude.json, which holds the CLI seat's own login.
    """

    return _seat_id(os.environ.get("CLAUDE_CODE_ACCOUNT_UUID"), os.environ.get("CLAUDE_CODE_ORGANIZATION_UUID"))


def claude_account_label(home: Path, *, default_location: bool) -> str:
    """Email and organization name of a Claude home's login, for messages to the user."""

    paths = [home / ".claude.json"]
    if default_location:
        paths.insert(0, Path.home() / ".claude.json")
    for path in paths:
        account = _claude_oauth_account(path)
        email = account.get("emailAddress")
        if isinstance(email, str) and email.strip():
            org = account.get("organizationName")
            return f"{email.strip()} ({org.strip()})" if isinstance(org, str) and org.strip() else email.strip()
    return "an unknown account"


def _claude_plan_from_token(value: object) -> str | None:
    """Known Claude plan named by a token, or None for an unknown value (e.g. `default_raven`)."""

    if not isinstance(value, str) or not value.strip():
        return None
    normalized = normalize_plan(value)
    if normalized in PRESETS["claude"]:
        return normalized
    lowered = value.strip().lower()
    for needle, plan in CLAUDE_TIERS:
        if re.search(rf"(^|[_\-]){needle}($|[_\-])", lowered):
            return plan
    return None


def _claude_org_marker_plan(account: dict[str, object]) -> str | None:
    """Team/enterprise from organization markers, which describe the current seat."""

    for key in ("organizationType", "seatTier"):
        value = account.get(key)
        if isinstance(value, str):
            lowered = value.strip().lower()
            for marker in ("enterprise", "team"):
                if re.search(rf"(^|[_\-]){marker}($|[_\-])", lowered):
                    return marker
    return None


def detect_claude_plan(home: Path) -> str | None:
    """A Claude account's plan from its non-secret login metadata in `.claude.json`.

    Priority: organization markers (`organizationType`/`seatTier` for team/enterprise),
    then a known `subscriptionType`, then `organizationRateLimitTier` before
    `userRateLimitTier`. The tier fields can go stale when a login changes seat
    (a personal max tier left behind after moving to a Team seat), so current-seat
    markers win and unknown values are ignored. For the default folder the sibling
    `~/.claude.json` comes first (ACCT-30, as in runtimes/claude._state_files).
    """

    home = Path(home).expanduser()
    candidates = [home / ".claude.json"]
    if same_path(home, Path.home() / ".claude"):
        candidates.insert(0, Path.home() / ".claude.json")
    for path in candidates:
        account = _claude_oauth_account(path)
        # subscriptionType/markers normally live in oauthAccount; accept a top-level spelling too.
        try:
            state = read_json(path)
        except OSError:
            state = {}
        if isinstance(state, dict):
            account = dict(account)
            for key in ("organizationType", "seatTier", "subscriptionType"):
                if account.get(key) is None and isinstance(state.get(key), str):
                    account[key] = state[key]
        plan = _claude_org_marker_plan(account)
        if plan:
            return plan
        plan = _claude_plan_from_token(account.get("subscriptionType"))
        if plan:
            return plan
        for key in ("organizationRateLimitTier", "userRateLimitTier"):
            tier = account.get(key)
            if isinstance(tier, str):
                for needle, tier_plan in CLAUDE_TIERS:
                    if re.search(rf"(^|_){needle}($|_)", tier.lower()):
                        return tier_plan
    return None


def effective_plan(runtime: RuntimeConfig, account: Account) -> tuple[str | None, bool]:
    """(plan name, auto-detected). `plan = "auto"` asks for detection (Claude only)."""

    plan = normalize_plan(account.plan)
    if plan == "auto":
        return (detect_claude_plan(account.home) if runtime.runtime == "claude" else None), True
    return plan, False


# Parts of a model ID that don't tell one model from another.
_COMMON_WORDS = {"claude", "gpt", "gemini", "opencode", "free", "latest", "preview",
                 "minimal", "low", "medium", "high", "xhigh", "max"}


# "cap", "limit" and "quota" aren't here: csa has job caps and usage limits too.
_MONEY_RE = re.compile(r"\b(?:spend|spending|spent|costs?|money|budget|dollars?|usd|euros?|eur)\b|\$(?![a-z_{(])|€", re.IGNORECASE)
MONEY_WORDS = ('which must name the money: spend, spending, cost, money, budget, or an amount such as $5 '
               '("cap" or "limit" alone can mean the number of jobs)')


def words_name_money(words: str | None) -> bool:
    """Whether the user's words are about money. Words that ask for more jobs must not pass a spend cap."""

    return bool(words and _MONEY_RE.search(words))


def words_name(words: str | None, model: str | None, effort: str | None = None) -> bool:
    """Whether the user's words name this model, and the effort when one is given.

    Words that ask for more jobs must not pass a rule about models: "start 8 opus agents" says nothing about max.
    """

    if not words or not model:
        return False
    said, name = words.lower(), re.sub(r"\[[^\]]*\]$", "", model.strip().lower())

    def has(word: str) -> bool:
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", said))

    parts = [word for word in re.findall(r"[a-z]{3,}", name) if word not in _COMMON_WORDS]
    return (has(name) or any(has(word) for word in parts)) and (not effort or has(effort.strip().lower()))


def account_limits(runtime: RuntimeConfig, account: Account, *, lifted: bool = False) -> Limits:
    """`lifted`: the start carries the user's words, which pass an account's own `models` and `max_effort`
    when it says they are the user's rules (`soft_model_limits`), and never what its plan offers."""

    plan, auto = effective_plan(runtime, account)
    preset = preset_for(runtime.runtime, plan)
    label = f"plan preset {plan}" + (" (auto-detected)" if auto else "")
    if account.max_jobs:
        jobs, jobs_source = account.max_jobs, "max_jobs"
    elif preset:
        jobs, jobs_source = preset.max_jobs, label
    else:
        jobs, jobs_source = runtime.max_jobs_per_account, "max_jobs_per_account"
    limits = Limits(jobs, jobs_source, soft=account.soft_model_limits)
    own = not (lifted and account.soft_model_limits)
    if account.max_effort and own:
        limits.max_effort, limits.max_effort_source = account.max_effort, "max_effort"
    elif preset and preset.max_effort:
        limits.max_effort, limits.max_effort_source = preset.max_effort, label
        if account.max_effort and cap_effort(account.max_effort, limits) != account.max_effort:
            # The user set a higher cap than the preset's: lifting their rule must not lower it.
            limits.max_effort, limits.max_effort_source = account.max_effort, "max_effort"
    if account.models and own:
        limits.models, limits.models_source = list(account.models), "models"
    elif preset and preset.models:
        limits.models, limits.models_source = list(preset.models), label
    return limits


def account_cap(runtime: RuntimeConfig, account: Account) -> int:
    return account_limits(runtime, account).max_jobs


EFFORT_SUFFIX_RE = re.compile(r"-(minimal|low|medium|high|xhigh|max)$")


def effort_suffix(model: str | None) -> str | None:
    """The effort encoded at the end of an Antigravity model id (`gemini-…-high`), if any."""

    match = EFFORT_SUFFIX_RE.search(model or "")
    return match.group(1) if match else None


# Only these suffix levels are known to exist as model ids; rewriting to minimal/xhigh
# could name a model that does not exist, so those caps refuse suffixed models instead.
REWRITABLE_EFFORTS = ("low", "medium", "high")


def replace_effort_suffix(model: str | None, effort: str | None) -> str | None:
    """Rewrite an Antigravity model id's effort suffix; unchanged without a suffix or effort.

    Only rewrites to a plausible level (`REWRITABLE_EFFORTS`); anything else is left
    alone so callers can refuse instead of inventing a model id.
    """

    if not model or effort not in REWRITABLE_EFFORTS:
        return model
    match = EFFORT_SUFFIX_RE.search(model)
    return f"{model[:match.start()]}-{effort}" if match else model


def suffix_cap_problem(model: str | None, capped: str | None) -> bool:
    """True when a suffixed model's fixed effort exceeds the cap and cannot be rewritten."""

    suffix = effort_suffix(model)
    if not suffix or capped not in EFFORTS:
        return False
    return EFFORTS.index(suffix) > EFFORTS.index(capped) and capped not in REWRITABLE_EFFORTS


def normalize_model(runtime: str, model: str | None, effort: str | None = None) -> tuple[str | None, str | None]:
    """Normalize runtime-specific model spellings (e.g. OpenCode's `provider/model#variant`).

    Antigravity model ids carry their effort as a suffix (`gemini-…-high`); surface it as the
    effort (an explicit effort argument still wins) so account effort caps can apply (ACCT-6).
    """

    if runtime == "antigravity":
        raw = (model or "").strip()
        if not raw:
            return None, (effort.strip() if isinstance(effort, str) and effort.strip() else effort)
        eff = effort.strip() if isinstance(effort, str) and effort.strip() else None
        return raw, (eff or effort_suffix(raw))
    if runtime != "opencode":
        return model, effort
    raw = (model or "").strip()
    if not raw:
        return None, (effort.strip() if isinstance(effort, str) and effort.strip() else effort)
    base, mark, variant = raw.partition("#")
    if mark and not variant.strip():
        return raw, (effort.strip() if isinstance(effort, str) and effort.strip() else effort)
    base = base.strip() or None
    parsed_variant = variant.strip() or None if mark else None
    eff = effort.strip() if isinstance(effort, str) and effort.strip() else None
    return base, (eff or parsed_variant)


def model_allowed(runtime: RuntimeConfig, limits: Limits, model: str | None) -> bool:
    """A job without a model gets the runtime's default model; unknown means allowed."""

    if not limits.models:
        return True
    chosen, _ = normalize_model(runtime.runtime, model or runtime.default_model)
    if not chosen:
        return True
    allowed = {
        (normalize_model(runtime.runtime, item)[0] or item).strip().lower()
        for item in limits.models
    }
    return chosen.strip().lower() in allowed


def cap_effort(effort: str | None, limits: Limits) -> str | None:
    """The effort lowered to the account's cap; unchanged when it is within it or unknown."""

    if not effort or not limits.max_effort:
        return effort
    if effort in EFFORTS and limits.max_effort in EFFORTS and EFFORTS.index(effort) > EFFORTS.index(limits.max_effort):
        return limits.max_effort
    return effort
