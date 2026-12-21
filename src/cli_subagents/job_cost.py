"""Read-only per-job token accounting for the status panel."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from cli_subagents.config import RuntimeConfig, account_kind
from cli_subagents.follow import decode
from cli_subagents.identity import clean, rollout_settings
from cli_subagents.runtimes.base import EFFORT_SUFFIX_RE


@dataclass(frozen=True)
class Rate:
    """USD per million text tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float | None = None


# Standard text rates checked 2026-12-06 (gpt-6.3-astra 2026-12-12, Opus and
# Sonnet 5.6 2026-12-21). Use the short-context rates when a provider has
# per-request price tiers. The CLI's totals omit request lengths.
# https://developers.openai.com/api/docs/pricing
OPENAI = {
    "gpt-6.3-astra": Rate(8, 40, 0.4, 10),
    "gpt-6.2-astra": Rate(8, 40, 0.4, 10),
    "gpt-6.2-sol": Rate(2, 10, 0.1, 2.5),
    "gpt-6.1-sol": Rate(2, 10, 0.1, 2.5),
    "gpt-6.1-terra": Rate(1, 5, 0.05, 1.25),
    "gpt-6-astra": Rate(10, 50, 1, 12.5),
    "gpt-6-sol": Rate(2, 10, 0.2, 2.5),
    "gpt-6-luna": Rate(0.10, 0.50, 0.01, 0.125),
    "gpt-5.6-sol": Rate(5, 30, 0.5, 6.25),
    "gpt-5.6-terra": Rate(2, 12, 0.2, 2.5),
    "gpt-5.6-luna": Rate(0.20, 1.20, 0.02, 0.25),
    "gpt-5.5": Rate(5, 30, 0.5),
    "gpt-5.4": Rate(2.5, 15, 0.25),
    "gpt-5.4-mini": Rate(0.75, 4.5, 0.075),
    "gpt-5.3-codex": Rate(1.75, 14, 0.175),
    "gpt-5.2-codex": Rate(1.75, 14, 0.175),
}
# https://platform.claude.com/docs/en/about-claude/pricing
ANTHROPIC = {
    "claude-fable-5-2": Rate(8, 40, 0.20, 10),
    "claude-fable-5-1": Rate(10, 50, 0.25, 12.5),
    "claude-fable-5": Rate(10, 50, 1, 12.5),
    "claude-opus-5-6": Rate(4, 20, 0.20, 5),
    "claude-opus-5-5": Rate(4, 20, 0.20, 5),
    "claude-opus-5": Rate(5, 25, 0.5, 6.25),
    "claude-opus-4-8": Rate(5, 25, 0.5, 6.25),
    "claude-opus-4-7": Rate(5, 25, 0.5, 6.25),
    "claude-opus-4-6": Rate(5, 25, 0.5, 6.25),
    "claude-sonnet-5-6": Rate(2, 10, 0.10, 2.5),
    "claude-sonnet-5-5": Rate(2, 10, 0.10, 2.5),
    "claude-sonnet-5": Rate(2, 10, 0.20, 2.5),
    "claude-sonnet-4-6": Rate(3, 15, 0.30, 3.75),
    "claude-haiku-5-5": Rate(0.10, 0.50, 0.01, 0.125),
    "claude-haiku-4-5": Rate(1, 5, 0.10, 1.25),
}
# https://ai.google.dev/gemini-api/docs/pricing
GOOGLE = {
    "gemini-4-neon": Rate(3, 15, 0.15),
    "gemini-4-hydrogen": Rate(1.5, 7.5, 0.075),
    "gemini-4-argon": Rate(4, 20, 0.20),
}
# OpenRouter's standard DeepInfra route is the configured first choice.
# https://openrouter.ai/deepseek/deepseek-v4.1-flash-1017
OPENROUTER = {"deepseek-v4.1-flash-1017": Rate(0.098, 0.294, 0.00294)}
API_RATES = {**OPENAI, **ANTHROPIC, **GOOGLE}

TOKEN_KEYS = ("input", "output", "cache_read", "cache_write")
CLAUDE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
CLAUDE_MODEL_KEYS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
AGY_KEYS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
CODEX_KEYS = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_input_tokens")
COST_EVENTS = {
    "claude": (b'"init"', b'"result"'),
    "codex": (b'"thread.started"', b'"turn.completed"'),
    "antigravity": (b'"init"', b'"result"'),
    "opencode": (b'"step_finish"',),
}
Tokens = dict[str, int | None]


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _tokens(usage: Any, keys: tuple[str, ...]) -> Tokens:
    return {key: _count(_object(usage).get(field)) for key, field in zip(TOKEN_KEYS, keys)}


def _money(value: Any) -> float | None:
    if type(value) in (float, int) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def _model_id(value: str | None) -> str:
    name = (clean(value) or "").lower()
    namespace, sep, model = name.partition("/")
    if sep and namespace in ("anthropic", "google", "openai", "deepseek"):
        name = model
    if name.startswith("gemini-"):
        name = EFFORT_SUFFIX_RE.sub("", name)
    return re.sub(r"-(?:\d{8}|\d{4}-\d{2}-\d{2})$", "", name)


def _price(rate: Rate | None, tokens: Tokens) -> float | None:
    if rate is None:
        return None
    # Where the provider has no distinct write rate, a write costs regular input.
    return (
        (tokens["input"] or 0) * rate.input
        + (tokens["output"] or 0) * rate.output
        + (tokens["cache_read"] or 0) * rate.cache_read
        + (tokens["cache_write"] or 0) * (rate.cache_write or rate.input)
    ) / 1_000_000


def event_rows(path: Path, runtime: str, *, activity: bool = False) -> Iterator[tuple[int, dict]]:
    """Stream job events once. Finished jobs only need model and accounting records."""

    needles = COST_EVENTS.get(runtime, ())
    offset = 0
    try:
        with path.open("rb") as stream:
            for raw in stream:
                if activity or any(needle in raw for needle in needles):
                    event = decode(raw)
                    if event is not None:
                        yield offset, event
                offset += len(raw)
    except OSError:
        return


def _agy_result(event: dict) -> tuple[str | None, Tokens]:
    result = _object(event.get("result"))
    session = result.get("conversation_id") or event.get("conversation_id")
    return clean(session), _tokens(result.get("usage"), AGY_KEYS)


def _previous_agy_usage(parent: Any, session: str) -> Tokens | None:
    from cli_subagents import jobs

    seen = set()
    while isinstance(parent, str) and parent not in seen:
        seen.add(parent)
        try:
            folder = jobs.job_dir(parent)
        except ValueError:
            break
        prior = None
        for _, event in event_rows(folder / "events.jsonl", "antigravity"):
            if event.get("event") == "result":
                previous_session, counts = _agy_result(event)
                if previous_session == session and any(value is not None for value in counts.values()):
                    prior = counts
        if prior is not None:
            return prior
        parent = (jobs.load_status(folder, repair=False) or {}).get("continues")
    return None


def _snapshot_tokens(value: Any) -> Tokens | None:
    # Exactly the four token keys: a missing key would silently zero that
    # counter on restore instead of taking the recount fallback.
    if not isinstance(value, dict) or set(value) != set(TOKEN_KEYS):
        return None
    checked = {}
    for key in TOKEN_KEYS:
        count = value.get(key)
        if count is not None and (type(count) is not int or count < 0):
            return None
        checked[key] = count
    return checked


def _checked_snapshot(state: Any) -> dict[str, Any] | None:
    if not isinstance(state, dict) or not {"t", "kind", "usd", "model", "thread", "cu", "agy", "seen"} <= set(state):
        return None
    tokens = _snapshot_tokens(state.get("t"))
    pending = state.get("cu")
    pending = None if pending is None else _snapshot_tokens(pending)
    if tokens is None or (state.get("cu") is not None and pending is None):
        return None
    usd = state.get("usd")
    if type(usd) not in (int, float) or not math.isfinite(usd) or usd < 0:
        return None
    if state.get("kind") not in (None, "api_estimate", "billed", "none"):
        return None  # the only kinds JobCost._add/finish can hold
    if any(state.get(key) is not None and not isinstance(state.get(key), str) for key in ("model", "thread")):
        return None
    agy = state.get("agy")
    if not isinstance(agy, dict) or any(not isinstance(session, str) for session in agy):
        return None
    checked_agy = {}
    for session, counts in agy.items():
        parsed = _snapshot_tokens(counts)
        if parsed is None:
            return None
        checked_agy[session] = parsed
    seen = state.get("seen")
    if not isinstance(seen, list) or any(not isinstance(step, str) for step in seen):
        return None
    return {"t": tokens, "kind": state.get("kind"), "usd": float(usd), "model": state.get("model"),
            "thread": state.get("thread"), "cu": pending, "agy": checked_agy, "seen": list(seen)}


def valid_cost_snapshot(state: Any) -> bool:
    return _checked_snapshot(state) is not None


class JobCost:
    def __init__(self, runtime: str, account: str | None, model: str | None,
                 status: dict, spec: dict, config: RuntimeConfig | None):
        self.runtime, self.account, self.model, self.config = runtime, account, model, config
        self.tokens: Tokens = dict.fromkeys(TOKEN_KEYS)
        self.kind: str | None = None
        self.usd = 0.0
        self.thread = None
        self.codex_usage: Tokens | None = None
        self.agy_usage: dict[str, Tokens] = {}
        self.seen_steps: set[str] = set()
        self.continues, self.resume_session = status.get("continues"), spec.get("resume_session")
        self.claude_accounts = {
            entry["session_id"]: entry.get("account") for entry in status.get("attempts") or ()
            if isinstance(entry, dict) and isinstance(entry.get("session_id"), str)
        }

    def snapshot(self) -> dict[str, Any]:
        """JSON-safe copy of the mutable observe() state.

        Taken before finish(): a pending Codex turn stays pending in the
        snapshot, so the copy that displays it flushes it for display while
        the next restored copy still flushes it exactly once for real.
        """

        return {
            "t": dict(self.tokens),
            "kind": self.kind,
            "usd": self.usd,
            "model": self.model,
            "thread": self.thread,
            "cu": dict(self.codex_usage) if self.codex_usage is not None else None,
            "agy": {session: dict(counts) for session, counts in self.agy_usage.items()},
            # Uncapped on purpose: dropping ids could re-count a repeated
            # step_finish after a long gap, costing exactness for cursor size.
            "seen": sorted(self.seen_steps),
        }

    def restore(self, state: Any) -> bool:
        """Adopt a snapshot() state; False (state untouched) for anything malformed."""

        checked = _checked_snapshot(state)
        if checked is None:
            return False
        self.tokens, self.kind, self.usd = checked["t"], checked["kind"], checked["usd"]
        if checked["model"] is not None:
            self.model = checked["model"]  # None means no init ever won: keep the caller's model
        self.thread, self.codex_usage = checked["thread"], checked["cu"]
        self.agy_usage, self.seen_steps = checked["agy"], set(checked["seen"])
        return True

    def _add(self, tokens: Tokens, usd: float | None, kind: str = "api_estimate") -> None:
        if all(value is None for value in tokens.values()):
            return
        for key, count in tokens.items():
            if count is not None:
                self.tokens[key] = (self.tokens[key] or 0) + count
        # A partial total or a mixture of billed and estimated dollars has no
        # single meaning in the panel contract.
        if usd is None or self.kind not in (None, kind):
            self.kind = "none"
        else:
            self.kind = kind
            self.usd += usd

    def _claude_result(self, event: dict) -> None:
        session = event.get("session_id")
        account = self.claude_accounts.get(session, self.account) if isinstance(session, str) else self.account
        configured = self.config.find(account or "primary") if self.config else None
        # API-key and OpenRouter accounts are billed per token; a subscription's dollars are an estimate.
        billing = account_kind(configured) if configured else "subscription"
        tokens = _tokens(event.get("usage"), CLAUDE_KEYS)
        breakdown = _object(event.get("modelUsage"))
        rates = OPENROUTER if billing == "openrouter" else ANTHROPIC
        models = [_model_id(name) for name in breakdown] or [_model_id(self.model)]
        if event.get("subtype") == "error_during_execution" and not any(tokens.values()) and not breakdown:
            return
        if billing != "openrouter" and all(model in rates for model in models):
            recorded = _money(event.get("total_cost_usd"))
            if recorded is not None and any(value is not None for value in tokens.values()):
                self._add(tokens, recorded, "billed" if billing == "api" else "api_estimate")
                return
        kind = "api_estimate" if billing == "subscription" else "billed"
        if len(models) == 1 and any(value is not None for value in tokens.values()):
            self._add(tokens, _price(rates.get(models[0]), tokens), kind)
        else:
            for model, detail in breakdown.items():
                counts = _tokens(detail, CLAUDE_MODEL_KEYS)
                self._add(counts, _price(rates.get(_model_id(model)), counts), kind)
            if not breakdown:
                self._add(tokens, None)

    def _codex_turns(self) -> None:
        if self.codex_usage is None:
            return
        from cli_subagents.runtimes.codex import find_rollout  # codex's adapter is heavy: only Codex jobs need it

        tokens = self.codex_usage
        self.codex_usage = None
        model = self.model
        account = self.config.find(self.account or "primary") if self.config else None
        if not model and account and self.thread:
            try:
                path = find_rollout(account.home, self.thread)
                settings = rollout_settings(path) if path else None
                model = settings[0] if settings else None
            except OSError:
                pass
        self._add(tokens, _price(OPENAI.get(_model_id(model)), tokens))

    def observe(self, event: dict) -> None:
        kind = event.get("type")
        if self.runtime == "claude":
            if kind == "system" and event.get("subtype") == "init":
                self.model = clean(event.get("model")) or self.model
            elif kind == "result":
                self._claude_result(event)
        elif self.runtime == "codex":
            if kind == "thread.started":
                self._codex_turns()
                self.thread = clean(event.get("thread_id"))
            elif kind == "turn.completed":
                tokens = _tokens(event.get("usage"), CODEX_KEYS)
                if tokens["input"] is not None:
                    tokens["input"] = max(0, tokens["input"] - (tokens["cache_read"] or 0)
                                          - (tokens["cache_write"] or 0))
                self.codex_usage = tokens
        elif self.runtime == "antigravity":
            if event.get("event") == "init":
                self.model = clean(_object(event.get("init")).get("model")) or self.model
            elif event.get("event") == "result":
                session, tokens = _agy_result(event)
                if not any(value is not None for value in tokens.values()):
                    return
                prior = self.agy_usage.get(session) if session else None
                if prior is None and session and self.continues and self.resume_session in (None, session):
                    prior = _previous_agy_usage(self.continues, session)
                if session:
                    self.agy_usage[session] = tokens
                if prior is None and session and self.resume_session == session:
                    self.kind = "none"  # the inherited tokens could not be separated from this job
                    return
                if prior is not None:
                    tokens = {key: (max(0, value - prior[key]) if prior[key] is not None else None)
                              if value is not None else None for key, value in tokens.items()}
                self._add(tokens, _price(API_RATES.get(_model_id(self.model)), tokens))
        elif self.runtime == "opencode" and kind == "step_finish":
            part = _object(event.get("part"))
            step_id = clean(part.get("id"))
            if step_id and step_id in self.seen_steps:
                return
            if step_id:
                self.seen_steps.add(step_id)
            usage = _object(part.get("tokens"))
            cache = _object(usage.get("cache"))
            tokens = _tokens({**usage, "read": cache.get("read"), "write": cache.get("write")},
                             ("input", "output", "read", "write"))
            self._add(tokens, None)

    def finish(self) -> dict[str, Any]:
        self._codex_turns()
        kind = self.kind or "none"
        return {"usd": self.usd if kind != "none" else None, "kind": kind, "tokens": self.tokens}
