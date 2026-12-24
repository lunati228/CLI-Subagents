"""Whether a job really runs on the model it was started with.

Claude Code and Antigravity name the model in their events. When it is another one than the start named, csa says so
in the watcher's lines, in peek and in the job's warnings. It never stops the job: that is the caller's decision.
Codex and OpenCode don't report a model, so nothing is said there.
"""

from __future__ import annotations

import re
from typing import Any

from cli_subagents.runtimes.base import EFFORT_SUFFIX_RE


def reported(event: dict[str, Any]) -> str | None:
    """The model the worker itself runs on, as this event names it. A subagent of the worker may use another one."""

    if event.get("type") == "system" and event.get("subtype") == "init":
        model = event.get("model")
    elif event.get("type") == "assistant" and not event.get("parent_tool_use_id"):
        message = event.get("message")
        model = message.get("model") if isinstance(message, dict) else None
    elif event.get("event") == "init":
        init = event.get("init")
        model = init.get("model") if isinstance(init, dict) else None
    else:
        return None
    # Claude Code writes its own notices, such as a usage limit, as messages of the model "<synthetic>".
    return model if isinstance(model, str) and model.strip() and not model.startswith("<") else None


def problem(asked: str | None, ran: str | None) -> str | None:
    """The line to show when another model runs than the start named. An alias such as `opus` names no version: no line."""

    def plain(model: str) -> str:
        name = re.sub(r"\[[^\]]*\]$", "", model.strip().lower())  # "[1m]"
        return EFFORT_SUFFIX_RE.sub("", name)  # part of Antigravity's IDs; csa itself may lower the effort and says so

    if not asked or not ran or not re.search(r"\d", asked):
        return None
    if re.fullmatch(re.escape(plain(asked)) + r"(-\d{8})?", plain(ran)):  # a dated ID is the same model
        return None
    return f"WRONG MODEL: {ran} runs, but the start asked for {asked}. Cancel this job, don't use its result, and tell your user"
