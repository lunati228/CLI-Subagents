"""The relay's first line: which model relays for which worker model, read from logs.

Nothing here comes from the prompt or the relay's instructions. The relay's own
model and effort come from the Claude Code transcript of the agent that runs
csa, where Claude Code records the model that answered each request and the
effort it sent. The worker's come from its CLI's own records: Claude Code's
init event and session transcript, Codex's rollout file (`turn_context`) and
Antigravity's init event. OpenCode's JSON output does not name the model, so
the line says so. Every value is reduced to a short plain token before display.

The same relay transcript also shows whether the relay wrote the last message
block it was given (`written_after`, `copied`), so `csa follow` can ask again.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from cli_subagents.fsutil import read_json

TAIL_BYTES = 4_000_000  # read from the end of a transcript or rollout file
SEARCH_BYTES = 64_000_000  # read from the end of one relay transcript when looking for its marker
CANDIDATES = 40  # newest subagent transcripts of the session that are searched
LABELS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "opencode": "OpenCode"}
SOURCES = {"claude": "the worker's transcript", "codex": "Codex's session log", "antigravity": "the worker's start event",
           "opencode": "OpenCode's session store"}

_NOT_TOKEN = re.compile(r"[^A-Za-z0-9._:/@+-]")
_CLAUDE_MODEL = re.compile(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?")


def clean(value: Any) -> str | None:
    """A model or effort name as a short plain token, or None."""

    text = str(value or "").strip()
    if not text or text.startswith("<"):  # Claude Code's "<synthetic>" entries name no model
        return None
    return _NOT_TOKEN.sub("", text.split("[", 1)[0])[:80] or None


def display_model(model: str) -> str:
    """`claude-haiku-5-5` reads as "Haiku 5.5"; other names stay as reported."""

    match = _CLAUDE_MODEL.fullmatch(model)
    if not match:
        return model
    family, major, minor = match.groups()
    return f"{family.capitalize()} {major}" + (f".{minor}" if minor else "")


def _letters(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _tail_lines(path: Path, limit: int = TAIL_BYTES) -> list[bytes]:
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - limit))
        lines = handle.read().splitlines()
    return lines[1:] if size > limit else lines  # the first line may be cut


def transcript_model(path: Path) -> tuple[str, str | None] | None:
    """(model, effort) of the last answered request in a Claude Code transcript."""

    try:
        lines = _tail_lines(path)
    except OSError:
        return None
    for raw in reversed(lines):
        if b'"assistant"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        message = entry.get("message")
        model = clean(message.get("model")) if isinstance(message, dict) else None
        if model:
            return model, clean(entry.get("effort"))
    return None


def rollout_settings(path: Path) -> tuple[str, str | None] | None:
    """(model, effort) from the last `turn_context` in a Codex rollout file."""

    try:
        lines = _tail_lines(path)
    except OSError:
        return None
    for raw in reversed(lines):
        if b'"turn_context"' not in raw:
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        payload = entry.get("payload") if isinstance(entry, dict) and entry.get("type") == "turn_context" else None
        model = clean(payload.get("model")) if isinstance(payload, dict) else None
        if model:
            return model, clean(payload.get("effort"))
    return None


def opencode_settings(session: str) -> tuple[str, str | None] | None:
    """(provider/model, variant) of the last answer in OpenCode v2's session store, read-only.

    OpenCode keeps sessions in `<XDG_DATA_HOME or ~/.local/share>/opencode/opencode.db` (or the
    file `OPENCODE_DB` names, which the worker inherits too); each assistant message's JSON names
    the model it used (`{"model": {"providerID", "id", "variant"}}`).
    Only the `session_message` rows of this session are read. A missing file or another schema
    means the model stays unreported.
    """

    if not re.fullmatch(r"[A-Za-z0-9_-]{4,120}", session):
        return None
    import sqlite3

    # ACCT-28: the worker's database wins. Mirrors sandbox/policy.opencode_db_paths
    # (OPENCODE_DB, then the XDG and default stores) without importing the sandbox
    # package into this display-only module.
    candidates: list[Path] = []
    override = (os.environ.get("OPENCODE_DB") or "").strip()
    if override and override != ":memory:":
        candidates.append(Path(os.path.expandvars(override)).expanduser())
    candidates.append(Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
                      / "opencode" / "opencode.db")
    candidates.append(Path.home() / ".local" / "share" / "opencode" / "opencode.db")
    for path in dict.fromkeys(candidates):
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.is_file():
            continue
        try:
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
                rows = db.execute("select data from session_message where session_id = ? order by seq desc limit 50",
                                  (session,)).fetchall()
        except (sqlite3.Error, OSError, ValueError):
            continue
        for (data,) in rows:
            try:
                model = json.loads(data).get("model") if isinstance(data, str) else None
            except (ValueError, AttributeError):
                continue
            if isinstance(model, dict) and clean(model.get("id")):
                provider = clean(model.get("providerID"))
                name = f"{provider}/{clean(model['id'])}" if provider else clean(model["id"])
                return clean(name) or name, clean(model.get("variant"))
    return None


def relay_transcript(markers: list[str], env: Mapping[str, str] | None = None) -> Path | None:
    """The transcript of the Claude Code subagent that runs csa: the newest one naming a marker.

    Claude Code stores a session's subagents under
    `<config>/projects/<project>/<session>/subagents/agent-<id>.jsonl`. The
    markers (the relay's inbox file name, the job ID) appear in the relay's own
    tool calls and results, so only that agent's transcript contains them. They
    are recent, so a long transcript is searched from its end.
    """

    env = os.environ if env is None else env
    session = env.get("CLAUDE_CODE_SESSION_ID") or ""
    needles = [marker.encode() for marker in markers if marker and re.fullmatch(r"[A-Za-z0-9._-]+", marker)]
    if not needles or not re.fullmatch(r"[A-Za-z0-9-]{8,80}", session):
        return None
    root = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    try:
        found = [(path.stat().st_mtime, path) for path in root.glob(f"*/{session}/subagents/agent-*.jsonl")]
    except OSError:
        return None
    for _mtime, path in sorted(found, reverse=True)[:CANDIDATES]:
        meta = read_json(path.with_name(path.name[: -len(".jsonl")] + ".meta.json"), {}) or {}
        agent_type = str(meta.get("agentType") or "") if isinstance(meta, dict) else ""
        if agent_type and not agent_type.startswith("cli-subagents:"):
            continue
        try:
            with open(path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - SEARCH_BYTES))
                data = handle.read()
        except OSError:
            continue
        if any(needle in data for needle in needles):
            return path
    return None


def relay_identity(markers: list[str], env: Mapping[str, str] | None = None) -> tuple[str, str | None] | None:
    path = relay_transcript(markers, env)
    return transcript_model(path) if path else None


def _result_text(content: Any) -> str:
    if isinstance(content, list):
        return "\n".join(str(item.get("text") or "") for item in content if isinstance(item, dict))
    return str(content or "")


def _results(content: list[Any]) -> list[str]:
    return [_block_key(_result_text(item.get("content"))) for item in content
            if isinstance(item, dict) and item.get("type") == "tool_result"]


def _block_key(text: str) -> str:
    """Text as compared with a tool result: Windows line endings and trailing spaces don't count."""

    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").split("\n"))


def _entries(path: Path) -> list[tuple[str, list[Any]]]:
    entries: list[tuple[str, list[Any]]] = []
    for raw in _tail_lines(path):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and entry.get("type") in ("user", "assistant"):
            entries.append((entry["type"], content))
    return entries


def _deliveries(entries: list[tuple[str, list[Any]]]) -> list[tuple[list[str], str | None]]:
    """(tool-result texts, relay text after it) per tool result, in transcript order.

    A delivery's written text is None until a later tool result closes its turn,
    as in `written_after`.
    """

    deliveries: list[list[Any]] = []
    for kind, content in entries:
        if kind == "user" and _results(content):
            deliveries.append([_results(content), []])
        elif kind == "assistant" and deliveries:
            deliveries[-1][1] += [str(item.get("text") or "") for item in content
                                  if isinstance(item, dict) and item.get("type") == "text"]
    # Only a delivery followed by another one is closed; the last turn may be unwritten yet.
    return [(texts, "\n".join(written) if index + 1 < len(deliveries) else None)
            for index, (texts, written) in enumerate(deliveries)]


def _framed_runs(text: str) -> list[str]:
    """Maximal runs of `| `-prefixed lines (follow.WORKER_PREFIX) in a tool result."""

    runs, current = [], []
    for line in _block_key(text).split("\n"):
        if line == "|" or line.startswith("| "):
            current.append(line)
        elif current:
            runs.append("\n".join(current))
            current = []
    if current:
        runs.append("\n".join(current))
    return runs


def written_after_each(path: Path, needles: list[str]) -> list[str | None]:
    """The relay's text after each needle's own delivery, in order; None while unclosed or unseen.

    ACCT-27: `written_after` searches backward for the newest result containing the
    needle, so a later block that begins with an earlier block's line acknowledged
    the skipped earlier block. Here deliveries are consumed in order (a cursor):
    each needle binds a distinct delivery, preferring an exact framed run (the
    needle as a whole `| `-block) over a mere substring, so a block that is only a
    prefix of a later block cannot steal the later block's delivery.
    """

    try:
        deliveries = _deliveries(_entries(path))
    except OSError:
        return [None] * len(needles)
    framed = [
        ([_block_key(text) for text in texts], [run for text in texts for run in _framed_runs(text)], written)
        for texts, written in deliveries
    ]
    written_texts: list[str | None] = []
    cursor = 0
    for needle in needles:
        key = _block_key(needle)
        chosen = next((index for index in range(cursor, len(framed)) if key in framed[index][1]), None)
        if chosen is None:
            chosen = next((index for index in range(cursor, len(framed))
                           if any(key in text for text in framed[index][0])), None)
        if chosen is None:
            written_texts.append(None)
        else:
            written_texts.append(framed[chosen][2])
            cursor = chosen + 1
    return written_texts


def written_after(path: Path, needle: str) -> str | None:
    """The relay's own text between the last tool result containing `needle` and the next tool result.

    None while that turn isn't closed by a later tool result, or if no result has `needle`.
    Claude Code can run the relay's next command before it writes the relay's turn to the
    file, so text after the newest result proves nothing yet. Once the next tool result is
    on disk, the turn before it is too: the file is append-only and in order.
    """

    try:
        entries = _entries(path)
    except OSError:
        return None
    needle = _block_key(needle)
    start = next((index for index in range(len(entries) - 1, -1, -1) if entries[index][0] == "user"
                  and any(needle in text for text in _results(entries[index][1]))), None)
    if start is None:
        return None
    texts: list[str] = []
    for kind, content in entries[start + 1:]:
        if kind == "user" and _results(content):
            return "\n".join(texts)
        if kind == "assistant":
            texts += [str(item.get("text") or "") for item in content
                      if isinstance(item, dict) and item.get("type") == "text"]
    return None


_PLAIN = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
                        " ": " "})


def _plain(text: str) -> str:
    return " ".join(text.translate(_PLAIN).split()).lower()


def copied(block: str, written: str) -> bool:
    """Whether the relay wrote the block, allowing straight quotes and changed spacing.

    ACCT-26: no similarity fallback. A 90% character match accepted "Do deploy…"
    as a copy of "Do not deploy…", reversing the meaning; only the full
    normalized block appearing in the written text counts as a copy.
    """

    want, got = _plain(block), _plain(written)
    return not want or want in got


class WorkerRecord:
    """What the worker's own events say about it, collected while following."""

    def __init__(self, runtime: str) -> None:
        self.runtime = runtime
        self.model: str | None = None
        self.session = ""
        self.answered = False  # the worker produced output after starting

    def observe(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if self.runtime == "claude":
            if kind == "system" and event.get("subtype") == "init":
                self.model = clean(event.get("model"))
                self.session = str(event.get("session_id") or "")
                self.answered = False
            elif kind == "assistant" and self.session:
                self.answered = True
        elif self.runtime == "codex":
            if kind == "thread.started":
                self.session = str(event.get("thread_id") or "")
                self.answered = False
            elif kind in ("item.started", "item.completed") and self.session:
                self.answered = True
        elif self.runtime == "antigravity":
            if event.get("event") == "init":
                init = event.get("init")
                self.model = clean(init.get("model")) if isinstance(init, dict) else None
                self.answered = True
        elif self.runtime == "opencode":
            session = str(event.get("sessionID") or "")
            if session and session != self.session:  # a new attempt runs a new session
                self.session, self.answered = session, False
            if kind in ("text", "tool_use", "step_finish") and self.session:
                self.answered = True


@dataclass
class Worker:
    model: str | None
    effort: str | None
    source: str | None


def _account_home(runtime: str, account: str | None) -> Path | None:
    from cli_subagents.config import load_config

    try:
        found = load_config().runtime(runtime).find(account or "primary")
    except Exception:  # identity is display text; a config problem never stops a follow
        return None
    return found.home if found else None


def worker_identity(record: WorkerRecord, account: str | None, final: bool = False) -> Worker | None:
    """The worker's model and effort, or None while its records aren't written yet."""

    runtime = record.runtime
    if runtime == "opencode":
        if not (record.answered or final):
            return None  # OpenCode stores the model with the first answer
        found = opencode_settings(record.session) if record.session else None
        return Worker(found[0], found[1], SOURCES["opencode"]) if found else Worker(None, None, None)
    if runtime == "claude":
        if not (record.answered or final):
            return None  # the transcript entry follows the first answer
        home = _account_home(runtime, account) if record.session else None
        if home and re.fullmatch(r"[A-Za-z0-9-]+", record.session):
            for path in (home / "projects").glob(f"*/{record.session}.jsonl"):
                found = transcript_model(path)
                if found:
                    return Worker(found[0], found[1], SOURCES["claude"])
        return Worker(record.model, None, "the worker's start event" if record.model else None)
    if runtime == "codex":
        if record.session:
            from cli_subagents.runtimes.codex import find_rollout

            home = _account_home(runtime, account)
            rollout = find_rollout(home, record.session) if home else None
            found = rollout_settings(rollout) if rollout else None
            if found:
                return Worker(found[0], found[1], SOURCES["codex"])
        return Worker(None, None, None) if (record.answered or final) else None
    if runtime == "antigravity":
        if record.model:
            return Worker(record.model, None, SOURCES["antigravity"])
        return Worker(None, None, None) if final else None
    return Worker(None, None, None)


def sentence(relay: tuple[str, str | None] | None, worker: Worker, runtime: str,
             asked_model: str | None, asked_effort: str | None) -> str:
    """One plain line for the relay to copy as its first message."""

    label = LABELS.get(runtime, runtime)
    me = "I'm the relay agent"
    if relay:
        me = f"I'm {display_model(relay[0])}" + (f" (effort {relay[1]})" if relay[1] else "") + ", the relay agent"
    target = label
    if worker.model:
        target += f" {display_model(worker.model)}" + (f" (effort {worker.effort})" if worker.effort else "")
    text = f"{me} for {target}."
    sources = (["my transcript"] if relay else []) + ([worker.source] if worker.model and worker.source else [])
    if sources:
        text += " Read from " + " and ".join(sources) + "."
    # ACCT-29: compare what the adapter sent, not the user's spelling (Codex "max"
    # goes out as "xhigh"; OpenCode "provider/model#max" runs provider/model at
    # variant "max"). Normalize the raw spelling first, because clean() drops the
    # `#` variant separator. A mismatch is still reported in the original spelling.
    raw_model = str(asked_model or "").strip()
    asked_model, asked_effort = clean(asked_model), clean(asked_effort)
    compare_model, compare_effort, effort_shown, model_shown = asked_model, asked_effort, asked_effort, asked_model
    if runtime == "opencode" and raw_model:
        from cli_subagents.plans import normalize_model

        normalized_model, normalized_effort = normalize_model(runtime, raw_model, asked_effort)
        compare_model, compare_effort = clean(normalized_model), clean(normalized_effort)
        effort_shown = compare_effort
        model_shown = re.sub(r"[^A-Za-z0-9._:/@+#-]", "", raw_model)[:80] or asked_model
    elif runtime == "codex" and asked_effort:
        from cli_subagents.runtimes.codex import codex_effort

        compare_effort = codex_effort(asked_effort.lower())
    if not worker.model:
        text += f" {label} didn't report which model it runs" + (f"; asked for {model_shown}." if model_shown else ".")
    else:
        if compare_model and _letters(compare_model) not in _letters(worker.model):
            text += f" Asked for {model_shown}, but the worker reports {worker.model}."
        if compare_effort and worker.effort and compare_effort.lower() != worker.effort.lower():
            text += f" Asked for effort {effort_shown}, but the worker reports {worker.effort}."
    if not relay:
        text += " My own model isn't visible from here."
    return text
