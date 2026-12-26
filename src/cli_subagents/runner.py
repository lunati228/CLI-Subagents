"""Background runner: executes one job, including queueing and account failover.

Started as a detached process (`python -m cli_subagents _runner <job_id>`), so a
job keeps running if the MCP server or the host restarts.
"""

from __future__ import annotations

from contextlib import ExitStack
import dataclasses
import json
import math
import os
import queue
import subprocess
import threading
import time
from typing import Any

from cli_subagents import accounts, limits, messages, model_rules, openrouter, plans, quota, ran_model, sandbox, spend
from cli_subagents.account_names import own_name
from cli_subagents.config import OPT_IN_FAILOVER, Account, RuntimeConfig, load_config, state_dir
from cli_subagents.fsutil import (
    file_lock, kill_tree, open_private, process_start_time, read_json, unlock,
    worker_process, write_json, write_text,
)
from cli_subagents.hosts import detect_host
from cli_subagents.jobs import active_children, job_dir, mark_pending, read_spec, record_continuation, update_status
from cli_subagents.runtimes import get_runtime
from cli_subagents.runtimes.base import (
    AUTH,
    BUDGET,
    CANCELLED,
    ERROR,
    NO_ACCOUNT,
    PAUSED,
    SUCCESS,
    TIMEOUT,
    USAGE_LIMIT,
    AccountSetupBusy,
    AttemptResult,
    JobSpec,
    apply_proxy_env,
    clean_environment,
    effective_proxy,
)

QUEUE_TIMEOUT_SECONDS = 15 * 60
# A continuation waits longer for a slot: giving up would push the caller towards a fresh job.
# An Antigravity continuation can extend this wait to the end of its cache window.
CONTINUATION_QUEUE_SECONDS = 45 * 60


def queue_seconds(runtime: Any, continuation: bool) -> int:
    """How long a job may wait for a free slot: the runtime's queue_minutes, and for a
    continuation at least CONTINUATION_QUEUE_SECONDS."""
    minutes = getattr(runtime, "queue_minutes", None)
    configured = minutes * 60 if type(minutes) is int and minutes > 0 else QUEUE_TIMEOUT_SECONDS
    return max(configured, CONTINUATION_QUEUE_SECONDS) if continuation else configured


MAX_FOLLOW_UP_TURNS = 5
STATUS_INTERVAL = 2.0
EARLY_DRAIN_SECONDS = 3.0  # most we wait for already-written stdout to be parsed after an early stop
STDERR_WINDOW = 8000  # characters of recent stderr a runtime's check_stderr sees
EARLY_STOP = "early_stop"
FINAL_STATUS_RETRY_SECONDS = 5.0
# One on_limit run may write at most this much combined stdout+stderr (its log files are
# checked while it runs; exceeding it ends the hook as failed). Only the tail is read back.
ON_LIMIT_OUTPUT_CAP_BYTES = 16 * 1024 * 1024
ON_LIMIT_OUTPUT_TAIL_BYTES = 64 * 1024  # bound on the tail read back for the last output line
ON_LIMIT_POLL_SECONDS = 0.1  # wait slice between output-size checks of a running hook

CONTINUE_NOTE = "Continue where you stopped."
CAPACITY_CONTINUE_NOTE = CONTINUE_NOTE


def handoff_prompt(original: str, previous: AttemptResult) -> str:
    partial = (previous.text or "").strip()
    note = "An earlier attempt at this task stopped before finishing."
    if partial:
        note += f" Its last output was:\n\n<previous_output>\n{partial[-4000:]}\n</previous_output>\n"
    note += (
        "\nCheck the current state of the files before redoing anything that may already be done, "
        "then finish the task."
    )
    return f"{original}\n\n{note}"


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


class Runner:
    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self.started = process_start_time(os.getpid())
        self.folder = job_dir(job_id)
        self.spec: JobSpec = read_spec(job_id)
        self.models = ran_model.ModelReport(self.spec.model, requested_effort=self.spec.effort)
        self.config = load_config()
        self.runtime_config: RuntimeConfig = self.config.runtime(self.spec.runtime)
        self.runtime = get_runtime(self.spec.runtime)
        self.pool = quota.pool_for(self.runtime_config, self.spec.model)
        # The whole job, failovers and queueing included, ends by this time.
        self.queue_seconds = queue_seconds(self.runtime_config, bool(self.spec.resume_session))
        self.switching_resume_model = self.spec.resume_from_model is not None
        self.resume_cache_until = 0.0
        if (self.spec.runtime == "antigravity" and self.spec.resume_session and self.spec.resume_account
                and not self.spec.account and self.runtime_config.failover == "on-limit"
                and self.spec.resume_activity_at is not None and not self.switching_resume_model):
            model = (self.spec.model or self.runtime_config.default_model or "").lower()
            minutes = (self.runtime_config.opus_resume_cache_minutes if model.startswith("claude-opus-")
                       else self.runtime_config.resume_cache_minutes)
            self.resume_cache_until = self.spec.resume_activity_at + minutes * 60
            self.queue_seconds = max(self.queue_seconds, math.ceil(self.resume_cache_until - self.spec.created))
        self.deadline = self.spec.created + self.spec.timeout_seconds + self.queue_seconds
        self.attempts: list[dict[str, Any]] = []
        self.resume_decisions: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self._early: AttemptResult | None = None  # set when check_stderr stops a worker early
        self._spend_error: str | None = None
        self.follow_ups = 0  # follow-up turns taken from the inbox
        self.on_limit_retries_used = 0  # hook-driven resumes of this job, all accounts
        # Automatic continues (helpers still running), restored from status so a runner
        # restart keeps counting against the same cap instead of starting over.
        saved = read_json(self.folder / "status.json", {}) or {}
        saved_turns = saved.get("auto_continue_turns")
        self.auto_continues = saved_turns if type(saved_turns) is int and saved_turns > 0 else 0
        saved_on_limit = saved.get("on_limit_retries_used")
        if type(saved_on_limit) is int and saved_on_limit > 0:
            self.on_limit_retries_used = saved_on_limit
        saved_events = saved.get("auto_continue_events")
        self.auto_continue_events: list[dict[str, Any]] = (
            [item for item in saved_events if isinstance(item, dict)] if isinstance(saved_events, list) else [])
        if self.auto_continue_events and self.auto_continues < len(self.auto_continue_events):
            self.auto_continues = len(self.auto_continue_events)
        self._pending_follow_up_ids: set[str] = set()
        # What the current fallback prompt actually contains, for truthful warnings:
        # (has the original task text, has a non-empty previous-output tail).
        self._fallback_parts: tuple[bool, bool] = (False, False)
        self._fallback_rich = False  # a composed continuation fallback, preserved across hops

    # Helpers ---------------------------------------------------------------

    def cancelled(self) -> bool:
        return (self.folder / "cancel").exists()

    def paused(self) -> bool:
        return (self.folder / "pause").exists()

    def _stop_outcome(self) -> str | None:
        """The outcome a stop marker asks for now; a cancel wins over a pause."""

        if self.cancelled():
            return CANCELLED
        if self.paused():
            return PAUSED
        return None

    def _write_status(self, **fields: Any) -> None:
        # The start time tells this runner from a later process that reuses its PID.
        if self.resume_decisions:
            fields["resume_decisions"] = self.resume_decisions
        if self.auto_continue_events:
            fields["auto_continue_events"] = self.auto_continue_events
        if getattr(self, "on_limit_retries_used", 0):
            fields.setdefault("on_limit_retries_used", self.on_limit_retries_used)
        update_status(self.job_id, runner_pid=os.getpid(), runner_started=self.started, attempts=self.attempts,
                      warnings=self.warnings, **self.models.fields(), **fields)

    def status(self, **fields: Any) -> bool:
        """Best-effort heartbeat or progress write: a locked or busy status file must not end the job."""

        try:
            self._write_status(**fields)
            return True
        except OSError:
            return False

    def _openrouter_cost_note(self) -> str | None:
        """For jobs on an OpenRouter account: the key's real weekly spend instead of Claude Code's estimate."""

        estimates: dict[str, float] = {}
        for item in self.attempts:
            if item.get("claude_code_estimate_usd"):
                name = item["account"]
                estimates[name] = estimates.get(name, 0) + float(item["claude_code_estimate_usd"])
        notes = []
        for name, estimate in estimates.items():
            account = self.runtime_config.find(name)
            week = openrouter.weekly_usage(account) if account else None
            spent = f"${week:.2f}" if week is not None else "an unknown amount (OpenRouter couldn't be reached)"
            notes.append(f"No cost recorded for OpenRouter account '{name}': Claude Code estimated ${estimate:.2f}, "
                         "but it prices this model far too high. "
                         f"OpenRouter's own figure for the key is {spent} this week (Monday to Sunday UTC), "
                         "including anything else billed to the key.")
        return "\n".join(notes) or None

    def finish(self, outcome: str, message: str = "", result: AttemptResult | None = None) -> int:
        if outcome == CANCELLED and self._stop_outcome() == PAUSED:
            outcome = PAUSED  # a pause arrived while the stop was being recorded
        if self._pending_follow_up_ids:
            messages.unmark_read_for_worker(self.job_id, self._pending_follow_up_ids)
            self._pending_follow_up_ids = set()
        session = result.session_id if result else None
        owner = self.attempts[-1]["account"] if self.attempts else self.spec.resume_account
        resume_model = None
        if self.switching_resume_model and outcome in (ERROR, AUTH, NO_ACCOUNT, BUDGET):
            session, owner = self.spec.resume_session, self.spec.resume_account
            resume_model = self.spec.resume_from_model
        messages.close_or_continue(
            self.job_id, session, owner, resume_model=resume_model,
        )
        text = result.text if result else ""
        # The inbox is closed now: whatever the worker never got is reported, in the warnings
        # and in the result, which is what the main session reads.
        dropped = self._undelivered_note(outcome, result)
        if dropped:
            self.warnings.append(dropped)
            text = f"{text}\n\n{dropped}" if text else dropped
        # Report-only: a job never auto-continues past its timeout or its auto-continue cap to
        # wait for helpers, so name the ones still running (they keep running after this job ends).
        still = self._still_running_note(outcome)
        if still:
            self.warnings.append(still)
            text = f"{text}\n\n{still}" if text else still
        if text:
            write_text(self.folder / "result.md", text, errors="replace")
        reported = [float(item["cost_usd"]) for item in self.attempts if item.get("cost_usd") is not None]
        total_cost = sum(reported) if reported else None
        now = time.time()
        fields = dict(
            state="paused" if outcome == PAUSED else "done",
            outcome=outcome,
            message=message,
            finished_at=now,
            session_id=session,
            cost_usd=total_cost,
            child_pid=None,
            child_started=None,
        )
        if outcome == PAUSED:
            fields["paused_at"] = now
        note = self._openrouter_cost_note()
        if note:
            fields["cost_note"] = note
        try:
            mark_pending(self.job_id)  # before the final status: whoever sees "done" also sees the marker
        except OSError as exc:
            self.warnings.append(f"could not mark the result for delivery: {exc}")
        # The final write is the one that matters, so it keeps trying for a while.
        deadline = time.monotonic() + FINAL_STATUS_RETRY_SECONDS
        while True:
            try:
                self._write_status(**fields)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.2)
        return 0 if outcome == SUCCESS else 1

    def _undelivered_note(self, outcome: str, result: AttemptResult | None) -> str | None:
        """A note naming the follow-ups and answers the worker never read, or None."""

        try:
            dropped = messages.undelivered(self.job_id)
        except (OSError, ValueError) as exc:
            return f"Note from CLI Subagents: could not check for undelivered follow-up messages ({exc})."
        if not dropped:
            return None
        if outcome != SUCCESS:
            why = f"the job ended with outcome {outcome}"
        elif self.follow_ups >= MAX_FOLLOW_UP_TURNS:
            why = f"the job already took its {MAX_FOLLOW_UP_TURNS} follow-up turns"
        elif not (result and result.session_id):
            why = "the run ended without a session to continue"
        else:
            why = "the run ended before the worker read them"
        hint = " (shown to the worker only as a hook hint)"
        quoted = "; ".join(
            f"[{item.get('id')}]{hint if item.get('hinted') else ''} " + " ".join(str(item.get("text") or "").split())[:300]
            for item in dropped
        )
        count = "1 message sent to this job was" if len(dropped) == 1 else f"{len(dropped)} messages sent to this job were"
        return (f"Note from CLI Subagents: {count} never read by the worker, because {why}: {quoted}. Resend "
                "with subagent_message (a finished job with a session continues in a new job) or start a new job.")

    def _still_running_note(self, outcome: str) -> str | None:
        """A note naming helper jobs still running when this job ends, or None (mirrors _undelivered_note).

        Only the timeout and the auto-continue cap end a successful turn with helpers still
        running on purpose; other endings name them too, because they keep running either way.
        """

        try:
            helpers = active_children(self.job_id)
        except Exception:
            return None
        if not helpers:
            return None
        listed = ", ".join(f"{item['job_id']} ({item['state']})" for item in helpers)
        if outcome == TIMEOUT:
            why = "this job timed out, so it was not continued to wait for them"
        elif outcome == SUCCESS and self.runtime_config.auto_continue_max_turns > 0 \
                and self.auto_continues >= self.runtime_config.auto_continue_max_turns:
            why = f"this job already took its {self.runtime_config.auto_continue_max_turns} automatic continues"
        elif outcome == SUCCESS and not self.runtime_config.auto_continue_with_helpers:
            why = "auto-continue with helpers is off in this runtime's config"
        else:
            why = f"this job ended with outcome {outcome}"
        return (f"Note from CLI Subagents: helper job(s) started by this job are still running: {listed}, "
                f"because {why}. They keep running after this job ends; check them with `csa peek <job>` "
                "or wait for them with subagent_wait from a session that can see them.")

    def _auto_continue_helpers(self) -> list[dict[str, Any]]:
        """Helpers that justify one more turn in place, or [] when the turn may end.

        Auto-continues are counted separately from follow-up turns: the follow-up cap
        (MAX_FOLLOW_UP_TURNS) never blocks them, and their own cap bounds the loop.
        An open question to the parent also blocks: the turn ends and the parent's
        answer continues the job through the normal path.
        """

        if not self.runtime_config.auto_continue_with_helpers:
            return []
        if self.auto_continues >= self.runtime_config.auto_continue_max_turns:
            return []
        try:
            if messages.open_questions(self.job_id):
                return []
            return active_children(self.job_id)
        except Exception:
            return []

    def _log_auto_continue(self, helpers: list[dict[str, Any]]) -> None:
        """Record one automatic continue in status and events.jsonl (the offset authenticates the line)."""

        self.auto_continues += 1
        listed = ", ".join(f"{item['job_id']} ({item['state']})" for item in helpers)
        message = (f"auto-continuing in place ({self.auto_continues} of "
                   f"{self.runtime_config.auto_continue_max_turns}): helper job(s) still running: {listed}")
        record: dict[str, Any] = {"turn": self.auto_continues, "helpers": helpers, "message": message}
        with open_private(self.folder / "events.jsonl") as events:
            record["event_offset"] = events.tell()
            self.auto_continue_events.append(record)
            # Publish the offset in status before the event, as capacity retries do.
            self.status(auto_continue_turns=self.auto_continues, auto_continue_helpers=helpers)
            events.write((json.dumps({"type": "csa.auto_continue", **record}) + "\n").encode())

    # Main loop -------------------------------------------------------------

    def run(self) -> int:
        self.status(state="starting", started_at=time.time())
        continues = (read_json(self.folder / "status.json", {}) or {}).get("continues")
        if isinstance(continues, str) and continues:
            record_continuation(continues, self.job_id)
        prompt = f"{CONTINUE_NOTE}\n\n{self.spec.prompt}" if self.switching_resume_model else self.spec.prompt
        # The task as a fresh start must see it: the prompt plus every follow-up already
        # taken from the inbox, so a restart on another account doesn't drop them.
        task = self.spec.prompt
        excluded = set(self.spec.excluded_accounts)
        last: AttemptResult | None = None
        # The conversation to continue and the account folder that holds it.
        session = self.spec.resume_session
        owner = self.spec.resume_account
        failover = self.runtime_config.failover == "on-limit" and (
            not self.spec.account or (session is not None and not self.spec.strict_pins))
        pin = self.spec.account
        # Fresh caller check, here as well as at creation: the caller's own account
        # is never a failover target. The first attempt's pinned target is exempt
        # (a continuation onto the caller's account leases it, U1); once that
        # account fails it lands in excluded below and stays out of the targets.
        excluded |= self._caller_excluded()
        pinned_first = owner if (session and not hasattr(self.runtime, "transfer_session")) else pin
        if pinned_first:
            excluded.discard(pinned_first)
        fallback = self.spec.prompt
        if session:
            # An explicit continuation whose session cannot be moved starts fresh: give it
            # the original task text and the previous job's output tail, not just the follow-up.
            context = self._continuation_fallback()
            if context:
                fallback, has_task, has_tail = context
                self._fallback_rich = True
                self._fallback_parts = (has_task, has_tail)

        while True:
            stopped = self._stop_outcome()
            if stopped:
                return self.finish(stopped, stopped, last)
            # Antigravity follow-ups within a running job keep their account. The cache policy
            # applies to a separate resume_job, and quota failover still works after a follow-up.
            agy_follow_up = self.spec.runtime == "antigravity" and last is not None and last.outcome == SUCCESS
            stay_with_owner = agy_follow_up or not hasattr(self.runtime, "transfer_session")
            pinned = owner if session and stay_with_owner else pin
            cache_owner = (owner if session and not pinned and failover and last is None
                           and self.spec.runtime == "antigravity" and owner not in excluded else None)
            lease = self._wait_for_account(excluded, prefer=owner, pinned=pinned, cache_owner=cache_owner)
            if lease is None:
                stopped = self._stop_outcome()
                if stopped:
                    return self.finish(stopped, stopped, last)
                if self._spend_error:
                    return self.finish(BUDGET, self._spend_error, last)
                if self._pending_follow_up_ids:
                    return self.finish(NO_ACCOUNT, f"follow-up could not start: {self._no_account_message(excluded)}", last)
                if last is not None:
                    return self.finish(last.outcome, self._with_rotation_hint(last.message), last)
                return self.finish(NO_ACCOUNT, self._no_account_message(excluded))
            try:
                stopped = self._stop_outcome()
                if stopped:
                    return self.finish(stopped, stopped, last)
                if (not cache_owner and session and owner and lease.account.name != owner
                        and self.spec.runtime == "antigravity"):
                    reason = "account selected"
                    if last and last.outcome == USAGE_LIMIT:
                        reason = "owner reached its usage limit"
                    elif last and last.outcome == NO_ACCOUNT:
                        reason = "account setup is busy"
                    self._log_resume_decision(f"moving to {lease.account.name}: {reason}")
                if last and last.outcome != NO_ACCOUNT:
                    if self._fallback_rich:
                        # Keep the composed continuation fallback (root task included);
                        # fold in this attempt's output when it produced new text.
                        partial = (last.text or "").strip()
                        if partial and partial[-4000:] not in fallback:
                            fallback += (f"\n\nIts last output was:\n\n<previous_output>\n"
                                         f"{partial[-4000:]}\n</previous_output>")
                            self._fallback_parts = (self._fallback_parts[0], True)
                    else:
                        fallback = handoff_prompt(task, last)
                        self._fallback_parts = (True, bool((last.text or "").strip()))
                last = self._attempt_with_capacity_retries(lease, prompt, session, owner, fallback)
                if last.outcome == USAGE_LIMIT:
                    # Publish the cooldown before the lease is released, so no other
                    # starter can take the account in between seeing it free.
                    self._publish_cooldown(lease, last)
            finally:
                lease.release()
            if self._pending_follow_up_ids and not last.before_start:
                self._pending_follow_up_ids = set()
            if last.messages_seen and last.outcome in (SUCCESS, USAGE_LIMIT):
                # Messages the worker already got mid-turn: no follow-up turn repeats them (its short
                # "already done" would replace the real answer), but a restart must still know them.
                for item in messages.settle_shown(self.job_id, last.messages_seen):
                    told = f"\n\nFollow-up from the main session:\n\n{item['text']}"
                    task += told
                    if self._fallback_rich:
                        fallback += told

            if self.switching_resume_model:
                failure = last.message if last.outcome == ERROR else None
                if last.outcome == SUCCESS and last.session_id != self.spec.resume_session:
                    failure = "agy returned a different conversation ID"
                if failure is not None:
                    return self.finish(ERROR, f"could not resume the Antigravity conversation with model "
                                              f"{self.spec.model}: {failure}. The original resume point was kept.", last)
                if last.outcome == SUCCESS:
                    self.switching_resume_model = False
            if last.outcome == SUCCESS and last.session_id:
                # Before close_or_continue: that closes the inbox when nothing is pending, and
                # an auto-continue turn is the same job resuming its own session in place.
                helpers = self._auto_continue_helpers()
                if helpers:
                    listed = ", ".join(f"{item['job_id']} ({item['state']})" for item in helpers)
                    self._log_auto_continue(helpers)
                    session, owner = last.session_id, lease.account.name
                    prompt = (
                        "Your helper job(s) are still running, so your turn is being continued in place: "
                        f"{listed}. Wait for them with subagent_wait, then carry on with your task until "
                        "it is done. Do not end your turn while they are still running; finish only when "
                        "your task is done or every helper has finished."
                    )
                    # Follow-ups that arrived meanwhile ride along on this turn; they are not
                    # follow-up turns, so the follow-up cap does not count them (the
                    # auto-continue cap bounds this loop).
                    arrived = messages.take_for_worker(self.job_id)
                    self._pending_follow_up_ids = {item["id"] for item in arrived if item.get("id")}
                    if arrived:
                        follow_up = "\n\n".join(item["text"] for item in arrived)
                        prompt += "\n\nFollow-up from the main session:\n\n" + follow_up
                        task += "\n\nFollow-up from the main session:\n\n" + follow_up
                        if self._fallback_rich and follow_up not in fallback:
                            fallback += f"\n\nFollow-up from the main session:\n\n{follow_up}"
                    continue
            if last.outcome == SUCCESS:
                pending = messages.close_or_continue(
                    self.job_id, last.session_id, lease.account.name,
                    can_continue=bool(last.session_id) and self.follow_ups < MAX_FOLLOW_UP_TURNS,
                )
                if pending:
                    # Follow-ups sent while the worker was busy: continue the same conversation.
                    self.follow_ups += 1
                    self._pending_follow_up_ids = {item["id"] for item in pending if item.get("id")}
                    session, owner = last.session_id, lease.account.name
                    follow_up = "\n\n".join(item["text"] for item in pending)
                    prompt = (
                        "Follow-up from the main session (you may already have seen it during your run; "
                        "if you already handled it, just confirm briefly):\n\n" + follow_up
                    )
                    task += "\n\nFollow-up from the main session:\n\n" + follow_up
                    if self._fallback_rich and follow_up not in fallback:
                        fallback += f"\n\nFollow-up from the main session:\n\n{follow_up}"
                    self.status(follow_up_turns=self.follow_ups)
                    continue
            if last.outcome in (AUTH, NO_ACCOUNT) and failover and last.before_start:
                # Nothing ran on this account: try the next account with the same prompt and resume point.
                excluded.add(lease.account.name)
                pin = None
                self.warnings.append(f"{lease.account.name}: {last.message}")
                continue
            if last.outcome != USAGE_LIMIT:
                return self.finish(last.outcome, last.message, last)
            if not failover or last.no_rotation:
                return self.finish(USAGE_LIMIT, self._with_rotation_hint(f"{lease.account.name}: {last.message}"), last)
            excluded.add(lease.account.name)
            pin = None
            if last.session_id and hasattr(self.runtime, "transfer_session"):
                # Continue the same conversation on the next account.
                session, owner, prompt = last.session_id, lease.account.name, CONTINUE_NOTE
            else:
                session, owner = None, None
                if self._fallback_rich:
                    # No session to fall back on: the composed fallback (root task,
                    # previous output, follow-up) becomes the launched prompt itself,
                    # with this attempt's partial output folded in.
                    prompt = fallback
                    partial = (last.text or "").strip()
                    if partial and partial[-4000:] not in prompt:
                        prompt += (f"\n\nIts last output was:\n\n<previous_output>\n"
                                   f"{partial[-4000:]}\n</previous_output>")
                        self._fallback_parts = (self._fallback_parts[0], True)
                    fallback = prompt
                else:
                    prompt = handoff_prompt(task, last)
            self.warnings.append(f"{lease.account.name} hit its usage limit; continuing on another account")

    def _publish_cooldown(self, lease: accounts.Lease, last: AttemptResult) -> None:
        # A model pool's cooldown is scoped to its models; an account-wide one is skipped when
        # the limit covers only some models (OpenCode's free tier), so paid models keep working.
        if not (self.pool or (last.account_cooldown and (
                self.spec.runtime not in OPT_IN_FAILOVER or self.runtime_config.failover == "on-limit"))):
            return
        # Unpooled opt-in runtimes keep their old behaviour; pool cooldowns always apply.
        minutes = (self.pool.cooldown_minutes if self.pool else None) or self.runtime_config.cooldown_minutes
        now = time.time()
        error = "\n".join(part for part in (last.message, last.error_text) if part)
        reset = last.resets_at
        is_agy = self.spec.runtime == "antigravity"
        if is_agy and not (reset and reset > now):
            from cli_subagents.usage_view import refresh_antigravity

            checked_since = (self.attempts[-1].get("started_at") or 0) if self.attempts else 0
            refresh_antigravity(self.runtime_config, account=lease.account, checked_since=checked_since)
            reset = accounts.antigravity_reset(
                lease.account.name, self.spec.model or self.runtime_config.default_model, now,
            ) or accounts.stated_reset(error, now)
        until = accounts.cooldown_end(
            "" if reset and (self.pool or is_agy) else error,
            reset,
            minutes,
            now,
        )
        # Other runtimes may probe early. agy gives a reset for the depleted model group, and
        # OpenCode's free tier (no_rotation) resets at a fixed time, so neither probes.
        probe = now + minutes * 60
        exact = (is_agy or last.no_rotation) and reset and reset > now
        probe_at = probe if until > probe and not exact else None
        if self.pool:
            accounts.set_pool_cooldown(self.spec.runtime, lease.account.name, self.pool.name, until,
                                       last.message or USAGE_LIMIT, probe_at)
        else:
            accounts.set_cooldown(self.spec.runtime, lease.account.name, until, last.message or USAGE_LIMIT, probe_at)

    def _on_limit_settings(self, account: Account) -> tuple[str | None, int, int]:
        """(command, timeout seconds, retries per job) for an account; account beats runtime."""

        cfg = self.runtime_config

        def pick(attr: str, fallback):
            value = getattr(account, attr, None)
            return fallback if value is None else value

        command = pick("on_limit", getattr(cfg, "on_limit", None))
        if isinstance(command, str) and not command.strip():
            command = None
        timeout = pick("on_limit_timeout", getattr(cfg, "on_limit_timeout", 120) or 120)
        retries = pick("on_limit_retries", getattr(cfg, "on_limit_retries", 3))
        if retries is None:
            retries = 3
        return (command.strip() if isinstance(command, str) else None), int(timeout), int(retries)

    def _run_on_limit_hook(self, account: Account, result: AttemptResult) -> tuple[bool, dict[str, Any]]:
        """Run the configured command for a usage-limited attempt, at most once per account
        until it next succeeds. Returns (should_resume, info for the attempt record).

        Jobs limited together share the work: while one holds the per-(runtime, account)
        lock in the state folder, another waits; when it gets the lock and the recorded
        last success is after its own attempt started, it resumes without running the
        command again.
        """

        def info(exit_code, output, skipped, detail):
            return {"exit_code": exit_code, "output": output, "skipped": skipped, "detail": detail}

        def last_line(out: Any, err: Any) -> str:
            def text(value: Any) -> str:
                if isinstance(value, bytes):
                    return value.decode("utf-8", errors="replace")
                return str(value or "")

            lines = [line.strip() for line in f"{text(out)}\n{text(err)}".splitlines() if line.strip()]
            return lines[-1] if lines else ""

        command, timeout, _retries = self._on_limit_settings(account)
        if not command:
            return False, info(None, "", False, "on_limit is not configured")
        attempt = self.attempts[-1] if self.attempts else {}
        try:
            started_at = float(attempt.get("started_at") or attempt.get("attempted_at") or time.time())
        except (TypeError, ValueError):
            started_at = time.time()
        stamp = state_dir() / f"on-limit-{self.spec.runtime}-{own_name(self.spec.runtime, account.name)}.json"
        env = clean_environment()
        apply_proxy_env(env, effective_proxy(self.runtime_config, account))
        # The hook is not the worker: its last output line is recorded in the job log, so a
        # hook that echoes its environment must not persist proxy credentials there. Workers
        # keep the configured proxy URL as-is (above); only this copy loses the userinfo.
        for key in list(env):
            if key.upper() in ("HTTP_PROXY", "HTTPS_PROXY"):
                env[key] = strip_proxy_userinfo(env[key])
        env.update({
            "CSA_LIMIT_RUNTIME": self.spec.runtime,
            "CSA_LIMIT_ACCOUNT": account.name,
            "CSA_LIMIT_MODEL": self.spec.model or self.runtime_config.default_model or "",
            "CSA_LIMIT_JOB": self.job_id,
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
        wait_bound = timeout + 60 + _retries * timeout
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
            saved = read_json(stamp, {}) or {}
            succeeded_at = saved.get("succeeded_at") if isinstance(saved, dict) else None
            if (isinstance(succeeded_at, (int, float)) and not isinstance(succeeded_at, bool)
                    and succeeded_at > started_at):
                return True, info(None, "", True, "on_limit already succeeded after this attempt started")
            try:
                argv = split_on_limit_command(command)
            except ValueError as exc:
                return False, info(None, "", False, f"could not parse the on_limit command: {exc}")
            if not argv:
                return False, info(None, "", False, "on_limit command is empty")
            # Synchronous containment: stdout/stderr go to files in the job folder, not
            # pipes, and we wait on the process itself in slices. A helper the hook spawns
            # that inherits stdout therefore cannot delay exit detection (a pipe would stay
            # open until the helper exits). Leaving worker_process ends the hook's whole
            # tree: when the hook exits or times out, helpers it left running end too. The
            # slices also bound how much a spewing hook can write before it is ended.
            out_path = self.folder / "on-limit.stdout.log"
            err_path = self.folder / "on-limit.stderr.log"

            def output_size() -> int:
                total = 0
                for path in (out_path, err_path):
                    try:
                        total += os.path.getsize(path)
                    except OSError:
                        pass
                return total

            try:
                with open_private(out_path, append=False) as out_handle, \
                        open_private(err_path, append=False) as err_handle, \
                        worker_process(
                            argv, cwd=self.spec.cwd, env=env, stdin=subprocess.DEVNULL,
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
                        if output_size() > ON_LIMIT_OUTPUT_CAP_BYTES:
                            over_cap = True
                            break
                    if not timed_out and not over_cap and output_size() > ON_LIMIT_OUTPUT_CAP_BYTES:
                        over_cap = True  # exited fast, but already over the cap
            except OSError as exc:
                return False, info(None, "", False, f"could not start: {exc}")

            def tail(path: Any) -> str:
                try:
                    return _read_tail(path, ON_LIMIT_OUTPUT_TAIL_BYTES // 4)
                except OSError:
                    return ""

            line = last_line(tail(out_path), tail(err_path))
            if over_cap:
                detail = f"output exceeded the cap of {ON_LIMIT_OUTPUT_CAP_BYTES} bytes"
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
                write_json(stamp, {"succeeded_at": time.time(), "runtime": self.spec.runtime,
                                   "account": account.name})
            except OSError:
                pass  # the hook succeeded; a lost stamp only costs a later re-run
            return True, info(0, line, False, "exit code 0")
        except (OSError, TimeoutError) as exc:
            return False, info(None, "", False, f"could not run; {exc}")
        finally:
            lock_stack.close()

    def _attempt_with_capacity_retries(
        self, lease: accounts.Lease, prompt: str, session: str | None,
        owner: str | None, fallback: str,
    ) -> AttemptResult:
        # Keep the account and execution slots throughout the wait. Reacquiring an account
        # could select a different login or count a retry as another pool job.
        active_deadline = min(self.deadline, time.time() + self.spec.timeout_seconds)
        retries = 0
        while True:
            result = self._attempt(lease, prompt, session, owner, fallback)
            if result.outcome == USAGE_LIMIT:
                command, _timeout, limit = self._on_limit_settings(lease.account)
                used = getattr(self, "on_limit_retries_used", 0)
                if not command or used >= limit:
                    return result
                ok, info = self._run_on_limit_hook(lease.account, result)
                if self.attempts:
                    self.attempts[-1]["on_limit"] = info
                if not ok:
                    self.warnings.append(f"on_limit for {lease.account.name} failed: {info['detail']}")
                    return result
                accounts.clear_cooldown(self.spec.runtime, lease.account.name)
                self._note_hook_resume("usage limit", result, info)
                session = result.session_id or session
                if session:
                    owner, prompt = lease.account.name, CONTINUE_NOTE
                continue
            reason = "model at capacity" if result.at_capacity else result.interruption
            if result.outcome != ERROR or not reason:
                return result
            # Attempts and their waits share the task's timeout, including the time
            # already spent inside the CLI's own retry loop.
            self.deadline = min(self.deadline, active_deadline)
            if self.runtime_config.on_limit_for_errors:
                command, _timeout, limit = self._on_limit_settings(lease.account)
                if command and getattr(self, "on_limit_retries_used", 0) < limit:
                    ok, info = self._run_on_limit_hook(lease.account, result)
                    if self.attempts:
                        self.attempts[-1]["on_limit"] = info
                    stopped = self._stop_outcome()
                    if stopped:
                        return dataclasses.replace(result, outcome=stopped, at_capacity=False, interruption="",
                                                   message=stopped)
                    if ok:
                        self._note_hook_resume(reason, result, info)
                        session = result.session_id or session
                        if session:
                            owner, prompt = lease.account.name, CONTINUE_NOTE
                        continue
                    # Unlike a usage limit, the same exit may work again in a moment.
                    self.warnings.append(f"{reason}; on_limit for {lease.account.name} failed: {info['detail']}")
            if retries >= self.runtime_config.capacity_retries:
                return dataclasses.replace(result, message=f"{reason} after {retries} retries: {result.message}")
            retries += 1
            seconds = self.runtime_config.capacity_retry_seconds * 2 ** (retries - 1)
            retry = {"number": retries, "total": self.runtime_config.capacity_retries,
                     "seconds": seconds, "retry_at": time.time() + seconds}
            if reason != "model at capacity":
                retry["reason"] = reason
                self.warnings.append(f"{reason}, retried after {seconds} s: {result.message}")
            message = f"{reason}, retrying in {seconds} s ({retries} of {retry['total']})"
            with open_private(self.folder / "events.jsonl") as events:
                retry["event_offset"] = events.tell()
                self.attempts[-1]["capacity_retry"] = retry
                # Publish metadata before the event. follow authenticates its control line
                # against this offset, rather than trusting worker-supplied event text.
                self.status(state="running", message=message, session_id=result.session_id)
                events.write((json.dumps({"type": "csa.capacity_retry", **retry, "message": message}) + "\n").encode())
            stopped = self._wait_for_capacity(retry["retry_at"])
            if stopped:
                return dataclasses.replace(result, outcome=stopped, at_capacity=False, interruption="",
                                           message=stopped if stopped in (CANCELLED, PAUSED)
                                           else "timed out during capacity retry wait")
            session = result.session_id or session
            if session:
                owner, prompt = lease.account.name, CAPACITY_CONTINUE_NOTE

    def _note_hook_resume(self, reason: str, result: AttemptResult, info: dict[str, Any]) -> None:
        """Count a hook-driven resume and say why it happened, on the job's status and warnings."""

        self.on_limit_retries_used = getattr(self, "on_limit_retries_used", 0) + 1
        message = f"{reason}; on_limit succeeded, resuming"
        if info.get("skipped"):
            message += " (already succeeded after this attempt started; command not run again)"
        elif info.get("output"):
            message += f" (exit 0: {info['output']})"
        else:
            message += " (exit 0)"
        self.warnings.append(message if result.outcome == USAGE_LIMIT else f"{message}. The error was: {result.message}")
        self.status(state="running", message=message, session_id=result.session_id,
                    on_limit_retries_used=self.on_limit_retries_used)

    def _wait_for_capacity(self, retry_at: float) -> str | None:
        last_status = time.monotonic()
        while True:
            stopped = self._stop_outcome()
            if stopped:
                return stopped
            now = time.time()
            if now >= self.deadline:
                return TIMEOUT
            if now >= retry_at:
                return None
            if time.monotonic() - last_status >= STATUS_INTERVAL:
                self.status()
                last_status = time.monotonic()
            time.sleep(min(0.2, retry_at - now, self.deadline - now))

    def _continuation_fallback(self) -> tuple[str, bool, bool] | None:
        """Recovery prompt from the job this one continues: (text, has root task, has previous output).

        Built from whatever parts exist: the root task text always when the chain has it,
        the previous job's output tail only when that job actually wrote a result.
        """

        def continues_of(job_id: str) -> Any:
            try:
                return (read_json(job_dir(job_id) / "status.json", {}) or {}).get("continues")
            except (ValueError, OSError):
                return None

        chain: list[str] = []
        seen: set[str] = set()
        current = continues_of(self.job_id)
        while isinstance(current, str) and current and current not in seen:
            seen.add(current)
            chain.append(current)
            current = continues_of(current)
        if not chain:
            return None
        try:
            original = (read_json(job_dir(chain[-1]) / "spec.json", {}) or {}).get("prompt")
        except (ValueError, OSError):
            original = None
        # result.md exists only when the previous job produced text; its absence
        # must not discard the root task. Read only the tail (CORE-28's _read_tail),
        # never the whole file: the allowance covers trailing whitespace that the
        # strip() below removes, so the last 4000 chars of the stripped text survive.
        tail = _read_tail(job_dir(chain[0]) / "result.md", 4032)
        parts: list[str] = []
        has_task = isinstance(original, str) and bool(original.strip()) and original != self.spec.prompt
        if has_task:
            parts.append(original)
        has_tail = isinstance(tail, str) and bool(tail.strip())
        if has_tail:
            parts.append(f"Its last output was:\n\n<previous_output>\n{tail.strip()[-4000:]}\n</previous_output>")
        if not parts:
            return None
        note = "An earlier job at this task stopped before finishing."
        text = f"{note}\n\n" + "\n\n".join(parts) + f"\n\nFollow-up from the main session:\n\n{self.spec.prompt}"
        return text, has_task, has_tail

    def _no_account_message(self, excluded: set[str]) -> str:
        usage = accounts.load_usage(self.spec.runtime)
        ends = [
            max((end for end in (
                accounts.cooldown_until(usage.get(account.name)),
                accounts.pool_cooldown_until(usage.get(account.name), self.pool.name) if self.pool else None,
            ) if end is not None), default=None)
            for account in self.runtime_config.worker_accounts()
            if account.name not in excluded
        ]
        ends = [end for end in ends if end]
        if ends:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(min(ends)))
            return self._with_rotation_hint(
                f"every {self.spec.runtime} account is at its usage limit; the earliest resets around {when}")
        if time.time() >= self.deadline:
            return self._with_rotation_hint("the job ran out of time before an account was free")
        workers = self.runtime_config.worker_accounts()
        if len(workers) <= 1 and not self.config.max_jobs and not self.runtime_config.max_jobs:
            # One account: its job slots stayed taken by other jobs; another account doesn't exist.
            slots = self.runtime_config.max_jobs_per_account
            return (f"{limits.NAMES.get(self.spec.runtime, self.spec.runtime)}'s {slots} job slot"
                    f"{'s' if slots != 1 else ''} stayed taken by other jobs for {self.queue_seconds // 60} "
                    f"minutes, so this job never started. Start it again when one of them has finished, "
                    f"or raise queue_minutes under [{self.spec.runtime}].")
        return self._with_rotation_hint(
            f"no {self.spec.runtime} account was free within {self.queue_seconds // 60} minutes")

    def _with_rotation_hint(self, message: str) -> str:
        hint = f"Continue on another account: `csa message {self.job_id} --account <name>`."
        return f"{message} {hint}" if message else hint

    def _caller_excluded(self) -> set[str]:
        """Worker accounts matching this session's own login, checked fresh in the runner.

        Mirrors the creation guard's conditions (a top-level start by a session of
        this runtime); a worker-started helper may still use its own account.
        """

        if self.spec.depth != 1:
            return set()
        parent = self.spec.parent if isinstance(self.spec.parent, dict) else {}
        if parent.get("host") != self.spec.runtime and detect_host() != self.spec.runtime:
            return set()
        try:
            return accounts.caller_accounts(self.runtime_config, self.runtime_config.worker_accounts())
        except Exception:
            return set()

    def _log_resume_decision(self, message: str) -> None:
        with open_private(self.folder / "events.jsonl") as events:
            event = {"event_offset": events.tell(), "message": message}
            self.resume_decisions.append(event)
            # As with capacity notices, follow verifies the offset against the runner's status.
            self.status()
            events.write((json.dumps({"type": "csa.resume_decision", **event}) + "\n").encode())

    def _resume_owner(self, owner: str, selection: dict) -> tuple[accounts.Lease | None, tuple[str, float] | None, str]:
        if not self.runtime_config.find(owner):
            return None, None, "owner is unavailable"
        try:
            lease, reset, busy = accounts.acquire(self.runtime_config, pinned=owner, **selection)
        except (spend.SpendLimitError, limits.LimitError):
            return None, None, "owner has no budget"
        if lease is not None or (reset is None and not busy):
            return lease, None, "owner is unavailable"
        if time.time() >= self.resume_cache_until:
            return None, None, "model changed" if self.switching_resume_model else "cache already cold"
        if reset is None:
            return None, ("slot", self.resume_cache_until), ""
        if reset < self.resume_cache_until:
            return None, ("quota", reset), ""
        return None, None, f"{owner} resets after cache expires"

    def _started_on(self) -> set[str]:
        """Accounts this job's worker already ran on: soft spend caps no longer apply to it there."""

        return {attempt["account"] for attempt in self.attempts if not attempt.get("before_start")}

    def _wait_for_account(self, excluded: set[str], prefer: str | None = None,
                          pinned: str | None = None, cache_owner: str | None = None) -> accounts.Lease | None:
        queued_since = time.time()
        last_wait: tuple[str, float] | None = None
        selection = dict(model=self.spec.model, job_id=self.job_id, override=self.spec.override,
                         override_spend=self.spec.override_spend, override_model=self.spec.override_model,
                         started_on=self._started_on())
        while True:
            if self._stop_outcome():
                return None
            slots = limits.acquire_execution_slots(self.config, self.spec.runtime, self.spec.model,
                                                   override=self.spec.override, pinned=self.spec.account,
                                                   exclude=self.spec.excluded_accounts)
            wait = None
            move_reason = "owner is unavailable"
            try:
                lease = None
                if slots is None:
                    all_busy = True
                else:
                    all_busy = False
                    if cache_owner:
                        lease, wait, move_reason = self._resume_owner(cache_owner, selection)
                    if lease is None and wait is None:
                        lease, _earliest, all_busy = accounts.acquire(
                            self.runtime_config, pinned=pinned, exclude=excluded,
                            prefer=prefer, **selection,
                        )
                    if lease is not None:
                        lease.pool_slots.extend(slots)
                        slots = []
            except spend.SpendLimitError as exc:
                self._spend_error = str(exc)
                return None
            except ValueError as exc:
                self.warnings.append(str(exc))
                return None
            finally:
                for handle, _path in slots or []:
                    unlock(handle)
            if lease is not None:
                if self._stop_outcome() or time.time() >= self.deadline:
                    lease.release()
                    return None
                if cache_owner:
                    try:
                        if lease.account.name == cache_owner:
                            self._log_resume_decision(f"resuming on {cache_owner}: owner has room")
                        else:
                            self._log_resume_decision(f"moving to {lease.account.name}: {move_reason}")
                    except BaseException:
                        lease.release()
                        raise
                return lease
            if not all_busy and wait is None:
                return None
            now = time.time()
            if self._stop_outcome() or now - queued_since > self.queue_seconds or now >= self.deadline:
                return None
            if wait is None:
                self.status(state="queued", message="waiting for a free account slot")
                time.sleep(3)
            else:
                kind, until = wait
                if wait != last_wait:
                    reason = f"resets in {math.ceil((until - now) / 60)} min" if kind == "quota" else "slots busy"
                    self._log_resume_decision(f"waiting for {cache_owner}: {reason}, cache still warm")
                    last_wait = wait
                self.status(state="queued", message=f"waiting for {cache_owner}")
                time.sleep(max(0, min(3, until - now, self.deadline - now)))

    def _attempt(
        self,
        lease: accounts.Lease,
        prompt: str,
        session: str | None = None,
        owner: str | None = None,
        fallback_prompt: str | None = None,
    ) -> AttemptResult:
        index = len(self.attempts)
        try:
            budget = spend.reserve(self.runtime_config, lease.account, self.job_id, index,
                                   passes_soft=bool(self.spec.override_spend) or lease.account.name in self._started_on())
        except spend.SpendLimitError as exc:
            return AttemptResult(BUDGET, message=str(exc), before_start=True)
        try:
            with ExitStack() as resources:
                result = self._execute_attempt(resources, lease, prompt, session, owner, fallback_prompt, budget)
        except Exception:
            attempt = self.attempts[index] if len(self.attempts) > index else {}
            spend.settle(self.runtime_config, lease.account, self.job_id, index,
                         AttemptResult(ERROR, before_start=bool(attempt.get("before_start", True))))
            raise
        spend.settle(self.runtime_config, lease.account, self.job_id, index, result)
        return result

    def _execute_attempt(
        self,
        resources: ExitStack,
        lease: accounts.Lease,
        prompt: str,
        session: str | None = None,
        owner: str | None = None,
        fallback_prompt: str | None = None,
        budget: float | None = None,
    ) -> AttemptResult:
        account = lease.account
        attempt: dict[str, Any] = {"account": account.name, "attempted_at": time.time(), "before_start": True}
        if budget is not None:
            attempt["budget_usd"] = budget
        if self.pool:
            attempt["pool"] = self.pool.name
        self.attempts.append(attempt)
        self.models.worker_effort = None
        self.models.worker = None  # a previous attempt can't confirm the model of its replacement
        if self.pool:
            self.status(account=account.name, assigned_account=account.name, pool=self.pool.name)
        if session and owner and owner != account.name:
            source = self.runtime_config.find(owner)
            transfer = getattr(self.runtime, "transfer_session", None)
            moved = bool(source) and transfer is not None and transfer(source, account, session, self.spec.cwd)
            if moved:
                attempt["continued_from"] = owner
            elif self.switching_resume_model:
                message = f"could not copy the conversation from {owner} to {account.name}"
                attempt.update(ended_at=time.time(), outcome=ERROR, message=message)
                return AttemptResult(ERROR, message=message, session_id=session, before_start=True)
            else:
                claims: list[str] = []
                if fallback_prompt and fallback_prompt != prompt:
                    has_task, has_tail = self._fallback_parts
                    if has_task:
                        claims.append("the original task")
                    if has_tail:
                        claims.append("previous output")
                if claims:
                    self.warnings.append(f"could not move the session from {owner}; starting a new one "
                                         f"with {' and '.join(claims)}")
                else:
                    self.warnings.append(f"could not move the session from {owner}; starting a new one")
                session, prompt = None, fallback_prompt or prompt
        spec = dataclasses.replace(self.spec, resume_session=session, max_budget_usd=budget)
        limits = plans.account_limits(self.runtime_config, account, lifted=bool(self.spec.override_model))
        requested = spec.effort or (plans.effort_suffix(spec.model) if self.spec.runtime == "antigravity" else None)
        capped = plans.cap_effort(requested, limits)
        effort_notes = []
        if capped != requested:
            # The account's effort cap holds on failover too, not only at admission.
            note = f"effort lowered from {requested} to {capped} ({account.name}: {limits.max_effort_source})"
            effort_notes.append(note)
        fit_effort = getattr(self.runtime, "fit_effort", None)
        if fit_effort and capped:
            capped, note = fit_effort(self.runtime_config, account, capped,
                                      spec.model or self.runtime_config.default_model, spec.cwd)
            if note:
                effort_notes.append(note)
        self.warnings += [note for note in effort_notes if note not in self.warnings]
        if spec.strict_pins and capped != requested:
            message = f"effort is pinned to {requested}, but {account.name} offers only {capped}"
            attempt.update(ended_at=time.time(), outcome=NO_ACCOUNT, message=message)
            return AttemptResult(NO_ACCOUNT, message=message, session_id=session, before_start=True)
        if not self.spec.override_model and not self.spec.resume_session:
            # Admission judged one account; a queued or failover lease can lower the effort differently.
            message = model_rules.lowered_problem(self.config.model_rules, self.spec.runtime, spec.model, requested, capped,
                                                  f"{account.name}: {limits.max_effort_source or 'what it offers'}")
            if message:
                attempt.update(ended_at=time.time(), outcome=NO_ACCOUNT, message=message)
                return AttemptResult(NO_ACCOUNT, message=message, session_id=session, before_start=True)
        if spec.effort is not None and capped != spec.effort:
            spec = dataclasses.replace(spec, effort=capped)
        if self.spec.runtime == "antigravity" and capped:
            # ACCT-6: agy takes no --effort beside a suffixed model id, so the cap
            # must rewrite the suffix itself or the model still runs at the old level.
            if plans.suffix_cap_problem(spec.model, capped):
                # Admission refuses this; a failover account can still land here.
                # NO_ACCOUNT, not ERROR: this account cannot run the model, but the
                # next one may, so the run loop must fail over instead of ending.
                message = (f"model '{spec.model}' runs at fixed effort above this account's cap "
                           f"({capped}, {account.name}) and cannot be rewritten to a safe model id")
                attempt.update(ended_at=time.time(), outcome=NO_ACCOUNT, message=message)
                return AttemptResult(NO_ACCOUNT, message=message, session_id=session, before_start=True)
            rewritten = plans.replace_effort_suffix(spec.model, capped)
            if rewritten != spec.model:
                # Failover/queued leases never passed admission's check: re-verify the
                # rewritten id against this account's allowed models before launch.
                if not plans.model_allowed(self.runtime_config, limits, rewritten):
                    # NO_ACCOUNT, not ERROR: fail over to an account that allows it.
                    message = (f"model '{rewritten}' (rewritten from '{spec.model}' for this account's "
                               f"effort cap) is not allowed on account '{account.name}'")
                    attempt.update(ended_at=time.time(), outcome=NO_ACCOUNT, message=message)
                    return AttemptResult(NO_ACCOUNT, message=message, session_id=session, before_start=True)
                spec = dataclasses.replace(spec, model=rewritten)
        preflight = getattr(self.runtime, "preflight", None)
        blocked = preflight(self.runtime_config, account) if preflight else None
        if blocked is not None:
            # A problem the runtime can see before starting (e.g. no login yet): end at once.
            blocked.before_start = True
            attempt.update(ended_at=time.time(), outcome=blocked.outcome, message=blocked.message)
            return blocked
        # Ship-gate defect 1: persist what this attempt actually launches with, so
        # follow's identity line compares against the capped/rewritten values
        # instead of the requested ones the spec keeps (ACCT-22). Recorded only
        # once preflight passes: a blocked attempt never launched, so its values
        # must not win follow's identity comparison (L7). Still well before the
        # worker starts and streams events.
        if spec.model:
            attempt["effective_model"] = spec.model
        if capped:
            attempt["effective_effort"] = capped
        try:
            # Decided before the launch is built: the runtime prepares its files for it.
            # A job that should be sandboxed never runs without the sandbox.
            box = sandbox.for_job(self.config.sandbox, self.runtime, spec.access)
        except Exception as exc:  # MxcError, or anything unexpected: the job never runs unsandboxed
            detail = str(exc) if isinstance(exc, sandbox.SandboxError) else f"{type(exc).__name__}: {exc}"
            result = AttemptResult(ERROR, message=f"sandbox: {detail}", session_id=session, before_start=True)
            attempt.update(ended_at=time.time(), outcome=result.outcome, message=result.message)
            return result
        if box is not None:
            spec = dataclasses.replace(spec, sandbox=True, sandbox_backend={"name": box.name, "command": box.command, "probe": box.probe})
            attempt["sandbox"] = box.label
            attempt["sandbox_scope"] = "command"
        prepare_attempt = getattr(self.runtime, "prepare_attempt", None)
        try:
            if prepare_attempt is None:
                setup = self.runtime.prepare(self.runtime_config, account, spec)
            else:
                setup = resources.enter_context(prepare_attempt(self.runtime_config, account, spec))
        except AccountSetupBusy as exc:
            message = f"Antigravity setup for {account.name} is busy: {exc}"
            attempt.update(ended_at=time.time(), outcome=NO_ACCOUNT, message=message)
            return AttemptResult(NO_ACCOUNT, message=message, session_id=session, before_start=True)
        except Exception as exc:  # setup problems must not kill the job silently
            message = f"shared setup for {account.name} failed: {type(exc).__name__}: {exc}"
            if prepare_attempt is not None:
                result = AttemptResult(ERROR, message=message, session_id=session, before_start=True)
                attempt.update(ended_at=time.time(), outcome=result.outcome, message=message)
                return result
            setup = {}
            self.warnings.append(message)
        for key in ("conflicts", "warnings"):
            for message in setup.get(key) or []:
                if message not in self.warnings:
                    self.warnings.append(message)
        try:
            if spec.read_first and spec.runtime != "antigravity":
                from cli_subagents.context import required_context
                prompt = required_context(spec.cwd, spec.read_first) + prompt
            launch = self.runtime.launch(self.runtime_config, account, spec, prompt, setup)
        except Exception as exc:
            result = AttemptResult(ERROR, message=f"could not start the worker: {exc}", session_id=session, before_start=True)
            attempt.update(ended_at=time.time(), outcome=result.outcome, message=result.message)
            return result
        attempt["session_id"] = launch.session_id
        for message in launch.warnings:
            if message not in self.warnings:
                self.warnings.append(message)
        argv, env = launch.argv, launch.env
        parser = self.runtime.new_parser()
        time_limit = max(1.0, min(float(self.spec.timeout_seconds), self.deadline - time.time()))

        events_path = self.folder / "events.jsonl"
        stderr_path = self.folder / f"stderr-{len(self.attempts)}.log"
        stop_reason: str | None = None
        exit_code: int | None = None
        sandbox_failure: str | None = None
        with open_private(events_path) as events, open_private(stderr_path, append=False) as stderr:
            stopped = self._stop_outcome()
            if stopped:
                # Stopped during prep/launch construction: abort before spawning the
                # worker. The caller releases the lease (run()'s finally).
                result = AttemptResult(stopped, message=stopped, session_id=session, before_start=True)
                attempt.update(ended_at=time.time(), outcome=result.outcome, message=result.message)
                return result
            try:
                with worker_process(
                    argv, cwd=self.spec.cwd, env=env, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=stderr,
                    spare=tuple(getattr(self.runtime, "spare_on_exit", ())),
                    spare_seconds=float(getattr(self.runtime, "spare_seconds", 0.0)),
                ) as process:
                    attempt.update(started_at=time.time(), before_start=False)
                    if self._pending_follow_up_ids:
                        self._pending_follow_up_ids = set()
                    started = process_start_time(process.pid)
                    spend.started(self.runtime_config, self.job_id, len(self.attempts) - 1, process.pid, started)
                    try:
                        lease.set_owner(process.pid, started, self.job_id)
                    except OSError as exc:
                        self.warnings.append(f"could not record the worker in its account slot: {exc}")
                    self.status(
                        state="running", account=account.name, child_pid=process.pid, child_started=started,
                        assigned_effort=spec.effort, effort_note="; ".join(effort_notes) or None,
                        session_id=launch.session_id, message=None,
                    )
                    pump_started = time.monotonic()
                    stop_reason = self._pump(process, launch.stdin, parser, account, events, time_limit, stderr_path)
                    # The wait left is bounded by the same time limit: after a timeout or
                    # cancellation stop the worker was already killed, and an exited one
                    # waits instantly, so no fixed extra grace period applies.
                    remaining = time_limit - (time.monotonic() - pump_started)
                    try:
                        exit_code = process.wait(timeout=max(0.0, min(30.0, remaining)))
                    except subprocess.TimeoutExpired:
                        kill_tree(process.pid)
                        exit_code = None
            except OSError as exc:
                if not attempt["before_start"]:
                    raise
                result = AttemptResult(ERROR, message=f"could not start the worker: {exc}", session_id=session,
                                       before_start=True)
                attempt.update(ended_at=time.time(), outcome=result.outcome, message=result.message)
                return result
            finally:
                self.status(child_pid=None, child_started=None)
                # The worker tree is stopped: run the post-command check of every
                # launcher it killed (a timeout or cancel), from its own record.
                # Requests left by a hard-killed launcher contain command data.
                # The integration owns this folder; never leave per-command policies behind.
                if box is not None:
                    try:
                        from cli_subagents.sandbox.launcher import recover
                        recover(self.folder / "sandbox")
                    except Exception as exc:
                        sandbox_failure = f"sandbox: {exc}"
                    for pattern in ("policy-*.json", "command-*.json*"):
                        for pending in (self.folder / "sandbox").glob(pattern):
                            pending.unlink(missing_ok=True)

        stderr_tail = _read_tail(stderr_path, 4000)
        if sandbox_failure:
            result = AttemptResult(ERROR, message=sandbox_failure, text=parser.last_text, session_id=parser.session_id)
        elif stop_reason == CANCELLED:
            result = AttemptResult(CANCELLED, message="cancelled", text=parser.last_text, session_id=parser.session_id)
        elif stop_reason == PAUSED:
            result = AttemptResult(PAUSED, message="paused", text=parser.last_text, session_id=parser.session_id)
        elif stop_reason == EARLY_STOP and self._early is not None:
            result = dataclasses.replace(
                self._early, text=self._early.text or parser.last_text, session_id=self._early.session_id or parser.session_id
            )
            self._early = None
        elif stop_reason == TIMEOUT:
            result = AttemptResult(
                TIMEOUT,
                message=f"stopped after {int(time_limit)} seconds",
                text=parser.last_text,
                session_id=parser.session_id,
            )
        else:
            try:
                result = parser.finish(exit_code, stderr_tail)
            except Exception as exc:
                result = AttemptResult(ERROR, message=f"could not read the result: {exc}", text=parser.last_text)
        if result.session_id is None:
            result.session_id = launch.session_id
        if stop_reason:
            # A result may have arrived before a hung CLI was cancelled or timed
            # out. Preserve its reported cost while keeping the stop outcome.
            try:
                reported = parser.finish(exit_code, stderr_tail)
                result.cost_usd, result.usage = reported.cost_usd, reported.usage
            except Exception:
                pass
        if self.spec.strict_pins and (error := self.models.pin_error()):
            result = dataclasses.replace(result, outcome=ERROR, message=error, text="", at_capacity=False, interruption="")
        if result.outcome == CANCELLED and self._stop_outcome() == PAUSED:
            result = dataclasses.replace(result, outcome=PAUSED, message="paused")
        attempt.update(
            ended_at=time.time(),
            outcome=result.outcome,
            message=result.message,
            exit_code=exit_code,
            session_id=result.session_id,
            cost_usd=result.cost_usd,
            num_turns=result.num_turns,
        )
        if result.cost_usd is not None and openrouter.api_key(account):
            # Claude Code prices models it doesn't know far too high; OpenRouter's own figure is the bill.
            attempt.update(cost_usd=None, claude_code_estimate_usd=result.cost_usd)
            result.cost_usd = None
        self.status(progress=parser.progress(), init=getattr(parser, "init", None))
        return result

    def _pump(
        self, process: subprocess.Popen, stdin_text: str, parser: Any, account: Account, events, time_limit: float,
        stderr_path: Any = None,
    ) -> str | None:
        """Feed the prompt, stream events until the worker exits; return a stop reason or None."""

        assert process.stdin is not None and process.stdout is not None
        stdin = process.stdin

        def writer() -> None:
            # A separate thread: a worker that doesn't read its stdin must not block the
            # timeout and cancel checks below.
            try:
                stdin.write(stdin_text.encode("utf-8"))
            except (OSError, ValueError):
                pass
            finally:
                try:
                    stdin.close()
                except (OSError, ValueError):
                    pass

        threading.Thread(target=writer, daemon=True).start()
        lines: queue.Queue[bytes | None] = queue.Queue()

        def reader() -> None:
            try:
                for raw in process.stdout:  # type: ignore[union-attr]
                    lines.put(raw)
            except (OSError, ValueError):
                pass
            lines.put(None)

        threading.Thread(target=reader, daemon=True).start()
        started = time.monotonic()
        last_status = 0.0
        check_stderr = getattr(self.runtime, "check_stderr", None) if stderr_path is not None else None
        stderr_offset = 0
        stderr_recent = ""
        eof = False
        while True:
            if eof:
                raw = b""
                time.sleep(0.05)
            else:
                try:
                    raw = lines.get(timeout=0.5)
                except queue.Empty:
                    raw = b""
                if raw is None:
                    # Stdout closed while the process may still run (a worker that closes
                    # its output and keeps going). EOF alone ends nothing: keep watching
                    # the exit, the deadline and cancellation below.
                    eof = True
                    raw = b""
            if check_stderr is not None:
                # Some CLIs print a problem on stderr and then wait (agy asks for a login code
                # until its timeout). The runtime decides from the new stderr text whether to stop.
                stderr_offset, fresh = _read_from(stderr_path, stderr_offset)
                if fresh:
                    stderr_recent = (stderr_recent + fresh)[-STDERR_WINDOW:]
                    try:
                        early = check_stderr(stderr_recent, account)
                    except Exception:
                        early = None
                    if early is not None:
                        self._early = early
                        kill_tree(process.pid)
                        # Output the worker already wrote must still reach the parser.
                        pending = [raw] if raw else []
                        remaining = time_limit - (time.monotonic() - started)
                        self._drain(lines, pending, parser, account, events,
                                    min(EARLY_DRAIN_SECONDS, max(0.0, remaining)))
                        return EARLY_STOP
            if raw:
                events.write(raw if raw.endswith(b"\n") else raw + b"\n")
                events.flush()
                self._handle_line(raw, parser, account)
            if self.spec.strict_pins and self.models.pin_error() and process.poll() is None:
                kill_tree(process.pid)
                return ERROR
            if process.poll() is not None:
                # The worker exited, whatever stdout is doing (a descendant can inherit
                # the pipe and keep it busy). Polling is independent of stdout traffic:
                # parse what is already queued, bounded by the time left, and let the
                # caller judge the worker's own exit code.
                remaining = time_limit - (time.monotonic() - started)
                if remaining > 0:
                    self._drain(lines, [], parser, account, events,
                                min(EARLY_DRAIN_SECONDS, remaining))
                return None
            if time.monotonic() - last_status > STATUS_INTERVAL:
                last_status = time.monotonic()
                fields: dict[str, Any] = {}
                session = getattr(parser, "session_id", None)
                if session and self.attempts and self.attempts[-1].get("session_id") != session:
                    # Saved while the worker runs: a runner that dies with the machine still
                    # leaves the conversation id behind, so the job can be continued.
                    self.attempts[-1]["session_id"] = session
                    fields["session_id"] = session
                self.status(state="running", account=account.name, progress=parser.progress(),
                            init=getattr(parser, "init", None), **fields)
            stopped = self._stop_outcome()
            if stopped:
                kill_tree(process.pid)
                return stopped
            if time.monotonic() - started > time_limit:
                kill_tree(process.pid)
                return TIMEOUT

    def _drain(self, lines: "queue.Queue[bytes | None]", pending: list[bytes], parser: Any, account: Account, events,
               seconds: float | None = None) -> None:
        """Parse `pending` and what is queued, until the pipe closes or `seconds` pass (default EARLY_DRAIN_SECONDS)."""

        deadline = time.monotonic() + max(0.0, EARLY_DRAIN_SECONDS if seconds is None else seconds)
        while True:
            for raw in pending:
                events.write(raw if raw.endswith(b"\n") else raw + b"\n")
                events.flush()
                self._handle_line(raw, parser, account)
            pending = []
            if time.monotonic() >= deadline:
                # A producer that never pauses would otherwise keep this loop fed past
                # the cap: a ready item makes every queue wait return at once.
                return
            try:
                raw = lines.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                return
            if raw is None:
                return
            if raw:
                pending = [raw]

    def _handle_line(self, raw: bytes, parser: Any, account: Account) -> None:
        try:
            event = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(event, dict):
                return
            usage = parser.feed(event)
            if usage:
                accounts.record_rate_limit_event(self.spec.runtime, account.name, usage)
            if self.models.observe(event):
                wrong = ran_model.problem(self.spec.model, self.models.mismatch)
                if wrong and wrong not in self.warnings:
                    self.warnings.append(wrong)
                self.status()
        except Exception:
            # One malformed event must not end the job or orphan the worker.
            return


def _read_tail(path: Any, max_chars: int) -> str:
    """The last `max_chars` characters of a file, read from the end without loading it all."""

    if max_chars <= 0:
        return ""  # [-0:] would be the whole text, not an empty tail
    try:
        size = os.path.getsize(path)
        # A UTF-8 character is at most 4 bytes; the extra 4 cover a character cut at the boundary.
        start = max(0, size - (max_chars * 4 + 4))
        with open(path, "rb") as handle:
            handle.seek(start)
            data = handle.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")[-max_chars:]


def _read_from(path: Any, offset: int) -> tuple[int, str]:
    """New text in a file from `offset` on, and the new offset."""

    try:
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read(1_000_000)
    except OSError:
        return offset, ""
    return offset + len(data), data.decode("utf-8", errors="replace")


def main(job_id: str) -> int:
    try:
        runner = Runner(job_id)
    except Exception as exc:
        mark_pending(job_id)
        update_status(job_id, state="done", outcome=ERROR, message=f"runner could not start: {exc}", finished_at=time.time())
        return 1
    try:
        return runner.run()
    except Exception as exc:
        runner.warnings.append(f"{type(exc).__name__}: {exc}")
        return runner.finish(ERROR, f"runner failed: {type(exc).__name__}: {exc}")
