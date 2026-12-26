"""Whether a job really runs on the model it was started with.

Claude Code and Antigravity name the model in their events. When it is another one than the start named, csa says so
in the watcher's lines, in peek and in the job's warnings. Only strict pins stop the job on a mismatch.
Codex and OpenCode don't report a model in their event streams. A request alone is unverified.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from cli_subagents.runtimes.base import EFFORT_SUFFIX_RE


def reported(event: dict[str, Any]) -> str | None:
    """The model the worker itself runs on, as this event names it. A subagent of the worker may use another one."""

    if event.get("parent_tool_use_id"):
        return None
    if event.get("type") == "system" and event.get("subtype") == "init":
        model = event.get("model")
    elif event.get("type") == "assistant":
        message = event.get("message")
        model = message.get("model") if isinstance(message, dict) else None
    elif event.get("type") == "stream_event":
        part = event.get("event")
        if not isinstance(part, dict) or part.get("type") != "message_start":
            return None
        message = part.get("message")
        model = message.get("model") if isinstance(message, dict) else None
    elif event.get("event") == "init":
        init = event.get("init")
        model = init.get("model") if isinstance(init, dict) else None
    else:
        return None
    # Claude Code writes its own notices, such as a usage limit, as messages of the model "<synthetic>".
    return model_id(model)


def model_id(value: Any) -> str | None:
    """Ignore notices and malformed IDs. Don't turn arbitrary text into a match by deleting characters."""

    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9._:/@+-]+(?:\[[a-zA-Z0-9]+\])?", value.strip()):
        return value.strip()
    return None


def problem(asked: str | None, ran: str | None, *, stopped: bool = False) -> str | None:
    """The line to show when another model runs than the start named. An alias such as `opus` names no version: no line."""

    def plain(model: str) -> str:
        name = re.sub(r"\[[^\]]*\]$", "", model.strip().lower())  # "[1m]"
        return EFFORT_SUFFIX_RE.sub("", name)  # part of Antigravity's IDs; csa itself may lower the effort and says so

    if not asked or not ran or not re.search(r"\d", plain(asked)):
        return None
    if re.fullmatch(re.escape(plain(asked)) + r"(-\d{8})?", plain(ran)):  # a dated ID is the same model
        return None
    action = "Don't use its result. Tell your user" if stopped else "Cancel this job, don't use its result, and tell your user"
    return f"WRONG MODEL: {ran} runs, but the start asked for {asked}. {action}"


@dataclass
class ModelReport:
    """Keep the latest worker ID and the first mismatch, even if a later answer switches back."""

    requested: str | None
    worker: str | None = None
    mismatch: str | None = None
    requested_effort: str | None = None
    worker_effort: str | None = None
    effort_mismatch: str | None = None

    def pin_error(self) -> str | None:
        if self.mismatch:
            return problem(self.requested, self.mismatch, stopped=True)
        if self.effort_mismatch:
            return f"Worker reported effort {self.effort_mismatch}, but pinned effort is {self.requested_effort}"
        return None

    def observe(self, event: dict[str, Any]) -> bool:
        model = reported(event)
        if not model or model == self.worker:
            return False
        self.worker = model
        if event.get("event") == "init":
            match = EFFORT_SUFFIX_RE.search(model)
            self.worker_effort = match.group(1) if match else None
            if self.requested_effort and self.worker_effort and self.worker_effort != self.requested_effort:
                self.effort_mismatch = self.effort_mismatch or self.worker_effort
        if not self.mismatch and problem(self.requested, model):
            self.mismatch = model
        return True

    def fields(self) -> dict[str, Any]:
        check = "unverified"
        if self.mismatch or problem(self.requested, self.worker):
            check = "mismatch"
        elif self.requested and self.worker and re.search(r"\d", self.requested.partition("[")[0]):
            check = "match"
        effort_check = "unverified"
        if self.effort_mismatch:
            effort_check = "mismatch"
        elif self.requested_effort and self.worker_effort:
            effort_check = "match"
        return {"worker_model": self.worker, "mismatched_model": self.mismatch, "model_check": check,
                "worker_effort": self.worker_effort, "effort_check": effort_check}
