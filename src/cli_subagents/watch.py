"""`csa watch`: the heartbeat a manager runs in the background for one job.

Made for a background shell task (Claude Code's `run_in_background`): the
manager is told when the command exits, so it exits exactly when the manager
must act, and stays quiet otherwise. No model calls.

* While the job runs: one short neutral line every `every` seconds (default
  300; 0 for none), built from tool events, never from the worker's words:
  ``[csa] 12m 5s · DeepSeek: 42 steps, running tests``.
* It exits when the job finishes, fails or is cancelled, or when the worker asks
  the manager a question it hasn't been shown yet, and then prints a short,
  capped summary: the outcome, the question or the start of the result, and the
  exact command to answer, read the rest or continue.
* It never exits early while the job runs: no deadline unless `max_wait` is
  given (for hosts whose background tasks have a time limit), and a transient
  file error never ends it.

The result it prints counts as delivered (like `subagent_result`), so the
wake-up hook and the pending notice stay silent for it. A question it prints
counts as shown to the manager, so another watcher doesn't stop on it again.
"""

from __future__ import annotations

import sys
import time
from typing import Any, TextIO

from cli_subagents import jobs, messages, ran_model
from cli_subagents.accounts import account_text
from cli_subagents.follow import (
    RUNTIME_LABELS, Activity, decode, describer_for, duration, first_line, model_name, read_lines, short,
)
from cli_subagents.fsutil import read_text
from cli_subagents.runtimes.base import CANCELLED, PAUSED, SUCCESS

POLL_SECONDS = 2.0
MAX_POLL_SECONDS = 5.0
DEFAULT_EVERY = 300.0
RESULT_CHARS = 1500
QUESTION_CHARS = 1500
NOTE_CHARS = 300
MAX_NOTES = 3


class Watcher:
    wrong_model: str | None = None  # the line about another model than asked for

    def __init__(self, job_id: str, *, every: float = DEFAULT_EVERY, max_wait: float | None = None,
                 result_chars: int = RESULT_CHARS, out: TextIO | None = None) -> None:
        self.asked = job_id
        self.job_id = jobs.latest_continuation(job_id)
        self.every = max(0.0, float(every or 0))
        self.max_wait = None if max_wait is None else max(0.0, float(max_wait))
        self.result_chars = max(200, int(result_chars))
        self.out = out
        self.spec = jobs.read_spec(self.job_id)
        self.name = model_name(self.spec.model, self.spec.runtime)
        self.activity = Activity(self.spec.runtime, self.spec.cwd)
        self.describer = describer_for(self.spec.runtime)
        self.position = 0
        self.status: dict[str, Any] = {}
        self.notes: list[dict[str, Any]] = []

    # Output

    def emit(self, *lines: str) -> None:
        stream = self.out or sys.stdout
        for line in lines:
            stream.write(line + "\n")
        stream.flush()

    def elapsed(self) -> str:
        started = self.status.get("started_at") or self.status.get("created_at") or self.spec.created
        end = self.status.get("finished_at") or time.time()
        try:
            return duration(float(end) - float(started))
        except (TypeError, ValueError):
            return "0s"

    # Reading

    def read_events(self, final: bool = False) -> None:
        self.wrong_model = self.wrong_model or ran_model.problem(self.spec.model, self.status.get("mismatched_model"))
        lines, self.position = read_lines(self.spec_folder / "events.jsonl", self.position, final)
        for offset, raw in lines:
            event = decode(raw)
            if event is None:
                continue
            try:
                output = self.describer.describe(event, offset)
            except Exception:
                output = []
            self.activity.observe(event, output)
            self.wrong_model = self.wrong_model or ran_model.problem(self.spec.model, ran_model.reported(event))
        self.activity.steps.clear()  # only the step count and the latest step are used here

    @property
    def spec_folder(self):
        return jobs.job_dir(self.job_id)

    def new_questions(self) -> list[dict[str, Any]]:
        """Open questions the manager hasn't been shown yet, oldest first.

        They and the unseen notes are marked shown, and nothing else: an entry is marked only
        when this watch prints it, so no question is lost to another reader.
        """

        if not messages.has_new_for_host(self.job_id):
            return []
        open_ids = {item["id"] for item in messages.open_questions(self.job_id)}
        delivered = messages.delivered(self.job_id)
        unseen = [item for item in messages.outbox(self.job_id) if item.get("id") not in delivered]
        fresh = [item for item in unseen if item.get("id") in open_ids]
        if not fresh:
            return []
        self.notes = [item for item in unseen if item.get("kind") != "question"]
        messages.mark_delivered(self.job_id, {str(item["id"]) for item in fresh + self.notes})
        return fresh

    # Lines

    def heartbeat(self) -> None:
        state = self.status.get("state")
        if state == "queued":
            detail = first_line(self.status.get("message") or "waiting for a free slot", 160)
            self.emit(f"[csa] {self.elapsed()} · queued: {detail}")
            return
        steps = self.activity.total
        doing = self.activity.title(self.name).split(": ", 1)[-1] if steps else "working"
        self.emit(f"[csa] {self.elapsed()} · {self.name}: {steps} step{'s' if steps != 1 else ''}, {doing}")

    def start_line(self) -> None:
        runtime = RUNTIME_LABELS.get(self.spec.runtime, self.spec.runtime)
        parts = [f"[csa] watching job {self.job_id}", runtime, "requested " + (self.spec.model or "default model")]
        if effort := self.status.get("assigned_effort") or self.spec.effort:
            parts.append(f"effort {effort}")
        account = self.status.get("account") or self.status.get("assigned_account") or self.spec.account
        if account:
            parts.append(account_text(self.spec.runtime, account))
        if self.status.get("effort_note"):
            parts.append(self.status["effort_note"])
        self.emit(" · ".join(parts))
        if self.job_id != self.asked:
            self.emit(f"[csa] job {self.asked} was continued by {self.job_id}; watching that one")
        self.emit(f"[csa] peek: csa peek {self.job_id} · message: csa message {self.job_id} \"<text>\"")

    def notes_lines(self, notes: list[dict[str, Any]]) -> list[str]:
        if not notes:
            return []
        lines = [f"Notes from the worker ({len(notes)}):"]
        for item in notes[-MAX_NOTES:]:
            lines.append("  - " + short(item.get("text"), NOTE_CHARS))
        if len(notes) > MAX_NOTES:
            lines.append(f"  ({len(notes) - MAX_NOTES} earlier note(s): csa peek {self.job_id})")
        return lines

    # Endings

    def finished(self) -> int:
        job = self.job_id
        self.read_events(final=True)
        if self.wrong_model:
            wrong = ran_model.problem(self.spec.model, self.status.get("mismatched_model"), stopped=True)
            outcome = self.status.get("outcome")
            label = "DONE" if outcome == SUCCESS else (outcome or "stopped").upper()
            self.emit(f"[csa] {label} · result rejected · job {job} · {self.elapsed()}",
                      f"[csa] {wrong or self.wrong_model}.")
            jobs.claim_delivery(job)
            return 1
        open_ids = {item["id"] for item in messages.open_questions(job)}
        unseen = messages.take_for_host(job)
        notes = [item for item in unseen if item.get("kind") != "question"]
        unanswered = [item for item in unseen if item.get("id") in open_ids]
        result = jobs.read_result(job, self.result_chars)
        jobs.claim_delivery(job)  # the manager reads it here: no wake-up hook or pending notice for it
        outcome = self.status.get("outcome") or "error"
        text = str(result.get("result") or "").strip()
        total = len(read_text(jobs.job_dir(job) / "result.md")) if result.get("result_truncated") else len(text)
        steps = self.activity.total
        if outcome == SUCCESS:
            account = self.status.get("account") or "-"
            head = (f"[csa] DONE · success · job {job} · {self.elapsed()} · {steps} step{'s' if steps != 1 else ''}"
                    f" · account {account}")
        elif outcome == PAUSED:
            head = f"[csa] PAUSED · job {job} · {self.elapsed()}"
        elif outcome == CANCELLED:
            head = f"[csa] CANCELLED · job {job} · {self.elapsed()}"
        else:
            message = first_line(self.status.get("message") or "", 300)
            head = f"[csa] FAILED · {outcome} · job {job} · {self.elapsed()}" + (f" · {message}" if message else "")
        lines = [head]
        if self.spec.model and self.status.get("model_check") == "unverified":
            lines.append("[csa] Model unverified. The request and worker report could not be compared.")
        if text:
            label = f" (first {self.result_chars} of {total} characters)" if result.get("result_truncated") else ""
            lines += [f"===== RESULT{label} =====", text, "===== END RESULT ====="]
        lines += self.notes_lines(notes)
        for item in unanswered[-MAX_NOTES:]:
            lines.append(f"Unanswered question [{item.get('id')}]: " + short(item.get("text"), NOTE_CHARS))
        if outcome == SUCCESS:
            if result.get("result_truncated"):
                lines.append(f"Read it all: csa result {job} --max-chars 80000")
            lines.append(f"If local rules allow the same conversation: csa message {job} --watch \"<text>\" (in the background)")
        elif outcome == PAUSED:
            lines.append(f"If local rules allow resuming: csa resume {job} --watch (in the background). "
                         f"Afterwards csa watch {job} re-attaches to the newest job of its chain.")
        elif jobs.resume_point(job) is not None:
            lines.append(f"Unless local rules require a fresh worker, continue it (it keeps its conversation): "
                         f"csa message {job} --watch \"<follow-up>\" (in the background). Peek first: csa peek {job}")
        elif jobs._never_ran(self.status):
            lines.append("Its worker never started a conversation, so nothing ran: start the task again as a new job.")
        else:
            lines.append("Its worker stopped before reporting a session to continue, so work may already have happened: "
                         f"peek first (`csa peek {job}`) before starting the task again as a new job.")
        self.emit(*lines)
        return 0 if outcome == SUCCESS else 1

    def question(self, records: list[dict[str, Any]]) -> int:
        """Print the newest question in full and earlier unanswered ones briefly (a worker that gave up
        waiting may have asked again)."""

        record = records[-1]
        job, question_id = self.job_id, str(record.get("id") or "")
        text = str(record.get("text") or "").strip()
        if len(text) > QUESTION_CHARS:
            text = text[: QUESTION_CHARS - 3] + "..."
        lines = [f"[csa] QUESTION · job {job} · id {question_id} · {self.elapsed()}",
                 "===== QUESTION =====", text, "===== END QUESTION ====="]
        for earlier in records[-1 - MAX_NOTES:-1]:
            lines.append(f"Earlier unanswered question [{earlier.get('id')}]: " + short(earlier.get("text"), NOTE_CHARS))
        lines += self.notes_lines(self.notes)
        lines += [f"Answer and keep watching (in the background): csa message {job} --reply-to {question_id} --watch "
                  "\"<answer>\" (or --text-file PATH)",
                  "The worker waits for the answer, 10 minutes by default, then carries on with its own judgment."]
        self.emit(*lines)
        return 0

    def model_shown(self) -> bool:
        """Whether a watch of this job returned for its model before; notes it when not, so it happens once a job."""

        try:
            with open(self.spec_folder / "wrong-model-shown", "x"):
                return False
        except OSError:
            return True

    def other_model(self) -> int:
        """Return at once: a caller reads a background watch only when it ends, and the job may run for hours."""

        self.emit(f"[csa] {self.wrong_model}.",
                  f"[csa] STILL RUNNING · job {self.job_id} · {self.elapsed()} · cancel it: csa cancel {self.job_id} · "
                  f"only if your user wants this model: csa watch {self.job_id}")
        return 0

    def still_running(self) -> int:
        self.emit(f"[csa] STILL RUNNING · job {self.job_id} · {self.elapsed()} · watch again: csa watch {self.job_id}")
        return 0

    # Main loop

    def run(self) -> int:
        self.status = jobs.read_status(self.job_id)
        self.start_line()
        started = time.monotonic()
        last_beat = started
        # Back off while nothing changes (2s, 4s, then MAX_POLL_SECONDS); any
        # status field change or new event resets the next sleep to
        # POLL_SECONDS, so a finish or question is seen within MAX_POLL_SECONDS.
        delay = POLL_SECONDS
        previous = {key: value for key, value in self.status.items() if key != "updated_at"}
        while True:
            changed = False
            try:
                position_before = self.position
                self.status = jobs.read_status(self.job_id)
                if self.status.get("state") not in jobs.ACTIVE_STATES:
                    return self.finished()
                current = {key: value for key, value in self.status.items() if key != "updated_at"}
                changed = current != previous
                previous = current
                self.read_events()
                changed = changed or self.position != position_before
                if self.wrong_model and not self.model_shown():
                    return self.other_model()
                questions = self.new_questions()
                if questions:
                    return self.question(questions)
            except OSError:
                pass  # a file being replaced or locked for a moment; the next poll reads it
            now = time.monotonic()
            if self.max_wait is not None and now - started >= self.max_wait:
                return self.still_running()
            if self.every and now - last_beat >= self.every:
                last_beat = now
                self.heartbeat()
            if changed:
                delay = POLL_SECONDS
            sleep_for = delay
            if self.max_wait is not None:
                sleep_for = min(sleep_for, max(0.0, self.max_wait - (now - started)))
            time.sleep(sleep_for)
            delay = min(delay * 2, MAX_POLL_SECONDS)  # the next sleep grows unless that poll sees a change


def watch(job_id: str, *, every: float = DEFAULT_EVERY, max_wait: float | None = None,
          result_chars: int = RESULT_CHARS, out: TextIO | None = None) -> int:
    """Wait for one job quietly; return when it ends or asks something (see the module docstring)."""

    return Watcher(job_id, every=every, max_wait=max_wait, result_chars=result_chars, out=out).run()
