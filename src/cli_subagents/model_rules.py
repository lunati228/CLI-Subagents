"""The user's rules for which model runs at which effort (`[[model_rules]]` in config.toml).

Two kinds of limits must not be mixed up. What an account offers (its plan preset, and `models` and
`max_effort` unless the account sets `soft_model_limits`) stays hard: no words of the user change it.
What the user prefers is a rule: a start that breaks one is refused with the right way to start, and
`override_model=<the user's words>` lets it through. Without rules nothing here changes a start.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
import re
from typing import TypeGuard

from cli_subagents import plans
from cli_subagents.config import Account, ModelRule, RuntimeConfig

ANY = "*"
# Claude Code aliases that don't say which model runs.
VAGUE = {"claude": {"default", "best"}}


class ModelRuleError(ValueError):
    """A start was refused because its model and effort don't fit the user's rules."""


def _plain(name: str) -> str:
    return re.sub(r"\[[^\]]*\]$", "", name.strip().lower())  # "opus[1m]" is opus


def _word_in(word: str, name: str) -> bool:
    return bool(re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", name))


def rule_for(rules: Sequence[ModelRule], runtime: str, model: str) -> ModelRule | None:
    """The rule for a model: the first that names it, then one that names its family, then "*"."""

    name = _plain(model)
    names = {name, plans.EFFORT_SUFFIX_RE.sub("", name)} if runtime == "antigravity" else {name}
    patterns = [(rule, _plain(pattern)) for rule in rules for pattern in rule.models]
    for rule, pattern in patterns:
        if pattern == ANY:
            continue
        # A plain word stands for the family: "opus" covers the alias and every ID with that word.
        if any(fnmatchcase(item, pattern) for item in names) or (pattern.isalpha() and _word_in(pattern, name)):
            return rule
    if runtime == "claude" and name.isalpha():
        # The other way round: the alias "opus" falls under a rule written for one Opus ID.
        for rule, pattern in patterns:
            if _word_in(name, pattern):
                return rule
    return next((rule for rule, pattern in patterns if pattern == ANY), None)


def _known(model: str | None, runtime: str) -> TypeGuard[str]:
    return model is not None and bool(model) and _plain(model) not in VAGUE.get(runtime, ())


def _hidden_effort(runtime: str, model: str) -> bool:
    """agy takes no effort for some models, and their ID doesn't say one either."""

    if runtime != "antigravity" or plans.effort_suffix(model):
        return False
    from cli_subagents.runtimes.antigravity import takes_effort

    return not takes_effort(model)


def _effective(runtime: str, model: str, effort: str | None) -> str | None:
    """The effort a start really runs at; None when nothing says it."""

    if runtime == "antigravity" and (own := plans.effort_suffix(model)):
        return plans.effort_suffix(plans.replace_effort_suffix(model, effort)) or own
    if _hidden_effort(runtime, model):
        return None
    return effort.strip().lower() if effort else None


def fill(rules: Sequence[ModelRule], runtime: RuntimeConfig, candidates: Sequence[Account],
         model: str | None, effort: str | None) -> tuple[str | None, str | None]:
    """The model and effort of a start, with what can only mean one thing filled in.

    The model: the only one of the only account that can take the job, else `default_model`.
    The effort: the rule's `default`, or its only effort.
    """

    only = candidates[0] if len(candidates) == 1 else None
    if not rules and not (only and only.soft_model_limits):
        return model, effort
    if not model:
        offered = plans.account_limits(runtime, only).models if only else None
        model, effort = plans.normalize_model(
            runtime.runtime, offered[0] if offered and len(offered) == 1 else runtime.default_model, effort)
    if not effort and _known(model, runtime.runtime):
        rule = rule_for(rules, runtime.runtime, model)
        effort = rule.default_effort if rule else None
    return model, effort


def _listed(items: Iterable[str]) -> str:
    items = list(items)
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} or {items[-1]}"


def _ways(rule: ModelRule, runtime: str, model: str) -> str:
    """How to start this model within its rule."""

    if runtime == "antigravity" and plans.effort_suffix(model):
        named = [plans.replace_effort_suffix(model, effort) for effort in rule.efforts or ()
                 if effort in plans.REWRITABLE_EFFORTS]
        if named:
            return f"model {_listed(named)}"
    return f"effort {_listed(rule.efforts or ())}"


def problem(rules: Sequence[ModelRule], runtime: str, model: str | None, effort: str | None, *,
            helper: bool = False) -> str | None:
    """What is wrong with this model and effort and what to use instead, or None when they fit.

    `helper`: a job csa started asks, which may not start the models of a rule with `helpers = false`.
    """

    if not rules:
        return None
    if not _known(model, runtime):
        return ("Name the model and its effort: your user's model rules decide which pairs run, and this start "
                f"{f'says only {model}' if model else 'names no model'}.")
    rule = rule_for(rules, runtime, model)
    if helper and rule is not None and not rule.helpers:
        # Not rule.instead: it may well name another model that is kept from helpers.
        return (f"Your user's model rules don't let a job that csa started start {model} itself. Start another model, do the "
                f"work yourself, or report that it needs {model}, so that the session that started you can run it.")
    if rule is None or rule.efforts is None:
        return None
    instead = f" Or use {rule.instead}." if rule.instead else ""
    if not rule.efforts:
        return (f"Your user's model rules keep {model} for starts they ask for themselves. "
                f"Use {rule.instead or 'another model'}.")
    actual = _effective(runtime, model, effort)
    if _hidden_effort(runtime, model):
        return f"{model} runs at an effort of its own, which your user's model rules can't check. Use another model.{instead}"
    if actual is None:
        return f"Name the effort: your user's model rules run {model} with {_ways(rule, runtime, model)}.{instead}"
    if actual in rule.efforts:
        return None
    return (f"Your user's model rules don't run {model} at {actual}. "
            f"Use {_ways(rule, runtime, model)}.{instead}")


def _offered(runtime: RuntimeConfig, candidates: Sequence[Account], model: str, effort: str | None) -> bool:
    """Whether some account could run exactly this once the user's own rules are lifted."""

    for account in candidates:
        limits = plans.account_limits(runtime, account, lifted=True)
        if plans.model_allowed(runtime, limits, model) and plans.cap_effort(effort, limits) == effort:
            return True
    return not candidates


def check(rules: Sequence[ModelRule], runtime: RuntimeConfig, candidates: Sequence[Account],
          model: str | None, effort: str | None, override_model: str | None, *, helper: bool = False) -> str | None:
    """Refuse a start that breaks a rule. With an override_model: the note that says what it let through."""

    found = problem(rules, runtime.runtime, model, effort, helper=helper)
    if found is None:
        return None
    if not _known(model, runtime.runtime):
        raise ModelRuleError(f"{found} No override replaces that.")
    actual = _effective(runtime.runtime, model, effort)
    if actual is None and not _hidden_effort(runtime.runtime, model):
        rule = rule_for(rules, runtime.runtime, model)
        if rule and rule.efforts:
            pair = problem(rules, runtime.runtime, model, effort) if helper else found
            if override_model or found == pair:
                raise ModelRuleError(f"{pair} No override replaces that.")
    if override_model:
        return f"{model} at {actual or 'its own effort'} is outside the user's model rules; override_model let it through"
    if _offered(runtime, candidates, model, actual):
        found += (" Only if the user asked for exactly this model and effort, start again with "
                  "override_model=<their words> (flag --override-model).")
    else:
        found += " No override lifts this: no account here offers that pair."
    raise ModelRuleError(found)


def lowered_problem(rules: Sequence[ModelRule], runtime: str, model: str | None, wanted: str | None,
                    capped: str | None, source: str | None) -> str | None:
    """Why an account can't take the job: its effort cap turns an allowed pair into a refused one."""

    if not rules or not model or not wanted or capped == wanted or problem(rules, runtime, model, capped) is None:
        return None
    return (f"This account runs {model} at {capped} at most ({source}), and your user's model rules "
            f"don't allow that. Use another account or model. Only if the user asked for {model} at {capped}, start "
            "again with override_model=<their words> (flag --override-model).")
