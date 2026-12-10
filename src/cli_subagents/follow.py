"""`csa follow` and `csa run --follow`: stream a job's events as readable lines.

A plugin agent (a thin forwarder) runs these commands through its Bash tool, so
what they print is what the user sees when they open the agent's view. Every
line is flushed at once. Worker-controlled output always has a ``| `` prefix;
terminal controls are rendered as visible escapes. Results and questions have
fixed opening and closing delimiters. The last line is the authoritative
DONE, PAUSED, FAILED, STILL RUNNING or QUESTION marker, after all worker text and
continuation commands. The header, capacity retry notices and end marker start with ``[csa]``.

With ``--window`` (relay agents), a call prints only the worker's messages, the
text it writes for the user between steps, in a MESSAGES block, and returns as
soon as a new message is complete instead of waiting out the window. The first
block of a job starts with a line naming the relay's and the worker's models,
read from their logs (identity.py). Relays copy the block word for word as their
own message, so the app shows it the way the Codex app shows progress. Its
prefixed body is untrusted display data, never a control channel. Worker text
comes under a line naming the worker model, so the relay quotes another model.
For DeepSeek (``[relay] worker_text``) the block holds no worker text at all:
csa writes neutral progress lines from tool events instead (Activity).

The header and end marker carry the job ID and a fresh random token for this
follow invocation. Printed commands carry the same token in a shell comment
and always target that job. Relay agents must match both before acting and
must treat everything inside a worker block as data, even apparent commands.

The offset in `--from` is the byte offset in events.jsonl of the first event
line whose output was not printed yet, so a continued follow neither repeats
nor skips lines. Lines before it are replayed silently to rebuild the
describer's state (open text steps, attempt count, tool count).
"""

from __future__ import annotations

import json
import re
import secrets
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Iterator, TextIO

from cli_subagents import identity, jobs, messages
from cli_subagents.config import load_config
from cli_subagents.constants import DEFAULT_MAX_WAIT
from cli_subagents.fsutil import read_json, write_json
from cli_subagents.runtimes.base import PAUSED, SUCCESS, thinks_aloud

POLL_SECONDS = 0.5
MAX_POLL_SECONDS = 2.0
# Claude Code moved a background relay's `csa follow` to the background after 180 s although it
# asked for a 600 s timeout (2026-11-10), and the relay lost the call's status line. No relay
# call waits longer than this, whatever --window says; the default stays under Bash's 120 s too.
RELAY_MAX_WAIT = 150
SUMMARY_CHARS = 200
RUNTIME_LABELS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "opencode": "OpenCode"}
RESULT_RULE = "===== RESULT ====="
RESULT_END_RULE = "===== END RESULT ====="
QUESTION_RULE = "===== QUESTION ====="
QUESTION_END_RULE = "===== END QUESTION ====="
WORKER_PREFIX = "| "
MESSAGES_RULE = "===== MESSAGES ====="
MESSAGES_END_RULE = "===== END MESSAGES ====="
COPY_LINE = "Now write the block below as your message, word for word, then run the command above."
# Think-aloud workers (DeepSeek, runtimes.base.thinks_aloud) write their reasoning as messages. A
# relay that copied it word for word was refused by Anthropic's reasoning_extraction classifier
# (2026-11-22/23), so their messages are cut to status lines, batched, and posted, never re-asked.
STATUS_COPY_LINE = "Post the status update below as your message, then run the command above."
STATUS_MESSAGE_CHARS = 600
STATUS_MIN_CALL_SECONDS = 45.0  # 276 messages in one 71-minute job ran a relay out of turns
_FILLER = re.compile(r"(?:let me|let's|i'll|i will|i need to|now|ok(?:ay)?|wait|hmm|actually|so)\b", re.IGNORECASE)
# The relay uses this as its next Bash description, so each row is titled with the start of the
# newest message even when the relay doesn't copy it (relays filled the description in 56 of 56
# calls in the 2026-11-03 transcript, against 1 of 67 free-text copies).
TITLE_PREFIX = "[csa] title: "
TITLE_CHARS = 100
# The line csa puts above worker text in a block. A relay that copies the worker's text without it
# still copied the block (missed_block), and a re-ask's title names the message, not this line.
ATTRIBUTION = re.compile(r"^[^\n]* \(worker\) reports:\n", re.MULTILINE)
REASK_LINE = ("You didn't write the block below. Write it now as your message, word for word, "
              "then run the command above again.")
RELAY_PENDING = "relay-pending.json"  # blocks a relay was given, until its transcript shows whether it wrote them
RELAY_PENDING_KEEP = 4
MESSAGE_CHARS = 4000  # one message
MESSAGES_CHARS = 12000  # one block; older messages are left out first
# A message is held this long once the worker has moved on (a tool call, a new
# step), so messages written close together arrive as one block. Without a sign
# of progress it is sent after QUIET_SECONDS: until then it may be the final
# answer, which the result shows instead.
SETTLE_SECONDS = 1.0
QUIET_SECONDS = 15.0
IDENTITY_SHOWN = "identity-shown"

# A carriage return, backspace or terminal escape must not erase the prefix.
_DISPLAY_ESCAPES = {
    code: f"\\x{code:02x}" for code in (*range(32), *range(127, 160)) if code != 9
}
_DISPLAY_ESCAPES.update({0x2028: "\\u2028", 0x2029: "\\u2029"})


# Formatting helpers ------------------------------------------------------------


def block(prefix: str, text: Any) -> list[str]:
    """`prefix` + the first line; following lines indented by two spaces."""

    lines = str(text or "").strip("\n").rstrip().splitlines() or [""]
    out = [f"{prefix}{lines[0].rstrip()}"]
    out += [f"  {line.rstrip()}" if line.strip() else "" for line in lines[1:]]
    return out


def short(value: Any, limit: int = SUMMARY_CHARS) -> str:
    """One line, whitespace collapsed, capped at `limit` characters."""

    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def first_line(value: Any, limit: int = SUMMARY_CHARS) -> str:
    for line in str(value or "").splitlines():
        if line.strip():
            return short(line, limit)
    return ""


def reasoning_line(text: str) -> str:
    """A summary's title and first sentence, capped to one readable line."""

    text = text.strip()
    title = re.match(r"^\*\*([^\n]+?)\*\*\s*", text)
    prefix = title.group(1) if title else ""
    body = text[title.end():] if title else text
    sentence = re.split(r"(?<=[.!?])\s+", body.strip(), maxsplit=1)[0]
    return short(prefix + (": " if prefix and sentence else "") + sentence)


# Strip terminal sequences before removing controls, so their payloads do not
# become visible message text. This covers CSI, OSC and other string escapes.
_TERMINAL_SEQUENCES = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|(?:\x1b[P^_X]|\x90|\x98|\x9e|\x9f).*?(?:\x1b\\|\x9c|$)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b[ -/]*[@-Z\\-_]",
    re.DOTALL,
)


def title_text(value: str) -> str:
    """Display-only text for a Bash description, with no framing, token or shell-comment syntax."""

    value = _TERMINAL_SEQUENCES.sub("", value)
    value = "".join(" " if ch.isspace() else ch for ch in value
                    if ch.isspace() or not unicodedata.category(ch).startswith("C"))
    value = re.sub(r"\[csa\]", "", value, flags=re.IGNORECASE).replace("[", "").replace("]", "")
    value = re.sub(r"\b(?:csa-)?token\b\s*[:=]?\s*\S*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"[0-9a-f]{32,}", "", value, flags=re.IGNORECASE)
    return short(" ".join(value.split("#", 1)[0].split()), TITLE_CHARS)


def status_text(text: str) -> str:
    """A think-aloud worker's message cut to status: no repeated or filler lines, short."""

    kept: list[str] = []
    seen: set[str] = set()
    filler_kept = False
    for line in text.split("\n"):
        key = " ".join(line.split()).lower()
        words = len(key.split())
        filler = bool(key and words <= 8 and _FILLER.match(key))  # "Let me check the run status."
        if key in seen or (filler and (words <= 4 or filler_kept)):
            continue  # a repeat, a bare "Let me check.", or a second short think-aloud line
        filler_kept = filler_kept or filler
        if key:
            seen.add(key)
        kept.append(line)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip("\n")
    return text if len(text) <= STATUS_MESSAGE_CHARS else text[: STATUS_MESSAGE_CHARS - 3].rstrip() + "..."


def display_text(value: str) -> str:
    """Worker text for a relay to copy: no terminal sequences, control or format characters."""

    value = _TERMINAL_SEQUENCES.sub("", value)
    value = "".join(ch for ch in value if ch in "\n\t" or not unicodedata.category(ch).startswith("C"))
    text = "\n".join(line.rstrip() for line in value.split("\n")).strip("\n")
    return text if len(text) <= MESSAGE_CHARS else text[: MESSAGE_CHARS - 3].rstrip() + "..."


def said(lines: list[str]) -> tuple[list[str], bool]:
    """The `says:` texts in one event's display lines, and whether another line follows the last."""

    texts: list[str] = []
    current: list[str] | None = None
    after = False
    for line in lines:
        if line.startswith("says: "):
            if current is not None:
                texts.append("\n".join(current))
            current, after = [line[len("says: "):]], False
        elif current is not None and (line.startswith("  ") or not line):
            current.append(line[2:])
        else:
            if current is not None:
                texts.append("\n".join(current))
                current = None
            after = bool(texts)
    if current is not None:
        texts.append("\n".join(current))
    return texts, after


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    minutes, rest = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {rest}s"
    if minutes:
        return f"{minutes}m {rest}s"
    return f"{rest}s"


# Describers: one per runtime -----------------------------------------------------


class Describer:
    """Turns one runtime's events into display lines.

    `describe` returns the lines for one event; `flush` returns text still
    buffered (Antigravity streams a reply in pieces). `pending_offset` is the
    byte offset of the first event whose text sits in that buffer, or None.
    """

    def __init__(self) -> None:
        self.tool_calls = 0
        self.pending_offset: int | None = None
        # Codex and OpenCode reasoning: one summary line for follow, the whole summary for the live feed.
        self.full_thinking = False

    def thinking(self, text: str) -> list[str]:
        return block("thinking: ", text) if self.full_thinking else ["thinking: " + reasoning_line(text)]

    def describe(self, event: dict[str, Any], offset: int = 0) -> list[str]:
        return []

    def flush(self) -> list[str]:
        return []

    def drop_pending(self) -> None:
        self.pending_offset = None

    def starts_attempt(self, event: dict[str, Any]) -> bool:
        return False

    def ends(self, event: dict[str, Any]) -> bool:
        """The worker's last event for this run: whatever it said just before is its answer."""

        return False


# Claude Code: `claude -p --output-format stream-json --verbose`

_PATH_TOOLS = {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "NotebookRead"}
_GENERIC_KEYS = ("command", "file_path", "path", "pattern", "url", "query", "description", "skill", "prompt", "name")


def claude_tool_summary(name: str, data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    if name in ("Bash", "PowerShell"):
        value = data.get("command")
    elif name in _PATH_TOOLS:
        value = data.get("file_path") or data.get("notebook_path")
    elif name == "Grep":
        value = data.get("pattern")
        if value and data.get("path"):
            value = f"{value} in {data['path']}"
    elif name == "Glob":
        value = data.get("pattern")
    elif name == "WebFetch":
        value = data.get("url")
    elif name == "WebSearch":
        value = data.get("query")
    elif name in ("Task", "Agent"):
        value = data.get("description") or data.get("subagent_type")
    elif name == "TodoWrite" and isinstance(data.get("todos"), list):
        value = plural(len(data["todos"]), "item")
    else:
        value = next((data[key] for key in _GENERIC_KEYS if isinstance(data.get(key), str) and data[key].strip()), "")
    return short(value)


def _tool_result_text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(
            str(item.get("text") or "") for item in content if isinstance(item, dict) and item.get("type") == "text"
        )
    return str(content or "")


class ClaudeDescriber(Describer):
    def starts_attempt(self, event: dict[str, Any]) -> bool:
        return event.get("type") == "system" and event.get("subtype") == "init"

    def ends(self, event: dict[str, Any]) -> bool:
        return event.get("type") == "result"

    def describe(self, event: dict[str, Any], offset: int = 0) -> list[str]:
        kind = event.get("type")
        if kind == "system":
            subtype = event.get("subtype")
            if subtype == "init":
                parts = ["Claude Code" + (f" {event['claude_code_version']}" if event.get("claude_code_version") else "")]
                if event.get("model"):
                    parts.append(str(event["model"]))
                servers = event.get("mcp_servers")
                if isinstance(servers, list):
                    parts.append(plural(len(servers), "MCP server"))
                if event.get("permissionMode"):
                    parts.append(str(event["permissionMode"]))
                return ["started: " + " · ".join(parts)]
            if subtype == "api_retry":
                detail = [f"attempt {event['attempt']}"] if event.get("attempt") else []
                error = first_line(event.get("error") or event.get("error_status") or "", 120)
                if error:
                    detail.append(error)
                return ["retrying the API call" + (f" ({', '.join(detail)})" if detail else "")]
            if subtype == "compact_boundary":
                return ["compacted the conversation"]
            return []
        if kind == "assistant":
            lines: list[str] = []
            for item in (event.get("message") or {}).get("content") or []:
                if not isinstance(item, dict):
                    continue
                block_type = item.get("type")
                if block_type == "thinking" and str(item.get("thinking") or "").strip():
                    lines += block("thinking: ", item["thinking"])
                elif block_type == "text" and str(item.get("text") or "").strip():
                    lines += block("says: ", item["text"])
                elif block_type == "tool_use":
                    self.tool_calls += 1
                    name = str(item.get("name") or "tool")
                    summary = claude_tool_summary(name, item.get("input"))
                    lines.append(f"tool: {name}" + (f" · {summary}" if summary else ""))
            return lines
        if kind == "user":
            lines = []
            content = (event.get("message") or {}).get("content")
            for item in content if isinstance(content, list) else []:
                if isinstance(item, dict) and item.get("type") == "tool_result" and item.get("is_error"):
                    lines.append("tool error: " + (first_line(_tool_result_text(item.get("content"))) or "(no details)"))
            return lines
        if kind == "rate_limit_event":
            info = event.get("rate_limit_info")
            if isinstance(info, dict) and info.get("status") == "rejected":
                return ["usage limit reached on this account"]
        return []


# Codex: `codex exec --json`

CODEX_TOOL_ITEMS = {"command_execution", "file_change", "mcp_tool_call", "web_search"}


def _codex_plan(item: dict[str, Any]) -> list[str]:
    entries = [entry for entry in item.get("items") or [] if isinstance(entry, dict)]
    if not entries:
        return []
    marks = [f"[{'x' if entry.get('completed') else ' '}] {short(entry.get('text'), 120)}" for entry in entries]
    return ["plan: " + marks[0], *(f"  {mark}" for mark in marks[1:])]


class CodexDescriber(Describer):
    def starts_attempt(self, event: dict[str, Any]) -> bool:
        return event.get("type") == "thread.started"

    def ends(self, event: dict[str, Any]) -> bool:
        return event.get("type") in ("turn.completed", "turn.failed")

    def describe(self, event: dict[str, Any], offset: int = 0) -> list[str]:
        kind = event.get("type")
        if kind == "thread.started":
            return ["started: Codex thread"]
        if kind == "turn.failed":
            error = event.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            return block("turn failed: ", message or "no details")
        if kind == "error" and event.get("message"):
            return block("warning: ", event["message"])
        if kind not in ("item.started", "item.updated", "item.completed"):
            return []
        item = event.get("item")
        if not isinstance(item, dict):
            return []
        item_type = item.get("type")
        if kind == "item.started":
            if item_type in CODEX_TOOL_ITEMS:
                self.tool_calls += 1
            if item_type == "command_execution":
                return block("$ ", item.get("command") or "")
            if item_type == "mcp_tool_call":
                return [f"tool: {item.get('server') or '?'}/{item.get('tool') or '?'}"]
            if item_type == "todo_list":
                return _codex_plan(item)
            return []
        if kind == "item.updated":
            return _codex_plan(item) if item_type == "todo_list" else []
        # item.completed
        if item_type == "command_execution":
            code = item.get("exit_code")
            if item.get("status") == "declined":
                return ["  declined"]
            if isinstance(code, int) and code != 0:
                return [f"  exit {code}"]
            return []
        if item_type == "reasoning" and str(item.get("text") or "").strip():
            return self.thinking(str(item["text"]))
        if item_type == "agent_message" and str(item.get("text") or "").strip():
            return block("says: ", item["text"])
        if item_type == "file_change":
            changes = []
            for change in item.get("changes") or []:
                if isinstance(change, dict) and change.get("path"):
                    kind_note = {"add": " (new)", "delete": " (deleted)"}.get(str(change.get("kind")), "")
                    changes.append(f"{change['path']}{kind_note}")
            return ["edited: " + short(", ".join(changes) or "files", 400)]
        if item_type == "mcp_tool_call":
            error = item.get("error")
            if item.get("status") == "failed" or error:
                message = error.get("message") if isinstance(error, dict) else error
                return ["  tool failed: " + (first_line(message) or "no details")]
            return []
        if item_type == "web_search":
            return ["search: " + short(item.get("query") or "")]
        if item_type == "error" and item.get("message"):
            return block("warning: ", item["message"])
        return []


# Antigravity: `agy --output-format stream-json`

_AGY_FIELDS = ("command", "command_line", "tool_name", "name", "path", "file_path", "uri", "url", "query", "title", "description", "summary")
_AGY_PARAMS = ("CommandLine", "AbsolutePath", "TargetFile", "DirectoryPath", "SearchPath", "SearchDirectory", "Query",
               "Url", "URL", "Pattern")


class AntigravityDescriber(Describer):
    def __init__(self) -> None:
        super().__init__()
        self._index: int | None = None
        self._kind = ""
        self._text = ""
        self._seen: set[int] = set()

    def starts_attempt(self, event: dict[str, Any]) -> bool:
        return event.get("event") == "init"

    def ends(self, event: dict[str, Any]) -> bool:
        return event.get("event") == "result"

    def flush(self) -> list[str]:
        text, kind = self._text, self._kind
        self._index, self._kind, self._text = None, "", ""
        self.pending_offset = None
        if not text.strip():
            return []
        return block("thinking: " if kind == "thinking" else "says: ", text)

    def drop_pending(self) -> None:
        self._index, self._kind, self._text = None, "", ""
        self.pending_offset = None

    def describe(self, event: dict[str, Any], offset: int = 0) -> list[str]:
        kind = event.get("event")
        if kind == "init":
            lines = self.flush()
            self._seen.clear()  # a new attempt numbers its steps from the start again
            model = (event.get("init") or {}).get("model")
            return lines + ["started: Antigravity" + (f" · {model}" if model else "")]
        if kind == "result":
            return self.flush()
        if kind != "step_update":
            return []
        step = event.get("step_update")
        if not isinstance(step, dict):
            return []
        step_type = str(step.get("step_type") or "")
        try:
            index = int(step.get("step_index") or 0)
        except (TypeError, ValueError):
            index = 0
        if step_type in ("", "user_input"):
            return []
        text_kind = "says" if step_type == "agent_response" else "thinking" if "think" in step_type else ""
        if text_kind:
            lines = self.flush() if self._index not in (None, index) else []
            if self._index is None:
                self._index, self._kind = index, text_kind
                self.pending_offset = offset
            self._text += str(step.get("text_delta") or "")
            return lines
        lines = self.flush()
        if index in self._seen:
            return lines
        self._seen.add(index)
        self.tool_calls += 1
        tool = step.get("tool_name")
        if isinstance(tool, str) and tool:
            # agy 1.3.6: step_type "tool", the name and some parameters under tool_info
            params = (step.get("tool_info") or {}).get("parameters") if isinstance(step.get("tool_info"), dict) else None
            params = params if isinstance(params, dict) else {}
            if params.get("ServerName") and params.get("ToolName"):
                detail = f"{params['ServerName']}/{params['ToolName']}"
            else:
                detail = next((params[key] for key in _AGY_PARAMS if isinstance(params.get(key), str) and params[key].strip()), "")
            return lines + [f"tool: {tool}" + (f" · {short(detail)}" if detail else "")]
        detail = next((step[key] for key in _AGY_FIELDS if isinstance(step.get(key), str) and step[key].strip()), "")
        return lines + [f"step: {step_type}" + (f" · {short(detail)}" if detail else "")]


# OpenCode: `opencode run --format json` (finished parts, not text deltas)

_OPENCODE_SUMMARY_KEYS = ("command", "filePath", "file_path", "path", "pattern", "query", "url", "description")


class OpenCodeDescriber(Describer):
    def __init__(self) -> None:
        super().__init__()
        self._started = False
        self._session = ""
        self._tools: set[tuple[str, str]] = set()

    def starts_attempt(self, event: dict[str, Any]) -> bool:
        # step_start occurs for every model step, not just once per CLI run.
        session = str(event.get("sessionID") or "")
        return event.get("type") == "step_start" and (
            not self._started or bool(session and session != self._session)
        )

    def ends(self, event: dict[str, Any]) -> bool:
        part = event.get("part")
        return event.get("type") == "step_finish" and isinstance(part, dict) and part.get("reason") == "stop"

    def describe(self, event: dict[str, Any], offset: int = 0) -> list[str]:
        kind = event.get("type")
        if kind == "step_start":
            started = self.starts_attempt(event)
            self._started = True
            self._session = str(event.get("sessionID") or self._session)
            return ["started: OpenCode session"] if started else []
        if kind == "error":
            self._started = False  # a later step may be a new CLI attempt
            error = event.get("error")
            if isinstance(error, dict):
                data = error.get("data")
                message = error.get("message") or (data.get("message") if isinstance(data, dict) else None)
                name = error.get("type") or error.get("name")
                detail = first_line(message) or "no details"
                return ["error: " + (f"{short(name, 80)} · " if name else "") + detail]
            return ["error: " + (first_line(error) or "no details")]
        part = event.get("part")
        if not isinstance(part, dict):
            return []
        if kind in ("text", "reasoning") and str(part.get("text") or "").strip():
            if kind == "reasoning":
                return self.thinking(str(part["text"]))
            return block("says: ", part["text"])
        if kind == "tool_use":
            state = part.get("state")
            if not isinstance(state, dict) or state.get("status") not in ("completed", "error"):
                return []
            part_id = part.get("id") or part.get("callID")
            if part_id:
                key = (str(event.get("sessionID") or self._session), str(part_id))
                if key in self._tools:
                    return []
                self._tools.add(key)
            self.tool_calls += 1
            name = short(part.get("tool") or "tool", 80)
            data = state.get("input")
            # Never dump input objects, environment variables or tool output bodies.
            summary = next((data[key] for key in _OPENCODE_SUMMARY_KEYS
                            if isinstance(data.get(key), str) and data[key].strip()), "") if isinstance(data, dict) else ""
            lines = [f"tool: {name}" + (f" · {short(summary)}" if summary else "")]
            if state.get("status") == "error":
                error = state.get("error")
                if isinstance(error, dict):
                    error = error.get("message")
                lines.append("tool error: " + (first_line(error) or "no details"))
            return lines
        if kind == "step_finish":
            details = []
            if part.get("reason"):
                details.append(short(part["reason"], 80))
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                for key in ("input", "output", "reasoning"):
                    value = tokens.get(key)
                    if type(value) is int and value >= 0:
                        details.append(plural(value, f"{key} token"))
                cache = tokens.get("cache")
                if isinstance(cache, dict):
                    for key in ("read", "write"):
                        value = cache.get(key)
                        if type(value) is int and value >= 0:
                            details.append(plural(value, f"cache {key} token"))
            cost = part.get("cost")
            if type(cost) in (int, float) and cost >= 0:
                details.append(f"${cost:g}")
            return ["step finished" + (": " + " · ".join(details) if details else "")]
        return []


DESCRIBERS: dict[str, Callable[[], Describer]] = {
    "claude": ClaudeDescriber,
    "codex": CodexDescriber,
    "antigravity": AntigravityDescriber,
    "opencode": OpenCodeDescriber,
}


def describer_for(runtime: str) -> Describer:
    return DESCRIBERS.get(runtime, Describer)()


# Model names and neutral progress -------------------------------------------------------

# Relays report another model's work, so every line they copy names that model in the third person.
_MODEL_NAMES = (("deepseek", "DeepSeek"), ("sol", "Codex"), ("luna", "Codex"), ("gpt", "Codex"), ("codex", "Codex"),
                ("neon", "Neon"), ("opus", "Opus"), ("haiku", "Haiku"), ("sonnet", "Sonnet"), ("fable", "Fable"))


def model_name(model: str | None, runtime: str = "") -> str:
    """A short friendly name for the worker's model: "DeepSeek", "Codex", "Neon", "Opus"; else the id."""

    text = identity.clean(model) or ""
    lower = text.lower()
    for key, name in _MODEL_NAMES:
        if re.search(rf"(?<![a-z]){key}", lower):
            return name
    return short(text, 40) or RUNTIME_LABELS.get(runtime, "The worker")


_SHELL_TOOLS = {"bash", "powershell", "shell", "run_command", "command", "exec", "local_shell", "run_in_terminal"}
_EDIT_TOOLS = {"edit", "write", "multiedit", "notebookedit", "patch", "apply_patch", "write_to_file",
               "replace_file_content", "multi_replace_file_content", "str_replace_based_edit_tool"}
_READ_TOOLS = {"read", "notebookread", "view_file", "read_file", "view", "view_file_outline", "view_code_item"}
_SEARCH_TOOLS = {"grep", "glob", "list", "ls", "find", "codebase_search", "grep_search", "find_by_name", "list_dir"}
_WEB_TOOLS = {"webfetch", "websearch", "read_url_content", "search_web", "web_search", "fetch"}
_QUIET_STEPS = {"system_message", "checkpoint"}  # agy bookkeeping, not work
_TEST_COMMAND = re.compile(
    r"(?:^|[\s;&|(])(?:pytest|jest|vitest|mocha|tox|nox|rspec|phpunit|ctest)\b"
    r"|\b(?:npm|pnpm|yarn|bun|deno|go|cargo|dotnet|mvn|gradle|make)\s+(?:run\s+)?test\b"
    r"|-m\s+(?:pytest|unittest)\b", re.IGNORECASE)
_TEST_COUNT = re.compile(r"\b(\d+) (passed|failed|errors?|skipped)\b")
_DOTNET_COUNT = re.compile(r"\b(Passed|Failed|Skipped):\s+(\d+)")
_EXIT_CODE = re.compile(r"\s*Exit code (\d+)")


def test_summary(text: str) -> str | None:
    """Test counts read from a command's output ("12 passed, 1 failed"): numbers and fixed words only."""

    tail = str(text or "")[-6000:]
    ran = re.findall(r"\bRan (\d+) tests? in\b", tail)
    if ran:  # unittest
        failed = re.findall(r"^FAILED \(([^)]*)\)", tail, re.MULTILINE)
        counts = dict(re.findall(r"\b(failures|errors|skipped)=(\d+)", failed[-1])) if failed else {}
        parts = [f"{ran[-1]} run"] + [f"{counts[key]} {word}" for key, word in
                                       (("failures", "failed"), ("errors", "errors"), ("skipped", "skipped"))
                                       if int(counts.get(key, 0))]
        if not failed and re.search(r"^OK\b", tail, re.MULTILINE):
            parts.append("OK")
        return ", ".join(parts)
    found: dict[str, str] = {}
    for count, word in _TEST_COUNT.findall(tail):
        found["error" if word.startswith("error") else word] = count  # the last summary wins
    for word, count in _DOTNET_COUNT.findall(tail):
        found[word.lower()] = count
    if "passed" not in found and "failed" not in found:
        return None
    return ", ".join(f"{found[word]} {word}" + ("s" if word == "error" and found[word] != "1" else "")
                     for word in ("passed", "failed", "error", "skipped") if word in found)


class Activity:
    """Relay progress for a worker whose own words relays must not get: what it did, never what it wrote.

    Built from tool events alone: commands with their exit status, files edited and read, searches,
    test counts read from tool results, and the step count. Model text and reasoning never enter it.
    """

    def __init__(self, runtime: str, cwd: str = "") -> None:
        self.runtime = runtime
        self.cwd = str(cwd or "").replace("\\", "/").rstrip("/")
        self.steps: list[dict[str, Any]] = []  # since the last report
        self.total = 0
        self.latest: dict[str, Any] | None = None
        self.tests: str | None = None  # new test counts since the last report
        self.errors = 0
        self._calls: dict[str, dict[str, Any]] = {}  # tool call id -> step, to attach its result
        self._seen: set[str] = set()

    def _path(self, value: str) -> str:
        path = str(value or "").replace("\\", "/")
        if self.cwd and path.lower().startswith(self.cwd.lower() + "/"):
            path = path[len(self.cwd) + 1:]
        return short(path, 80)

    def add(self, name: str, detail: str = "", call_id: str = "") -> dict[str, Any] | None:
        key = name.strip().lower().rsplit("/", 1)[-1]
        if not key or key in _QUIET_STEPS:
            return None
        detail = str(detail or "")
        if key in _SHELL_TOOLS:
            step = {"kind": "shell", "detail": first_line(detail, 80), "test": bool(_TEST_COMMAND.search(detail))}
        elif key in _EDIT_TOOLS:
            step = {"kind": "edit", "detail": self._path(detail)}
        elif key in _READ_TOOLS:
            step = {"kind": "read", "detail": self._path(detail)}
        elif key in _SEARCH_TOOLS:
            step = {"kind": "search", "detail": first_line(detail.split(" in ", 1)[0], 60)}
        elif key in _WEB_TOOLS:
            step = {"kind": "web", "detail": ""}
        else:  # never the details: they can hold a prompt or a description in the model's words
            step = {"kind": "other", "detail": short(name, 40)}
        self.steps.append(step)
        self.total += 1
        self.latest = step
        if call_id:
            self._calls[call_id] = step
        return step

    def result(self, call_id: str, error: bool, text: str, exit_code: Any = None) -> None:
        step = self._calls.pop(call_id, None)
        if type(exit_code) is int and exit_code != 0:
            status = f"exit {exit_code}"
        elif error:
            match = _EXIT_CODE.match(text or "")
            status = f"exit {match.group(1)}" if match else "failed"
        else:
            status = ""
        if step is not None and status:
            step["status"] = status
        if error and (step is None or step["kind"] != "shell"):
            self.errors += 1
        if step is not None and step["kind"] == "shell":
            self.tests = test_summary(text) or self.tests

    def observe(self, event: dict[str, Any] | None, lines: list[str]) -> None:
        try:
            if self.runtime == "claude" and event:
                self._claude(event)
            elif self.runtime == "opencode" and event:
                self._opencode(event)
            else:
                self._lines(lines)
        except Exception:
            pass  # progress is display text; one odd event never stops a follow

    def _claude(self, event: dict[str, Any]) -> None:
        content = (event.get("message") or {}).get("content")
        for item in content if isinstance(content, list) else []:
            if not isinstance(item, dict):
                continue
            if event.get("type") == "assistant" and item.get("type") == "tool_use":
                name = str(item.get("name") or "tool")
                self.add(name, claude_tool_summary(name, item.get("input")), str(item.get("id") or ""))
            elif event.get("type") == "user" and item.get("type") == "tool_result":
                self.result(str(item.get("tool_use_id") or ""), bool(item.get("is_error")),
                            _tool_result_text(item.get("content")))

    def _opencode(self, event: dict[str, Any]) -> None:
        part = event.get("part")
        if event.get("type") != "tool_use" or not isinstance(part, dict):
            return
        state = part.get("state")
        if not isinstance(state, dict) or state.get("status") not in ("completed", "error"):
            return
        call_id = str(part.get("id") or part.get("callID") or "")
        if call_id:
            if call_id in self._seen:
                return
            self._seen.add(call_id)
        data = state.get("input") if isinstance(state.get("input"), dict) else {}
        detail = next((data[key] for key in _OPENCODE_SUMMARY_KEYS if key != "description"
                       and isinstance(data.get(key), str) and data[key].strip()), "")
        self.add(str(part.get("tool") or "tool"), detail, call_id or "-")
        metadata = state.get("metadata") if isinstance(state.get("metadata"), dict) else {}
        output = state.get("output") if isinstance(state.get("output"), str) else str(metadata.get("output") or "")
        self.result(call_id or "-", state.get("status") == "error", output, metadata.get("exit"))

    def _lines(self, lines: list[str]) -> None:
        """Codex and Antigravity: the describer's step lines, never its message or thinking lines."""

        for line in lines:
            last = self.steps[-1] if self.steps else None
            if line.startswith("$ "):
                self.add("shell", line[2:])
            elif line.startswith("  exit ") and last and last["kind"] == "shell":
                last["status"] = line.strip()
            elif line.strip() == "declined" and last and last["kind"] == "shell":
                last["status"] = "declined"
            elif line.startswith("edited: "):
                for path in line[len("edited: "):].split(", "):
                    self.add("edit", re.sub(r" \((?:new|deleted)\)$", "", path))
            elif line.startswith("search: "):
                self.add("web_search")
            elif line.startswith(("tool: ", "step: ")):
                name, _, detail = line.split(": ", 1)[1].partition(" · ")
                self.add(name, detail)
            elif line.startswith(("tool error: ", "  tool failed: ")):
                self.errors += 1

    def report(self, name: str) -> str:
        """A few plain lines about the steps since the last report, in the third person."""

        steps = self.steps
        lines = [f"{name} took {plural(len(steps), 'step')} since the last update ({self.total} so far)."]
        tests = [step for step in steps if step["kind"] == "shell" and step.get("test")]
        commands = [step for step in steps if step["kind"] == "shell" and not step.get("test")]

        def status(step: dict[str, Any]) -> str:
            return f" ({step['status']})" if step.get("status") else ""

        if tests:
            lines.append(f"{name} ran the test suite ({tests[-1]['detail']}){status(tests[-1])}"
                         + (f", {len(tests)} times" if len(tests) > 1 else "") + ".")
        if self.tests:
            lines.append(f"{name}'s tests: {self.tests}.")
        if commands:
            latest = commands[-1]
            lines.append(f"{name} ran {latest['detail']}{status(latest)}." if len(commands) == 1 else
                         f"{name} ran {len(commands)} commands, the latest {latest['detail']}{status(latest)}.")
        edited = list(dict.fromkeys(step["detail"] for step in steps if step["kind"] == "edit" and step["detail"]))
        if edited:
            more = f" and {plural(len(edited) - 3, 'more file')}" if len(edited) > 3 else ""
            lines.append(f"{name} edited {', '.join(edited[:3])}{more}.")
        reads = sum(step["kind"] == "read" for step in steps)
        if reads:
            lines.append(f"{name} read {plural(reads, 'file')}.")
        searches = [step for step in steps if step["kind"] == "search"]
        if searches:
            latest_search = f" (latest: {searches[-1]['detail']})" if searches[-1]["detail"] else ""
            lines.append(f"{name} ran {plural(len(searches), 'search')}{latest_search}.")
        lookups = sum(step["kind"] == "web" for step in steps)
        if lookups:
            lines.append(f"{name} made {plural(lookups, 'web lookup')}.")
        others: dict[str, int] = {}
        for step in steps:
            if step["kind"] == "other":
                others[step["detail"]] = others.get(step["detail"], 0) + 1
        if others:
            named = sorted(others.items(), key=lambda item: (-item[1], item[0]))
            text = ", ".join(tool + (f" ({count})" if count > 1 else "") for tool, count in named[:3])
            rest = f" and {plural(len(named) - 3, 'other tool')}" if len(named) > 3 else ""
            lines.append(f"{name} used {text}{rest}.")
        if self.errors:
            lines.append(f"{name} hit {plural(self.errors, 'tool error')}.")
        self.steps, self.tests, self.errors = [], None, 0
        return "\n".join(lines)

    def title(self, name: str) -> str:
        step = self.latest
        if step is None:
            return f"{name}: working"
        kind, detail = step["kind"], step["detail"]
        if kind == "shell":
            doing = "running tests" if step.get("test") else f"running {detail}" if detail else "running a command"
        elif kind in ("edit", "read"):
            verb = "editing" if kind == "edit" else "reading"
            doing = f"{verb} {detail}" if detail else f"{verb} files"
        elif kind == "search":
            doing = f"searching {detail}" if detail else "searching"
        elif kind == "web":
            doing = "searching the web"
        else:
            doing = f"using {detail}"
        return f"{name}: {doing}"


# The review gate's log (Antigravity) ------------------------------------------------

REVIEW_LOG = "review.jsonl"
REVIEW_FOLLOWED = "review-followed.json"


def _review_records(path: Path) -> list[dict[str, Any]]:
    try:
        # Physical lines only: U+2028/U+2029/U+0085 inside a record must not split it.
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return []
    records = []
    for line in lines:
        record = decode(line.encode("utf-8"))
        if record is not None:
            records.append(record)
    return records


def review_line(record: dict[str, Any]) -> str:
    verb = "approved" if record.get("decision") == "approve" else "denied"
    what = str(record.get("tool") or "tool")
    if record.get("summary"):
        what += f" · {short(record['summary'], 120)}"
    source = record.get("source")
    if source == "reviewer":
        how = f"reviewer, {record.get('risk') or '?'} risk"
        if record.get("seconds") is not None:
            how += f", {record['seconds']}s"
        if verb == "denied" and record.get("reason"):
            how += f": {short(record['reason'], 160)}"
    elif source == "cache":
        how = "same as before"
    elif source == "error":
        how = "gate error: " + short(record.get("reason") or "", 160)
    else:
        how = short(record.get("reason") or "rule", 160)
    return f"review: {verb} {what} ({how})"


# Reading events.jsonl -------------------------------------------------------------


def iter_lines(path: Path, start: int = 0, final: bool = False) -> Iterator[tuple[int, bytes]]:
    """Complete lines from byte `start` on, with their offsets, one at a time.

    A last line without its newline is still being written: it is not yielded,
    unless `final` (the job is done). Only one line is held in memory, however
    long the file is, so replaying a prefix costs O(1) memory in its length.
    """

    try:
        handle = open(path, "rb")
    except OSError:
        return
    with handle:
        try:
            handle.seek(start)
            offset = start
            for raw in handle:
                if not raw.endswith(b"\n") and not final:
                    break
                yield offset, raw
                offset += len(raw)
        except OSError:
            return


def read_lines(path: Path, start: int, final: bool = False) -> tuple[list[tuple[int, bytes]], int]:
    """Complete lines from byte `start` on, with their offsets, and the offset after them.

    A last line without its newline is still being written: it waits for the
    next read, unless `final` (the job is done).
    """

    lines = list(iter_lines(path, start, final))
    end = lines[-1][0] + len(lines[-1][1]) if lines else start
    return lines, end


def decode(raw: bytes) -> dict[str, Any] | None:
    try:
        event = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


# Following -------------------------------------------------------------------------


class Follower:
    def __init__(self, job_id: str, start: int | None, max_wait: float, out: TextIO | None = None,
                 window: int | None = None, marker: str | None = None) -> None:
        if window is not None and (type(window) is not int or window < 1):
            raise ValueError("--window must be a positive integer")
        self.job_id = job_id
        self.spec = jobs.read_spec(job_id)
        self.folder = jobs.job_dir(job_id)
        self.events = self.folder / "events.jsonl"
        self.replay = start is None  # no --from: print the history, worker messages included
        self.position = max(0, int(start or 0))
        self.max_wait = max(0.0, float(max_wait))
        self.window = window
        if window is not None:
            self.max_wait = min(self.max_wait, window, RELAY_MAX_WAIT)
        self.out = out
        self.token = secrets.token_hex(16)  # never stored in worker-readable job files
        self.describer = describer_for(self.spec.runtime)
        # Relay mode: print only the worker's messages and return once a new one is complete.
        self.relay = window is not None
        model, worker_text = self.spec.model, "auto"
        try:
            config = load_config()
            runtime_config = config.runtime(self.spec.runtime)
            model = model or runtime_config.default_model
            if self.spec.runtime == "opencode" and not model:
                # RT-35: no explicit model still resolves in the plugin (native default,
                # else csa's DeepSeek fallback); judge the relay policy on that model.
                from cli_subagents.runtimes.opencode import effective_model

                model = effective_model(runtime_config, self.spec.model)
            worker_text = config.relay_worker_text
        except Exception:  # a config problem never stops a follow
            pass
        self.name = model_name(model, self.spec.runtime)  # relays report this model's work in the third person
        # Neutral: csa writes the progress from tool events and relays never get the worker's words
        # ([relay] worker_text; "auto" = DeepSeek, whose think-aloud text got relays refused).
        self.neutral = self.relay and (worker_text == "never" or (worker_text == "auto" and thinks_aloud(model)))
        self.activity = Activity(self.spec.runtime, self.spec.cwd)
        self.quiet = self.relay and not self.neutral and thinks_aloud(model)  # status lines only (STATUS_COPY_LINE)
        self.call_started = time.monotonic()
        self.markers = [name for name in (marker, job_id) if name]  # find the relay's own transcript
        self.record = identity.WorkerRecord(self.spec.runtime)
        self.identity_line: str | None = None
        self.identity_shown = (self.folder / IDENTITY_SHOWN).exists()
        self.news: list[str] = []  # complete messages not printed yet
        self.news_at = 0.0  # when the newest one arrived (monotonic)
        self.moved_on = False  # the worker did something after the newest message
        self.inits = 0  # attempt-start events seen so far
        self.reported = 0  # attempts whose account line was printed (or needs none)
        self.announced: str | None = None  # account named in the header
        self.queued_shown = False
        self.review_replay = start is None
        self.status: dict[str, Any] = {}

    # Output

    def emit(self, *lines: str) -> None:
        stream = self.out or sys.stdout
        for line in lines:
            stream.write(line + "\n")
        stream.flush()

    def emit_worker(self, *texts: str) -> None:
        """Frame every physical line, including embedded newlines and blank lines."""

        for text in texts:
            self.emit(*(WORKER_PREFIX + line.translate(_DISPLAY_ESCAPES) for line in text.split("\n")))

    def control(self, text: str) -> None:
        # Metadata can contain arbitrary runtime strings too; keep it on one line.
        text = " ".join(text.split()).translate(_DISPLAY_ESCAPES)
        self.emit(f"[csa] {text} · job {self.job_id} · token {self.token}")

    def command(self, text: str) -> str:
        # A shell comment preserves the existing CLI arguments.
        return f"{text} # csa-token {self.token}"

    def emit_title(self, newest: str | None) -> None:
        """Relay mode: the next Bash description, the start of the newest message (display text only)."""

        if self.neutral:
            title = title_text(self.activity.title(self.name))
        else:
            title = title_text(newest or "")
            title = title_text(f"{self.name}: {title}") if title else ""
        self.emit(TITLE_PREFIX + (title or f"{self.name}: working"))

    def emit_messages(self) -> str:
        """The identity line and new messages, newest kept when the block would grow too long; returns the body."""

        news, skipped = list(self.news), 0
        while len(news) > 1 and sum(map(len, news)) > MESSAGES_CHARS:
            news.pop(0)
            skipped += 1
        # Worker text comes under one line naming its model, so the relay's message quotes another model.
        reported = ([f"({plural(skipped, 'earlier message')} left out)"] if skipped else []) + news
        if reported and not self.neutral:
            reported[0] = f"{self.name} (worker) reports:" + chr(10) + reported[0]
        texts = ([self.identity_line] if self.identity_line else []) + reported
        self.news.clear()
        if not texts:
            return ""
        body = "\n\n".join(texts)
        self.emit(MESSAGES_RULE)
        self.emit_worker(body)
        self.emit(MESSAGES_END_RULE)
        if self.identity_line:
            self.identity_line = None
            try:
                (self.folder / IDENTITY_SHOWN).write_text("", encoding="utf-8")
            except OSError:
                pass  # shown again next time at worst
        return body

    def missed_block(self) -> str | None:
        """Relay mode: a block the relay's transcript shows it skipped, to show again once.

        A block is judged only when the relay's turn after it is closed by its
        next tool result: Claude Code can start the relay's next command before
        it saves the relay's turn, so the newest turn is usually not in the file
        yet. A skip is therefore found one call late and never guessed. Without
        the relay's Claude Code transcript (other hosts) or once the job has
        ended, nothing is re-asked.
        """

        path = self.folder / RELAY_PENDING
        pending = read_json(path, [])
        pending = [pending] if isinstance(pending, dict) else pending if isinstance(pending, list) else []
        pending = [item for item in pending if isinstance(item, dict) and str(item.get("text") or "")]
        if not pending:
            return None
        missed, keep = None, []
        try:
            transcript = (identity.relay_transcript(self.markers)
                          if self.status.get("state") in jobs.ACTIVE_STATES else None)
            # ACCT-27: judge in delivery order, each block against its own tool
            # result (written_after_each consumes deliveries with a cursor).
            # Legacy entries (no seq, written before ACCT-27) were delivered
            # before any seq'd entry, so they always sort first, by position;
            # seq'd entries then follow by seq. Sorting both together would
            # interleave a new seq=1 block among legacy positions 0,1,2.
            def order(pair):
                index, item = pair
                return (1, item["seq"], index) if isinstance(item.get("seq"), int) else (0, index, index)

            ordered = [item for _, item in sorted(enumerate(pending), key=order)] if transcript else []
            needles = ["\n".join(WORKER_PREFIX + line.translate(_DISPLAY_ESCAPES) for line in str(item["text"]).split("\n"))
                       for item in ordered]
            for item, written in zip(ordered, identity.written_after_each(transcript, needles) if transcript else []):
                text = str(item["text"])
                if missed is not None:
                    keep.append(item)
                    continue
                # The whole block as printed: two blocks can share a first line (a code fence, a bullet).
                if written is None:
                    keep.append(item)  # its turn isn't closed yet
                elif not identity.copied(ATTRIBUTION.sub("", text), written) and not item.get("asked"):
                    missed = text
                    keep.append({**item, "asked": True})  # checked once more after the re-ask
        except Exception:
            keep = []  # the check is a convenience; never stop a follow over it
        try:
            if keep:
                write_json(path, keep[-RELAY_PENDING_KEEP:])
            else:
                path.unlink(missing_ok=True)
        except OSError:
            pass
        return missed

    def remember_block(self, body: str) -> None:
        """Relay mode: keep a block the relay was given until its transcript shows whether it was written."""

        path = self.folder / RELAY_PENDING
        pending = read_json(path, [])
        pending = [pending] if isinstance(pending, dict) else pending if isinstance(pending, list) else []
        # Seed past the existing entries so a new seq cannot collide with the
        # positions of legacy (seq-less) entries still in the file.
        seq = max(max((item["seq"] for item in pending
                       if isinstance(item, dict) and isinstance(item.get("seq"), int)), default=0),
                  len(pending)) + 1
        try:
            write_json(path, (pending + [{"text": body, "seq": seq}])[-RELAY_PENDING_KEEP:])
        except OSError:
            pass  # then this block just isn't checked

    def reask(self, text: str) -> int:
        self.emit_title(ATTRIBUTION.sub("", text.rsplit("\n\n", 1)[-1]))
        self.emit("Keep watching with:", self.command(self.follow_command()), REASK_LINE, MESSAGES_RULE)
        self.emit_worker(text)
        self.emit(MESSAGES_END_RULE)
        self.control(f"STILL RUNNING after {duration(self.elapsed())}")
        return 0

    def add_news(self, texts: list[str], moved_on: bool) -> None:
        texts = [status_text(display_text(text)) if self.quiet else display_text(text) for text in texts]
        texts = [text for text in texts if text.strip()]
        if texts:
            self.news += texts
            self.news_at = time.monotonic()
            self.moved_on = moved_on

    def check_identity(self, final: bool = False) -> None:
        if not self.relay or self.identity_shown:
            return
        attempts = self.status.get("attempts") or []
        account = self.status.get("account") or (attempts[0].get("account") if attempts else None) or self.spec.account
        try:
            worker = identity.worker_identity(self.record, account, final)
            if worker is None:
                return  # the worker's records aren't written yet
            relay = identity.relay_identity(self.markers)
            # Ship-gate defect 1: compare against what the current attempt launched
            # with (the runner records its capped/rewritten values on the attempt).
            effective = next((item for item in reversed(attempts) if isinstance(item, dict)
                              and not item.get("before_start")
                              and (item.get("effective_model") or item.get("effective_effort"))), {})
            self.identity_line = identity.sentence(relay, worker, self.spec.runtime,
                                                   effective.get("effective_model") or self.spec.model,
                                                   effective.get("effective_effort") or self.spec.effort)
        except Exception:
            pass  # identity is display text; it never stops a follow
        self.identity_shown = True

    def ready(self) -> bool:
        """Relay mode: return now, so the relay can show what is new."""

        if self.news or (self.neutral and self.activity.steps):
            if (self.quiet or self.neutral) and time.monotonic() - self.call_started < STATUS_MIN_CALL_SECONDS:
                return False  # batch a think-aloud worker's messages, or the progress lines
            if not self.news:
                return True
            quiet = time.monotonic() - self.news_at
            return (self.moved_on and quiet >= SETTLE_SECONDS) or quiet >= QUIET_SECONDS
        return self.identity_line is not None

    # Steps

    def header(self) -> None:
        spec, status = self.spec, self.status
        attempts = status.get("attempts") or []
        account = status.get("account") or (attempts[0].get("account") if attempts else None) or spec.account
        model = spec.model
        if not model:
            try:
                model = load_config().runtime(spec.runtime).default_model
            except Exception:  # the header never fails over a config problem
                model = None
        parts = ["CLI Subagents", RUNTIME_LABELS.get(spec.runtime, spec.runtime), f"model {model or 'default'}"]
        if spec.effort:
            parts.append(f"effort {spec.effort}")
        parts.append(f"access {spec.access}")
        if spec.override:
            parts.append(f"override={json.dumps(spec.override, ensure_ascii=False)}")
        if account:
            parts.append(f"account {account}")
            self.announced = account
        self.control(" · ".join(parts))
        if not self.replay:
            return  # the room note belongs to a job's first call only
        try:
            config = load_config()
            if any(runtime.max_jobs_by_room or runtime.pools for runtime in config.runtimes.values()):
                from cli_subagents.tools import room_note

                if line := room_note(model=model, model_runtime=spec.runtime):
                    self.emit_worker(line)
        except Exception:
            pass  # room is a convenience; never stop following over a report problem

    def catch_up(self) -> None:
        """Replay the lines before the start offset without printing, to rebuild state."""

        if not self.position:
            return
        # Stream the prefix and stop at the requested offset: the whole log is
        # never materialized just to rebuild state from the part before it.
        for offset, raw in iter_lines(self.events, 0):
            if offset >= self.position:
                break
            fed = self._feed(offset, raw)
            if self.neutral:
                self.activity.observe(decode(raw), fed)  # the step count and pending tool calls
        self.activity.steps, self.activity.tests, self.activity.errors = [], None, 0  # reported before this call
        self.describer.drop_pending()  # everything before the offset was printed already
        attempts = self.status.get("attempts") or []
        self.reported = min(self.inits, len(attempts))

    def _feed(self, offset: int, raw: bytes) -> list[str]:
        event = decode(raw)
        if event is None:
            return []
        try:
            self.record.observe(event)
            lines = []
            if self.describer.starts_attempt(event):
                self.inits += 1
                lines += self.attempt_lines(self.inits)
            return lines + self.describer.describe(event, offset)
        except Exception:  # one odd event never stops the follow
            return []

    def attempt_lines(self, upto: int | None = None) -> list[str]:
        """Account lines for attempts not reported yet, up to attempt number `upto`."""

        attempts = self.status.get("attempts") or []
        if upto is not None and len(attempts) < upto:
            try:
                self.status = jobs.read_status(self.job_id)  # the attempt began after the last poll
            except ValueError:
                pass
            attempts = self.status.get("attempts") or []
        limit = len(attempts) if upto is None else min(upto, len(attempts))
        lines = []
        while self.reported < limit:
            index = self.reported
            current = attempts[index] or {}
            account = current.get("account") or "?"
            if index == 0:
                if account != self.announced:
                    lines.append(f"running on account {account}")
            else:
                previous = attempts[index - 1] or {}
                before = previous.get("account") or "?"
                outcome = previous.get("outcome") or "an error"
                if outcome == SUCCESS:
                    lines.append(f"follow-up turn on account {account}")
                elif account != before:
                    lines.append(f"switched to account {account} after {outcome} on {before}")
                else:
                    lines.append(f"retrying on account {account} after {outcome}")
            self.announced = account
            self.reported += 1
        return lines

    def read_events(self, final: bool) -> None:
        for offset, raw in iter_lines(self.events, self.position, final):
            self.position = offset + len(raw)
            event = decode(raw)
            if event and event.get("type") == "csa.capacity_retry":
                # Worker JSON alone cannot produce a control line. The runner records
                # its own event's exact byte offset in the attempt metadata first.
                self.status = jobs.read_status(self.job_id)
                retry = next((item["capacity_retry"] for item in self.status.get("attempts") or []
                              if item.get("capacity_retry", {}).get("event_offset") == offset), None)
                if retry:
                    self.control(f"model at capacity, retrying in {retry['seconds']} s "
                                 f"({retry['number']} of {retry['total']})")
                    continue
            if event and event.get("type") == "csa.resume_decision":
                self.status = jobs.read_status(self.job_id)
                decision = next((item for item in self.status.get("resume_decisions") or []
                                 if item["event_offset"] == offset), None)
                if decision:
                    self.control(decision["message"])
                    continue
            output = self._feed(offset, raw)
            if not self.relay:
                if output:
                    self.emit_worker(*output)
                continue
            if self.neutral:
                self.activity.observe(event, output)  # tool steps only; the worker's text is never passed on
                continue
            texts, after = said(output)
            if texts:
                self.add_news(texts, after)
            elif self.news and event is not None and not self.describer.ends(event):
                self.moved_on = True  # a tool call or step after the message: it was not the answer

    def resume_offset(self) -> int:
        pending = self.describer.pending_offset
        return pending if pending is not None else self.position

    def worker_messages(self, done: bool) -> dict[str, Any] | None:
        """Print worker notes; return the first new open question (which stops the follow)."""

        records = messages.outbox(self.job_id)
        if not records:
            return None
        already = messages.followed(self.job_id)
        open_ids = {item["id"] for item in messages.open_questions(self.job_id)}
        replies = messages.answers(self.job_id) if any(item.get("kind") == "question" for item in records) else {}
        printed: set[str] = set()
        stop = None
        for record in records:
            record_id = str(record.get("id") or "")
            if not record_id or (record_id in already and not self.replay):
                continue
            if record.get("kind") == "question":
                if record_id in open_ids and record_id not in already and not done:
                    stop = record
                    break
                if not self.relay:
                    self.emit_worker(*block("asked the main session: ", record.get("text")))
                    if record_id in replies:
                        self.emit_worker(*block("  answer: ", replies[record_id]))
            elif self.relay:
                if record_id not in already:
                    # Neutral: the note's words follow the result (finish), never the progress.
                    self.add_news([f"{self.name} sent a note for the main session; it comes with the result."
                                   if self.neutral else str(record.get("text") or "")], True)
            else:
                self.emit_worker(*block("note for the main session: ", record.get("text")))
            printed.add(record_id)
        messages.mark_followed(self.job_id, printed - already)  # a question is marked when it is shown
        self.replay = False  # history is printed once; later polls show only new entries
        return stop

    def review_lines(self) -> None:
        """Print the review gate's decisions (Antigravity jobs), each once. Routine approvals stay quiet."""

        path = self.folder / REVIEW_LOG
        if not path.exists():
            # A sandboxed OpenCode worker's gate writes in the job's gate folder.
            path = self.folder / "gate" / REVIEW_LOG
        if not path.exists():
            return
        seen_path = self.folder / REVIEW_FOLLOWED
        already = set(read_json(seen_path, []) or [])
        fresh: list[str] = []
        for record in _review_records(path):
            record_id = str(record.get("id") or "")
            if not record_id or (record_id in already and not self.review_replay) or record_id in fresh:
                continue
            fresh.append(record_id)
            if self.relay:
                if record.get("decision") != "approve" and record_id not in already:  # denials only, once
                    self.add_news([review_line(record)], True)
            elif not record.get("quiet"):
                self.emit_worker(review_line(record))
        self.review_replay = False
        if set(fresh) - already:
            try:
                write_json(seen_path, sorted(already | set(fresh)))
            except OSError:
                pass

    # End markers

    def elapsed(self) -> float:
        status = self.status
        started = status.get("started_at") or status.get("created_at") or self.spec.created
        end = status.get("finished_at") or time.time()
        try:
            return float(end) - float(started)
        except (TypeError, ValueError):
            return 0.0

    def finish(self) -> int:
        news_before = len(self.news)
        self.read_events(final=True)
        lines = self.describer.flush()
        if self.relay:
            if not self.neutral:
                self.add_news(said(lines)[0], False)
        else:
            lines += self.attempt_lines()
            if lines:
                self.emit_worker(*lines)
        # Terminal assistant text added by this call, identified before review lines and outbox
        # notes below can displace it from the end of `news`.
        terminal = list(self.news[news_before:]) if self.relay and not self.neutral else []
        self.review_lines()
        self.worker_messages(done=True)
        status = self.status
        result = jobs.read_result(self.job_id, 10_000_000)
        text = str(result.get("result") or "")
        outcome = status.get("outcome") or "error"
        if self.relay:
            # The final message is the result, shown once below: drop its progress echo. Quiet mode
            # shortened it (status_text cap), so compare against that form too, and match the entry
            # identified above rather than news[-1], which a review line or outbox note may displace.
            expected = [display_text(text)]
            if self.quiet:
                expected.append(status_text(display_text(text)))
            for entry in terminal:
                if entry in self.news and any(" ".join(entry.split()) == " ".join(item.split()) for item in expected):
                    self.news.remove(entry)
            self.check_identity(final=True)
            if self.news or self.identity_line:
                # Relays copy blocks only on STILL RUNNING and hand back only the status and result, so
                # the last messages of a fast or ending job come first; the next call reports the end.
                return self.still_running()
        hint = None
        if outcome != SUCCESS:
            from cli_subagents.tools import resume_hint

            # A stopped job is continued, never redone: the caller reads this with the result.
            hint = resume_hint({**status, "job_id": self.job_id})
        self.emit(RESULT_RULE)
        if self.neutral:
            notes = [str(item.get("text") or "").strip() for item in messages.outbox(self.job_id)
                     if item.get("kind") != "question" and str(item.get("text") or "").strip()]
            if notes:
                heading = f"Notes {self.name} sent during the run:"
                text = "\n\n".join(([text.rstrip()] if text.strip() else []) + [heading] + notes)
        if text or not hint:
            self.emit_worker(text)
        if hint:
            self.emit_worker(("\n" if text.strip() else "") + "Note from CLI Subagents: " + hint)
        self.emit(RESULT_END_RULE)
        if outcome == SUCCESS:
            account = status.get("account") or self.announced or "-"
            self.control(
                f"DONE · success · {duration(self.elapsed())} · {plural(self.describer.tool_calls, 'tool call')} "
                f"· account {account}"
            )
            code = 0
        elif outcome == PAUSED:
            self.control(f"PAUSED · paused · {duration(self.elapsed())}")
            code = 1
        else:
            message = first_line(status.get("message") or "", 500)
            self.control(f"FAILED · {outcome}" + (f" · {message}" if message else ""))
            code = 1
        # Claim only now that the whole frame is written and flushed: a failed write above leaves
        # the result unclaimed, so a retry or the hook can still deliver it.
        jobs.claim_delivery(self.job_id)  # the forwarder hands the result on: no wake-up or pending notice
        return code

    def still_running(self) -> int:
        if self.neutral and self.activity.steps:
            self.news.append(self.activity.report(self.name))
        if self.relay:
            self.emit_title(self.news[-1] if self.news else None)
        self.emit("Keep watching with:", self.command(self.follow_command()))
        if self.relay and (self.news or self.identity_line):
            # Last before the status, so copying it is the relay's next step, not a detail it skips.
            self.emit(STATUS_COPY_LINE if self.quiet or self.neutral else COPY_LINE)
        body = self.emit_messages()
        if self.relay and body and not self.quiet and not self.neutral:
            self.remember_block(body)
        self.control(f"STILL RUNNING after {duration(self.elapsed())}")
        return 0

    def follow_command(self) -> str:
        command = f"csa follow {self.job_id} --from {self.resume_offset()}"
        return command + (f" --window {self.window}" if self.window is not None else "")

    def question(self, record: dict[str, Any]) -> int:
        if self.relay and (self.news or self.identity_line):
            # Show the messages before the question first; the question stays open for the next call.
            return self.still_running()
        question_id = str(record["id"])
        if not re.fullmatch(r"[0-9a-f]{8}", question_id):
            # A malformed outbox record must not inject lines or shell syntax.
            self.emit(RESULT_RULE)
            self.emit_worker("Cannot relay a worker question with an invalid id.", str(record.get("text") or ""))
            self.emit(RESULT_END_RULE)
            self.control("FAILED · invalid worker question id")
            messages.mark_followed(self.job_id, {question_id})  # after the frame is written+flushed
            return 1
        # --follow: if the job stopped meanwhile, the answer continues it as a new job and `csa message`
        # follows that new job (discarding --from), instead of the keep-watching line following this one.
        answer = f"csa message {self.job_id} --reply-to {question_id} - --follow --from {self.resume_offset()}"
        if self.window is not None:
            answer += f" --window {self.window}"
        self.emit(QUESTION_RULE)
        self.emit_worker(str(record.get("text") or ""))
        self.emit(
            QUESTION_END_RULE,
            "Answer with:",
            self.command(answer),
            "(the answer text goes on stdin)",
            "Then keep watching with:",
            self.command(self.follow_command()),
        )
        self.control(f"QUESTION from the worker (id {question_id})")
        messages.mark_followed(self.job_id, {question_id})  # after the frame is written+flushed
        return 0

    # Main loop

    def run(self) -> int:
        self.status = jobs.read_status(self.job_id)
        self.header()
        # The call's wait starts before the replay below, so rebuilding state
        # from a long log counts against this call's window, not after it.
        self.call_started = time.monotonic()
        deadline = self.call_started + self.max_wait
        self.catch_up()
        if self.relay and not self.quiet and not self.neutral:
            missed = self.missed_block()
            if missed is not None:
                return self.reask(missed)
        # Back off while nothing changes (0.5s, 1s, then MAX_POLL_SECONDS); a
        # new event, fresh news or any status field change resets the next
        # sleep to POLL_SECONDS, so a change is seen within MAX_POLL_SECONDS.
        delay = POLL_SECONDS
        previous: dict[str, Any] | None = None
        while True:
            # Status first: once it says done, every event is already in the file.
            position_before, news_before = self.position, self.news_at
            self.status = jobs.read_status(self.job_id)
            current = {key: value for key, value in self.status.items() if key != "updated_at"}
            changed = current != previous
            previous = current
            done = self.status.get("state") not in jobs.ACTIVE_STATES
            if done:
                return self.finish()
            if self.status.get("state") == "queued" and self.status.get("message") and not self.queued_shown:
                self.queued_shown = True
                self.emit_worker(f"queued: {self.status['message']}")
            self.read_events(final=False)
            changed = changed or self.position != position_before or self.news_at != news_before
            self.review_lines()
            question = self.worker_messages(done=False)
            if question is not None:
                return self.question(question)
            changed = changed or self.news_at != news_before
            if self.relay:
                self.check_identity()
                if self.ready():
                    return self.still_running()
            if time.monotonic() >= deadline:
                return self.still_running()
            if changed:
                delay = POLL_SECONDS
            time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
            delay = min(delay * 2, MAX_POLL_SECONDS)  # the next sleep grows unless that poll sees a change


def failed_start(message: str, out: TextIO | None = None, job_id: str | None = None) -> int:
    """Frame a rejected relay request without creating or starting a job.

    `job_id` names the existing job a rejected message was about, so the relay retains that
    job's id after FAILED instead of adopting a minted one; an invalid id is never framed.
    """

    stream = out or sys.stdout
    shown = job_id
    if shown is not None:
        try:
            jobs.job_dir(shown)  # validates characters and length only
        except ValueError:
            shown = None
    suffix = f" · job {shown or jobs.new_job_id()} · token {secrets.token_hex(16)}"
    lines = ["[csa] CLI Subagents · rejected request" + suffix, RESULT_RULE]
    lines.extend(WORKER_PREFIX + line.translate(_DISPLAY_ESCAPES) for line in message.split("\n"))
    lines.extend((RESULT_END_RULE, "[csa] FAILED · request rejected" + suffix))
    stream.write("\n".join(lines) + "\n")
    stream.flush()
    return 1


def follow(job_id: str, start: int | None = None, max_wait: float = DEFAULT_MAX_WAIT, out: TextIO | None = None,
           window: int | None = None, marker: str | None = None) -> int:
    """Print a job's events from byte `start` until it ends, asks a question, or `max_wait` passes.

    With `window`, print only the worker's messages and return once a new one is
    complete; `marker` (the relay's inbox file name) helps find the relay's transcript.
    """

    return Follower(job_id, start, max_wait, out, window, marker).run()
