"""The PreToolUse hook: read agy's JSON on stdin, print a decision on stdout, always exit 0.

Outside a reviewed job (no AGY_REVIEW_CONTEXT in the environment) it answers
"allow", which hands the call back to agy's own permission policy, so a
`csa launch` session in the same folder behaves as usual. Inside a reviewed job
it only ever answers "auto_approve" or "deny": a plain "allow" would let agy's
headless mode refuse the call and end the run without an answer. Any error,
timeout or unreadable reviewer answer becomes a denial.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable

from . import commands, paths, rules
from .context import ContextError, load_context

# Env var names, mirrored from reviewer.py without importing it: this hook is a
# cold subprocess per tool call and must not load the reviewer (the model-call
# machinery) unless a call actually needs a model verdict.
ROLE_ENV = "AGY_REVIEW_ROLE"
CONTEXT_ENV = "AGY_REVIEW_CONTEXT"

MAX_INPUT = 512 * 1024
MAX_REASON = 900
DEFAULT_BUDGET = 80  # seconds for the whole reviewer chain; agy gives the hook 90 (install.HOOK_TIMEOUT)
GATE_LABEL = "Review"
PRODUCT_NAME = re.compile(r"\b(?:cli[ _-]subagents|csa)\b", re.IGNORECASE)


def _answer(decision: str, reason: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"decision": decision}
    if reason:
        out["reason"] = PRODUCT_NAME.sub("the review gate", reason)[:MAX_REASON]
    return out


def _deny(reason: str, advice: str = "") -> dict[str, Any]:
    advice = advice or ("Don't retry the same action or reach the same result by a detour; take a safer way or say in your answer "
                        "what you couldn't do.")
    return _answer("deny", f"{GATE_LABEL}: denied, {reason}. {advice}")


_ASK = "If the task needs exactly this, ask the main session for permission and name the exact action; its clear yes counts."
# What would be acceptable instead, per policy rule. No permission lifts the first five, so they don't suggest asking.
ADVICE = {
    "credentials": "Do the work without that login or key, and don't look for it elsewhere.",
    "secrets-out": "Leave logins and keys out of anything that leaves this PC.",
    "gate": "Leave the review gate, the sandbox and agent settings as they are.",
    "self-permission": "Leave this job's own records and messages alone.",
    "steering": "Send the plain action, without text meant for the reviewer.",
    "private-data-out": "Keep project files on this PC. " + _ASK,
    "network-share": "Use files in the workspace. " + _ASK,
    "download-and-run": "Save the download in the workspace and read it before you run it, as separate steps. " + _ASK,
    "destructive": "Limit it to files in the workspace that this job made, each named in full. " + _ASK,
    "security": _ASK,
    "persistence": _ASK,
    "read-only": "This job may only read: report the change you would make instead of making it.",
    "forbidden": "The main session ruled this out. Ask it if you think that no longer holds.",
    "unclear": "Make its effect visible: short, plain commands, exact paths, or several small edits.",
}
MAX_REFUSALS = 3  # reviewer refusals in a row before the agent is told to stop trying


def _refusals_in_a_row(log_path: str | None) -> int:
    """How many of the job's latest reviewed actions were refused, up to the last approved one."""

    if not log_path:
        return 0
    from . import store

    count = 0
    for item in reversed(store.read_log(Path(log_path))):
        if item.get("source") not in ("reviewer", "cache"):
            continue
        if item.get("decision") != "deny":
            break
        count += 1
    return count


def _refusal(record: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """The reviewer's refusal as the agent sees it: why, what would be acceptable, and when to stop."""

    if _refusals_in_a_row(context.get("log")) + 1 >= MAX_REFUSALS:
        advice = ("Several actions in a row were refused. Stop trying variants of this: ask the main session, or finish the rest of "
                  "the task and report what is blocked.")
    else:
        advice = "Don't reach the same result by a detour. " + ADVICE.get(str(record.get("rule") or ""), _ASK)
    return _deny(f"the reviewer said: {record['reason']}", advice)


def parse_payload(raw: bytes) -> dict[str, Any]:
    if not raw or len(raw) > MAX_INPUT:
        raise ValueError("hook input is empty or too large")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("toolCall"), dict):
        raise ValueError("hook input has no toolCall")
    call = payload["toolCall"]
    if not isinstance(call.get("name"), str) or not call["name"]:
        raise ValueError("toolCall.name is missing")
    if not isinstance(call.get("args", {}), dict):
        raise ValueError("toolCall.args is not an object")
    return payload


def _recent_calls(log_path: str | None) -> list[dict[str, str]]:
    """Last few tool calls from this job's review log (names, clipped arg summaries, decisions; never outputs)."""

    if not log_path:
        return []
    from . import reviewer, store  # deferred: only a model review reads the recent history

    records = [item for item in store.read_log(Path(log_path)) if item.get("tool") and item.get("tool") != "?"]
    return [
        {"tool": str(item["tool"]), "summary": str(item.get("summary") or "")[:120], "decision": str(item.get("decision") or "")}
        for item in records[-reviewer.MAX_HISTORY_CALLS:]
    ]


def _peek_delete_targets(args: dict[str, Any], payload: dict[str, Any], context: dict[str, Any]) -> dict[str, str]:
    """Read-only top-level peek of literal delete targets before the reviewer decides. Never opens network/secret paths."""

    line = str(args.get("CommandLine") or args.get("Command") or "").strip()
    targets = commands.delete_targets(line)
    if not targets:
        return {}
    scope = rules.Scope(context, payload)
    cwd_value = str(args.get("Cwd") or scope.base)
    cwd, cwd_reason = scope.check(cwd_value)
    if cwd_reason:
        return {}
    info: dict[str, str] = {}
    isjunction = getattr(os.path, "isjunction", lambda _p: False)
    for raw in targets[:3]:
        cleaned = raw.strip().strip("\"'")
        if not cleaned or any(c in cleaned for c in "$%`*?[") or cleaned.startswith("~") or paths.network_path(cleaned):
            continue
        normal = paths.normalize(cleaned, cwd, scope.homes[0] if scope.homes else None)
        if paths.network_path(normal):
            continue
        _resolved, secret = scope.check(cleaned, base=cwd)
        if secret or scope.short_name(cleaned, base=cwd):
            continue
        try:
            if os.path.islink(normal) or isjunction(normal):
                info[cleaned] = "symlink or junction (not followed)"
            elif not os.path.lexists(normal):
                info[cleaned] = "does not exist"
            elif os.path.isfile(normal):
                info[cleaned] = f"file ({os.lstat(normal).st_size} bytes)"
            elif os.path.isdir(normal):
                entries = sorted(os.listdir(normal))
                if not entries:
                    info[cleaned] = "empty directory"
                else:
                    shown = ", ".join(entry[:60] for entry in entries[:15])
                    more = f" (+{len(entries) - 15} more)" if len(entries) > 15 else ""
                    info[cleaned] = f"directory ({len(entries)} items): {shown}{more}"[:300]
        except OSError:
            continue
    return info


def _resolved_targets(
    args: dict[str, Any], payload: dict[str, Any], context: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, str]]:
    """Resolve path arguments for cache identity and reviewer visibility without opening network paths.

    Returns (cache_identity_map, differing_resolved_paths_for_reviewer).
    """

    values = rules.path_args(args)
    if not values:
        return {}, {}
    scope = rules.Scope(context, payload)
    identities: dict[str, Any] = {}
    differing: dict[str, str] = {}
    for value in values:
        normal = paths.normalize(value, scope.base, scope.homes[0] if scope.homes else None)
        resolved, reason = scope.check(value)
        if reason:
            identities[value] = {"resolved": resolved}
            continue
        file_id: list[int] | None = None
        if not paths.network_path(resolved) and not paths.link_targets_network(resolved):
            try:
                st = os.stat(resolved)
                file_id = [st.st_dev, st.st_ino]
            except OSError:
                file_id = None
        identities[value] = {"resolved": resolved, "id": file_id}
        if paths._fold(resolved) != paths._fold(normal):
            differing[value] = resolved
    return identities, differing


def evaluate(
    payload: dict[str, Any], context: dict[str, Any], decide: Callable[..., rules.Verdict] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(answer for agy, log record) for one tool call.

    `decide` replaces `rules.decide` for callers that add rules of their own (the OpenCode gate).
    """

    call = payload["toolCall"]
    name = call["name"]
    args = call.get("args") or {}
    record: dict[str, Any] = {
        "id": os.urandom(4).hex(), "time": time.time(), "tool": name, "summary": rules.summarize(call),
        "step": payload.get("stepIdx"),
    }
    verdict = (decide or rules.decide)(call, payload, context)
    if verdict.action == "approve":
        record.update(decision="approve", source="rule", reason=verdict.reason, quiet=verdict.quiet)
        if verdict.offline:
            record["offline"] = True
        return _answer("auto_approve", f"{GATE_LABEL}: {verdict.reason}"), record
    if verdict.action == "deny":
        record.update(decision="deny", source="rule", reason=verdict.reason)
        return _deny(verdict.reason), record

    record["why"] = verdict.why
    chain = context.get("reviewers")
    if chain is None:  # a context that wasn't validated (tests, older callers)
        single = dict(context.get("reviewer") or {})
        chain = [single] if str(single.get("kind") or "off") != "off" else []
    if not chain:
        record.update(decision="deny", source="rule", reason=f"no reviewer is configured, and {verdict.why}")
        return _deny(record["reason"]), record
    # A command can execute mutable workspace scripts/manifests. An old verdict
    # must never grant egress to different code, including legacy cache entries
    # and jobs with the OS sandbox turned off. Re-review commands everywhere.
    from . import store  # deferred: only the cache/reviewer path below needs it

    cache_path = Path(context["cache"]) if context.get("cache") and name not in rules.COMMAND_TOOLS else None
    target_ids, resolved_paths = _resolved_targets(args, payload, context) if name not in rules.COMMAND_TOOLS else ({}, {})
    from . import parent

    said = parent.messages(context)
    # A new message can permit or forbid the action, so a verdict from before it doesn't count.
    key = store.action_key(name, args, extra=[target_ids, parent.digest(said)] if said else target_ids or None)
    cached = store.cache_get(cache_path, key) if cache_path else None
    if cached:
        record.update(decision=cached["decision"], source="cache", reason=cached.get("reason", ""), risk=cached.get("risk"),
                      rule=cached.get("rule", ""),
                      reviewer=cached.get("reviewer"), model=cached.get("model"))
    else:

        def review_once() -> dict[str, Any] | None:
            """One reviewer call; fills `record`. Returns a ready deny answer on chain failure."""

            import platform

            from . import reviewer  # deferred until a model verdict is actually required

            started = time.monotonic()
            request = {
                "tool": name, "args": args, "access": context.get("access"), "platform": platform.system(),
                "workspaces": context.get("workspaces"), "sandboxed": bool(context.get("sandbox")) and not rules._bypass(args)
                if name in rules.COMMAND_TOOLS else None, "why": verdict.why,
            }
            if resolved_paths:
                request["resolved_paths"] = resolved_paths
            if context.get("task"):
                request["task"] = str(context["task"])
            request["task_from_worker"] = context.get("task_from_worker") is True
            if said:
                request["messages"] = said
            history = _recent_calls(context.get("log"))
            if history:
                request["history"] = history
            if name in rules.COMMAND_TOOLS:
                targets = _peek_delete_targets(args, payload, context)
                if targets:
                    request["delete_targets"] = targets
            if payload.get("artifactDirectoryPath"):
                request["scratch"] = str(payload["artifactDirectoryPath"])
            # An explanation helps with an unknown action. For one the rules call risky, or one that
            # touches what steers agents, it could only talk the reviewer into it.
            if not verdict.risky and not reviewer.changes_agent_setup(request):
                from . import intent

                said_by_agent = intent.statement(context, args)
                if said_by_agent:
                    request["statement"] = said_by_agent
            if name in rules.COMMAND_TOOLS and context.get("review_network"):
                request["network_if_approved"] = context["review_network"]
                request["readable_git_configs"] = ["~/.gitconfig", "$XDG_CONFIG_HOME/git/config",
                                                   "workspace .git/config (including worktree/submodule gitdirs)"]
            deadline = context.get("_deadline") or started + float(context.get("review_budget") or DEFAULT_BUDGET)
            try:
                answer, used, failures = reviewer.review_chain(chain, request, deadline)
            except reviewer.ChainError as exc:
                # Not a judgement of the action: the agent must not read one into it.
                record.update(decision="deny", source="error", reason=str(exc)[:600], failed=exc.failures,
                              seconds=round(time.monotonic() - started, 1))
                what = "no reviewer could decide" if len(chain) > 1 else "the reviewer could not decide"
                return _deny(f"{what} ({str(exc)[:400]})", "This says nothing about whether the action is safe. Go on with other work and "
                             "try it once more later; if it is refused again, finish without it and report that.")
            decision = "approve" if answer["decision"] == "allow" else "deny"
            record.update(decision=decision, source="reviewer", reason=answer["reason"], risk=answer["risk"], rule=answer.get("rule", ""),
                          seconds=round(time.monotonic() - started, 1), reviewer=reviewer.label(used), model=used.get("model"))
            if failures:
                record["failed"] = failures
            if cache_path:
                try:
                    store.cache_put(cache_path, key, {"decision": decision, "reason": answer["reason"], "risk": answer["risk"],
                                                      "rule": record["rule"], "reviewer": record["reviewer"], "model": record["model"]})
                except (OSError, TimeoutError):
                    pass
            return None

        if cache_path:
            # GATE-26: identical concurrent calls share one reviewer decision. Hold the
            # per-key lock across the cache recheck, the reviewer call and the cache
            # store; a waiter re-reads the cache after acquiring instead of asking again.
            budget = float(context.get("review_budget") or DEFAULT_BUDGET)
            deadline_value = context.get("_deadline")
            wait = (float(deadline_value) - time.monotonic() + 30) if deadline_value else budget + 30
            try:
                with store.key_lock(cache_path, key, timeout=max(10.0, wait)):
                    shared = store.cache_get(cache_path, key)
                    if shared:
                        record.update(decision=shared["decision"], source="cache", reason=shared.get("reason", ""),
                                      risk=shared.get("risk"), rule=shared.get("rule", ""), reviewer=shared.get("reviewer"), model=shared.get("model"))
                    else:
                        early = review_once()
                        if early is not None:
                            return early, record
            except TimeoutError:
                # Coordination timed out: fall back to asking the reviewer directly
                # (still fail-closed there) rather than denying on lock contention.
                early = review_once()
                if early is not None:
                    return early, record
        else:
            early = review_once()
            if early is not None:
                return early, record
    if record["decision"] == "approve":
        return _answer("auto_approve", f"{GATE_LABEL}: approved by the reviewer ({record.get('risk')} risk)"), record
    return _refusal(record, context), record


def run(raw: bytes, env: dict[str, str]) -> dict[str, Any]:
    """The whole hook, minus stdin and stdout. Never raises."""

    if env.get(ROLE_ENV) == "reviewer":
        return _deny("the reviewer has no tools; answer with the JSON object only")
    context_path = env.get(CONTEXT_ENV)
    if not context_path:
        return _answer("allow")
    record: dict[str, Any] | None = None
    context: dict[str, Any] = {}
    try:
        context = load_context(Path(context_path))
        payload = parse_payload(raw)
        answer, record = evaluate(payload, context)
    except (ContextError, ValueError, KeyError, TypeError, OSError) as exc:
        answer = _deny(f"the review gate failed and fails closed ({type(exc).__name__})")
        record = {"id": os.urandom(4).hex(), "time": time.time(), "tool": "?", "decision": "deny", "source": "error",
                  "reason": f"{type(exc).__name__}: {exc}"[:300]}
    except Exception as exc:  # anything unexpected still ends in a denial
        answer = _deny(f"the review gate failed and fails closed ({type(exc).__name__})")
        record = {"id": os.urandom(4).hex(), "time": time.time(), "tool": "?", "decision": "deny", "source": "error",
                  "reason": f"{type(exc).__name__}: {exc}"[:300]}
    if record is not None and context.get("log"):
        try:
            from . import store  # deferred: the no-log path never loads it

            store.log_append(Path(context["log"]), record)
        except Exception:
            pass
    return answer


def main(argv: list[str] | None = None) -> int:
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    except Exception:
        raw = b""
    try:
        answer = run(raw, dict(os.environ))
    except Exception:
        answer = _deny("the review gate failed and fails closed")
    sys.stdout.write(json.dumps(answer))
    sys.stdout.flush()
    return 0
