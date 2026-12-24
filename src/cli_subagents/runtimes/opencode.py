"""OpenCode v2 workers: private server, JSON events and native user settings.

The primary uses OpenCode's normal XDG directories and configured providers.
Read/edit jobs load a generated plugin that applies csa's fixed review rules,
then the reviewer chain, and fails closed. On supported Windows, individual
shell commands run in csa's MXC sandbox. OpenCode, its file tools and reviewers
stay on the host with normal configuration, sessions and logins.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
from typing import Any

from cli_subagents import mcp_translate, messages, opencode_review
from cli_subagents.agy_review import write_context
from cli_subagents.config import Account, RuntimeConfig, home, jobs_dir, state_dir
from cli_subagents.fsutil import find_program, locate_program, make_private_dir, no_window_kwargs, python_executable, write_text
from cli_subagents.runtimes.base import (
    AUTH, ERROR, PARENT_SERVER, STATUS_NOTE, SUCCESS, USAGE_LIMIT, WORKER_TOOLS_NOTE,
    AttemptResult, JobSpec, Launch, apply_proxy_env, cached_probe, clean_environment, effective_proxy,
    env_fingerprint, parent_server, thinks_aloud,
)
from cli_subagents.runtimes.reviewers import OPENCODE_REVIEW_BUDGET, build_chain

# RT-35: single source in opencode_review (the plugin's fallback default).
DEFAULT_MODEL = opencode_review.DEFAULT_MODEL
# Every run starts on this unavailable model. Only csa's plugin switches the
# session to the real model, so a plugin that fails to load stops the job with
# "Model unavailable" before any provider request (OpenCode only logs plugin
# load failures and carries on).
GATE_MODEL = "cli-subagents/gate-not-ready"
# Free Zen models whose terms allow data use or logging (Zen privacy table,
# 2026-10-26). The plugin blocks requests to them unless they are the model the
# user selected. Entries ending in "-" are id prefixes.
RESTRICTED_FREE = ("big-pickle", "mimo-", "flint-", "nemotron-")
# csa efforts use the same words as OpenCode's variant ids (packages/core/src/variant.ts).
VARIANT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# OpenCode substitutes {env:NAME} raw and keeps the result if the JSON still
# parses (packages/core/src/config/variable.ts), so `D:\tools` would turn into a
# tab. A value that always breaks the raw pass forces the JSON-escaped pass.
FORCE_ESCAPE_VARIABLE = "CSA_OPENCODE_FORCE_ESCAPE"
WORKER_AGENT = "csa-worker"
WORKER_NOTE = (
    "[You are running as a delegated subagent for another agent session, which will read your "
    "final message. Work only on this task, stay inside its scope, and end with a short summary "
    "of what you did, the result, and anything left open."
)
GATE_NOTE = (
    " CLI Subagents' review gate approves or denies your tool calls: fixed rules first, then reviewer "
    "models for commands and other actions the rules can't settle. If denied, don't repeat "
    "the action; find another way, ask the main session for permission if you need exactly that action "
    "(its clear yes counts), or say what you couldn't do. The reviewer sees your last message, so say in one "
    "short sentence what an unusual command is for."
)
SANDBOX_GATE_NOTE = (
    " Your shell commands run in csa's OS sandbox; OpenCode's own file tools use the review gate. "
    "Commands approved by a fixed rule have no internet access; ordinary builds and tests can still reach "
    "servers on this PC. If a command fails only because it needs the network, run it again with the comment "
    "`# needs-network` and a reviewer decides. Files outside the workspaces and credential stores are not writable, "
    "and git metadata is read-only."
)
# RT-35: the model the plugin will actually select. The plugin resolves, in order: the
# job/csa-config model, the build agent's model, OpenCode's native default, then csa's
# DEFAULT_MODEL fallback (opencode_review.plugin_source). The adapter can only see the
# first two from files/env (OPENCODE_CONFIG_CONTENT as `generated`, the user config under
# the runtime primary, and the host env when follow recomputes), which mirrors what the
# plugin's merged editor sees for guarded jobs (project config disabled there).


def _configured_model(data: Any) -> str | None:
    """The model a parsed OpenCode config dict selects (build agent first, then top level)."""

    if not isinstance(data, dict):
        return None
    for key in ("agent", "agents"):
        agents = data.get(key)
        if isinstance(agents, dict):
            build = agents.get("build")
            if isinstance(build, dict):
                model = build.get("model")
                if isinstance(model, str) and model.strip():
                    return model.strip().partition("#")[0]
    model = data.get("model")
    return model.strip().partition("#")[0] if isinstance(model, str) and model.strip() else None


def _loads_jsonc(text: str) -> Any:
    """Parse JSON, tolerating // and /* */ comments and trailing commas (opencode.jsonc)."""

    try:
        return json.loads(text)
    except ValueError:
        pass
    out: list[str] = []
    index = 0
    in_string = False
    escaped = False
    while index < len(text):
        char = text[index]
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
        elif text.startswith("//", index):
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = len(text) if end < 0 else end + 2
        else:
            out.append(char)
            index += 1
    stripped = "".join(out)
    try:
        return json.loads(stripped)
    except ValueError:
        return json.loads(re.sub(r",(\s*[}\]])", r"\1", stripped))


ENV_REF_RE = re.compile(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}")


def _collect_env_refs(value: Any, found: set[str]) -> None:
    if isinstance(value, str):
        found.update(ENV_REF_RE.findall(value))
    elif isinstance(value, dict):
        for key, item in value.items():
            _collect_env_refs(key, found)
            _collect_env_refs(item, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_env_refs(item, found)


def referenced_provider_env(config: RuntimeConfig) -> set[str]:
    """Env names the user's OpenCode provider config references as {env:NAME} (RT-29).

    Reuses native_default_model's sources: the host OPENCODE_CONFIG_CONTENT and the
    user config files under the runtime primary. Only the `provider` subtree is
    scanned (options/apiKey-style fields), recursively.
    """

    found: set[str] = set()
    data_items: list[Any] = []
    content = os.environ.get("OPENCODE_CONFIG_CONTENT")
    if content:
        try:
            data_items.append(_loads_jsonc(content))
        except ValueError:
            pass
    for name in ("opencode.json", "opencode.jsonc"):
        try:
            text = (config.primary / name).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            data_items.append(_loads_jsonc(text))
        except ValueError:
            continue
    for data in data_items:
        if isinstance(data, dict):
            _collect_env_refs(data.get("provider"), found)
    return found


def native_default_model(config: RuntimeConfig, generated: dict[str, Any] | None = None) -> str | None:
    """OpenCode's own model choice as the adapter/follow can read it, or None.

    `generated` (the OPENCODE_CONFIG_CONTENT dict launch built) wins when given;
    otherwise the host env copy and the user config files under the runtime primary.
    """

    if generated is not None:
        model = _configured_model(generated)
        if model:
            return model
    content = os.environ.get("OPENCODE_CONFIG_CONTENT")
    if content:
        try:
            model = _configured_model(json.loads(content))
        except ValueError:
            model = None
        if model:
            return model
    for name in ("opencode.json", "opencode.jsonc"):
        try:
            text = (config.primary / name).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            model = _configured_model(_loads_jsonc(text))
        except ValueError:
            continue
        if model:
            return model
    return None


def effective_model(config: RuntimeConfig, explicit: str | None = None,
                    generated: dict[str, Any] | None = None) -> str:
    """The model the plugin will select for this job: explicit, else native, else DEFAULT_MODEL."""

    given = (explicit or config.default_model or "").strip()
    if given:
        return given.partition("#")[0]
    return native_default_model(config, generated) or DEFAULT_MODEL


# The plugin's backstop for one gate check. The whole reviewer chain for one tool
# call (a patch touching several reviewed files makes one chain per file) shares
# OPENCODE_REVIEW_BUDGET (240 s); each reviewer gets an even share of what is left.
REVIEW_HOOK_SECONDS = 300
# v2.1.4 prints "opencode v2.1.4"; without the optional "v", \b would skip to "1.4".
VERSION_RE = re.compile(r"\bv?(\d+)\.\d+(?:\.\d+)?")
LIMIT_RE = re.compile(r"rate.?limit|usage limit|quota|too many requests|\b429\b", re.IGNORECASE)
# RT-26: OS storage failures mention quota too, but they are not provider exhaustion.
# Typed provider kinds (provider.rate-limit / provider.quota) bypass this text guard.
STORAGE_RE = re.compile(
    r"disk quota|storage quota|no space left|\benospc\b|\bedquot\b|disk full"
    r"|not enough (?:disk )?space|insufficient (?:disk )?space"
    r"|(?:disk|storage|device)[^\n]{0,40}quota exceeded"
    r"|quota exceeded[^\n]{0,40}(?:disk|storage|device|enospc|edquot)"
    r"|(?:could not|couldn't|failed to|cannot|can't|unable to) write[^\n]{0,60}(?:session|disk|storage|file)"
    r"|write[^\n]{0,40}session[^\n]{0,40}(?:disk|storage|space|quota|failed|error)",
    re.IGNORECASE,
)


def _without_storage_errors(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not STORAGE_RE.search(line))
AUTH_RE = re.compile(r"\b401\b|unauthorized|authentication (?:failed|required)|invalid (?:api )?key|not logged in", re.IGNORECASE)
CAPACITY_RE = re.compile(r"\boverloaded\b|\bat capacity\b|no capacity|high demand|\b503\b.*unavailable", re.IGNORECASE)
# Failures between this PC and the provider. Judged on OpenCode's own error event only, never
# on stderr or worker text, which can quote the same words.
INTERRUPTION_KINDS = {"provider.transport": "connection lost", "provider.timeout": "provider timed out",
                      "provider.internal": "provider server error"}
CONNECTION_RE = re.compile(
    r"^(?:Transport: |Connection lost while reading the response: )?"
    r"(?:ECONNREFUSED|ECONNRESET|ECONNABORTED|EACCES|ETIMEDOUT|ENETUNREACH|EHOSTUNREACH|ENOTFOUND|EAI_AGAIN)\b"
    r".*(?:connect|socket)", re.IGNORECASE | re.DOTALL)
# `opencode run` cancels a form nobody can answer (web search's provider choice) and then exits 1,
# even when the model went on and finished its answer.
CANCELLED_INPUT_RE = re.compile(r"^Cancelled a request for input this run cannot answer\b")
MODEL_UNAVAILABLE_RE = re.compile(r"Model unavailable: (\S+)")
VARIANT_UNAVAILABLE_RE = re.compile(r"Variant unavailable for (\S+): (\S+)")


def _path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _inside(path: Path, folder: Path) -> bool:
    p, f = _path_key(path), _path_key(folder)
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


def _safe_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _safe_resolved(path: Path, allowed_roots: list[Path]) -> Path | None:
    """Resolve `path` and require it to stay inside `allowed_roots` and out of secret/network locations."""

    from cli_subagents.agy_review import paths as review_paths

    raw = str(path)
    if review_paths.network_path(raw):
        return None
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    real_str = str(real)
    if review_paths.network_path(real_str):
        return None
    matching = next((root for root in allowed_roots if _inside(real, root)), None)
    if matching is None:
        return None
    if review_paths.secret_reason(real_str, [str(Path.home())], trusted=str(matching)):
        return None
    return real


def _safe_dir_markdown_files(directory: Path, allowed_roots: list[Path]) -> list[str] | None:
    """Verified markdown files inside a project instruction folder, never following links outside `allowed_roots`."""

    root_real = _safe_resolved(directory, allowed_roots)
    if root_real is None or not _safe_is_dir(directory):
        return None
    found: list[str] = []
    visited = {_path_key(root_real)}
    try:
        for current, dirs, files in os.walk(directory, followlinks=False):
            for name in list(dirs):
                sub = Path(current) / name
                real_sub = _safe_resolved(sub, allowed_roots)
                if real_sub is None or _path_key(real_sub) in visited:
                    dirs.remove(name)
                    continue
                visited.add(_path_key(real_sub))
            for name in files:
                if not name.lower().endswith(".md"):
                    continue
                candidate = Path(current) / name
                if _safe_resolved(candidate, allowed_roots) is not None:
                    found.append(str(candidate))
    except OSError:
        return None
    return sorted(found)


def _safe_skill_dir(directory: Path, allowed_roots: list[Path]) -> bool:
    """True only when `directory` and every entry inside it resolve inside `allowed_roots`."""

    root_real = _safe_resolved(directory, allowed_roots)
    if root_real is None or not _safe_is_dir(directory):
        return False
    visited = {_path_key(root_real)}
    stack = [directory]
    while stack:
        current = stack.pop()
        try:
            entries = list(current.iterdir())
        except OSError:
            return False
        for entry in entries:
            real_entry = _safe_resolved(entry, allowed_roots)
            if real_entry is None:
                return False
            if _safe_is_dir(entry):
                key = _path_key(real_entry)
                if key not in visited:
                    visited.add(key)
                    stack.append(entry)
    return True


# Project instruction files a host reads from parent folders, relative to that folder.
PARENT_INSTRUCTION_NAMES = {"claude.md", ".claude/claude.md", "claude.local.md", ".claude/rules", "agents.md",
                            "agents.override.md", "gemini.md", ".agents/rules"}


def _validated_parent_context(
    parent: dict[str, Any], workspaces: list[str], warnings: list[str]
) -> tuple[list[str], list[str], list[str]]:
    """Separate trusted global parent paths from project-controlled paths and validate project targets."""

    allowed_roots = [Path(root).resolve() for root in workspaces]
    has_global = "global_instructions" in parent or "global_skills" in parent
    global_inst = {_path_key(item) for item in parent.get("global_instructions") or []}
    global_skills = {_path_key(item) for item in parent.get("global_skills") or []}

    def is_trusted_global(value: str, global_keys: set[str]) -> bool:
        if has_global:
            return _path_key(value) in global_keys
        lexical = Path(os.path.abspath(value))
        return not any(_inside(lexical, root) for root in allowed_roots)

    def roots_for(path: Path) -> list[Path]:
        # A project file of a parent folder (a workspace-level CLAUDE.md, say) may resolve only
        # inside that parent folder; everything else stays inside the workspaces.
        lexical = Path(os.path.abspath(path))
        for root in allowed_roots:
            for ancestor in root.parents:
                try:
                    relative = lexical.relative_to(ancestor)
                except ValueError:
                    continue
                if relative.as_posix().lower() in PARENT_INSTRUCTION_NAMES:
                    return [ancestor]
        return allowed_roots

    instructions: list[str] = []
    skills: list[str] = []
    read_paths: list[str] = []
    for value in parent.get("instructions") or []:
        path = Path(value)
        roots = roots_for(path)
        if is_trusted_global(value, global_inst):
            selected = str(path / "**" / "*.md") if _safe_is_dir(path) else str(path)
            if selected not in instructions:
                instructions.append(selected)
            read_paths.append(str(path))
            continue
        if _safe_is_dir(path):
            verified = _safe_dir_markdown_files(path, roots)
            if verified is None:
                warnings.append(f"skipped project instruction folder outside permitted roots: {value}")
                continue
            for item in verified:
                if item not in instructions:
                    instructions.append(item)
                read_paths.append(item)
        elif _safe_resolved(path, roots) is not None:
            if str(path) not in instructions:
                instructions.append(str(path))
            read_paths.append(str(path))
        else:
            warnings.append(f"skipped project instruction outside permitted roots: {value}")
    for value in parent.get("skills") or []:
        path = Path(value)
        if is_trusted_global(value, global_skills):
            skills.append(str(path))
            read_paths.append(str(path))
            continue
        if _safe_skill_dir(path, allowed_roots):
            skills.append(str(path))
            read_paths.append(str(path))
        else:
            warnings.append(f"skipped project skill folder outside permitted roots: {value}")
    return instructions, skills, list(dict.fromkeys(read_paths))


def project_context(cwd: str, *, workspaces: list[str] | None = None) -> tuple[list[str], list[str]]:
    """AGENTS.md files and project skill folders OpenCode would find on its own.

    Turning off project config (OPENCODE_DISABLE_PROJECT_CONFIG) also stops
    OpenCode v2.1.4 from discovering these text-only sources, so csa lists them
    in `instructions` and `skills` instead. Like config/plugin/instruction.ts,
    AGENTS.md is read from the cwd up to the home folder when the cwd is inside
    it, else up to the repository root; like config/discovery.ts, `.claude` and
    `.agents` skill folders come from the cwd and every parent except the
    global ones in the home folder. Links resolving outside their permitted
    roots are skipped.
    """

    start = Path(cwd).resolve()
    user_home = Path.home().resolve()
    root = next((folder for folder in (start, *start.parents) if _safe_exists(folder / ".git")), start)
    stop = user_home if _inside(start, user_home) else root
    extra_roots = [Path(item).resolve() for item in (workspaces or [])]
    instructions: list[str] = []
    folder = start
    while True:
        candidate = folder / "AGENTS.md"
        allowed = [root, *extra_roots] if _inside(folder, root) else [folder]
        if _safe_is_file(candidate) and _safe_resolved(candidate, allowed) is not None:
            instructions.append(str(candidate))
        if _path_key(folder) == _path_key(stop) or folder.parent == folder or not _inside(folder.parent, stop):
            break
        folder = folder.parent
    skills: list[str] = []
    for ancestor in (start, *start.parents):
        if _path_key(ancestor) == _path_key(user_home):
            continue
        allowed = [root, *extra_roots] if _inside(ancestor, root) else [ancestor]
        for name in (".claude", ".agents"):
            skill_dir = ancestor / name / "skills"
            if _safe_is_dir(skill_dir) and _safe_skill_dir(skill_dir, allowed):
                skills.append(str(skill_dir))
    return instructions, skills


def _midnight() -> float:
    now = datetime.now(timezone.utc)
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class OpenCodeParser:
    """The v2 event stream has finished text parts and per-step usage, no final result."""

    def __init__(self) -> None:
        self.session_id: str | None = None
        self.last_text = ""
        self.last_reasoning = ""
        self.init: dict[str, Any] = {}
        self.tool_uses = 0
        self.last_tool: str | None = None
        self.errors: list[dict[str, Any]] = []
        self.cost_usd = 0.0
        self.usage: dict[str, Any] = {}
        self.num_turns = 0
        self._step_text = False
        self._step_reason = ""
        self._retry_error: dict[str, Any] | None = None  # the provider error OpenCode is still retrying
        self._seen: set[tuple[str, str]] = set()
        self._events = 0

    def feed(self, event: dict[str, Any]) -> dict[str, Any] | None:
        kind = str(event.get("type") or "")
        if kind == "retry" and isinstance(event.get("error"), dict):
            self._retry_error = event["error"]
            return None
        if kind not in ("text", "reasoning", "tool_use", "step_start", "step_finish", "error"):
            return None
        self._events += 1
        if event.get("sessionID"):
            self.session_id = str(event["sessionID"])
        part = event.get("part")
        part = part if isinstance(part, dict) else {}
        # v2 reconciles missed text at EOF; replayed parts must not double-count usage/tools.
        part_id = part.get("id")
        if part_id:
            key = (kind, str(part_id))
            if key in self._seen:
                return None
            self._seen.add(key)
        if kind != "error":
            self._retry_error = None  # the retry got through
        if kind == "step_start":
            self._step_text, self._step_reason = False, ""
        elif kind == "text" and str(part.get("text") or "").strip():
            self.last_text = str(part["text"])
            self._step_text = True
        elif kind == "reasoning":
            self.last_reasoning = str(part.get("text") or "")
        elif kind == "tool_use":
            self.tool_uses += 1
            self.last_tool = str(part.get("tool") or "unknown")
        elif kind == "step_finish":
            self.num_turns += 1
            self._step_reason = str(part.get("reason") or "")
            if _numeric(part.get("cost")):
                self.cost_usd += float(part["cost"])
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                self._add_usage(self.usage, tokens)
        elif kind == "error":
            error = event.get("error")
            self.errors.append(error if isinstance(error, dict) else {"message": str(error or "unknown error")})
        return None

    def _add_usage(self, target: dict[str, Any], values: dict[str, Any]) -> None:
        for key, value in values.items():
            if _numeric(value):
                target[key] = target.get(key, 0) + value
            elif isinstance(value, dict):
                nested = target.setdefault(key, {})
                if isinstance(nested, dict):
                    self._add_usage(nested, value)

    def progress(self) -> dict[str, Any]:
        result: dict[str, Any] = {"tool_uses": self.tool_uses, "last_tool": self.last_tool, "last_text": self.last_text[-600:]}
        if self.last_reasoning:
            result["last_reasoning"] = self.last_reasoning[-600:]
        if self.errors:
            result["warnings"] = [self._message(error)[:300] for error in self.errors[-5:]]
        return result

    @staticmethod
    def _message(error: dict[str, Any]) -> str:
        data = error.get("data")
        return str(error.get("message") or (data.get("message") if isinstance(data, dict) else "") or error.get("name") or "OpenCode error")

    @staticmethod
    def _no_route(details: str, common: dict[str, Any]) -> AttemptResult | None:
        """OpenCode's provider.no-route errors for csa's explicit model selection, in plain words."""

        variant = VARIANT_UNAVAILABLE_RE.search(details)
        if variant:
            model, name = variant.group(1), variant.group(2).rstrip(".")
            message = (f"OpenCode model {model} has no '{name}' variant, so no model request was made. "
                       "Choose an effort the model offers (OpenCode's catalog lists low, high and max for "
                       f"{DEFAULT_MODEL}) or leave effort out.")
            return AttemptResult(ERROR, message=message, error_text=details[-4000:], **common)
        unavailable = MODEL_UNAVAILABLE_RE.search(details)
        if unavailable and unavailable.group(1).rstrip(".") == GATE_MODEL:
            return AttemptResult(ERROR, message="CLI Subagents' OpenCode plugin did not load or did not finish setup, "
                                 "so the job was stopped before any model request. OpenCode logs the reason as a "
                                 "plugin warning (see `opencode run --help` for --print-logs).",
                                 error_text=details[-4000:], **common)
        if unavailable:
            model = unavailable.group(1).rstrip(".")
            return AttemptResult(ERROR, message=f"OpenCode model {model} is not available here (check `opencode models`). "
                                 "csa does not fall back to another model.", error_text=details[-4000:], **common)
        return None

    def finish(self, exit_code: int | None, stderr_tail: str) -> AttemptResult:
        common = {"session_id": self.session_id, "text": self.last_text, "usage": self.usage or None,
                  "cost_usd": self.cost_usd if self.num_turns else None, "num_turns": self.num_turns or None}
        if exit_code == 0 and not self.errors and self._events:
            return AttemptResult(SUCCESS, **common)
        # The latest step ended the turn with text, so the answer is complete.
        if self._step_text and self._step_reason == "stop" and self.errors and all(
                CANCELLED_INPUT_RE.search(self._message(item)) for item in self.errors):
            return AttemptResult(SUCCESS, message=f"finished; {self._message(self.errors[-1])}", **common)
        # `opencode run` reports only its first failure, so an earlier cancelled form hides the error
        # that really stopped the turn (v2.4.2 and v2.5.1). Judge the one it was retrying instead.
        hidden = bool(self.errors) and all(CANCELLED_INPUT_RE.search(self._message(item)) for item in self.errors)
        if hidden and self._retry_error:
            self.errors.append(self._retry_error)
            hidden = False
        error = self.errors[-1] if self.errors else {}
        kind = str(error.get("type") or "")
        details = "\n".join([*(self._message(item) for item in self.errors), stderr_tail]).strip()
        # Old error shapes are parsed for a clear failure, even though v1 launches are refused.
        serial = json.dumps(error, ensure_ascii=False)
        message = next((line.strip() for line in details.splitlines() if line.strip()), "")[:400]
        if error is self._retry_error:
            message = self._message(error)[:400] or message
        no_route = self._no_route(details, common)
        if no_route is not None:
            return no_route
        if kind == "provider.free-limit" or "FreeUsageLimitError" in serial:
            resets = _midnight()
            when = datetime.fromtimestamp(resets, timezone.utc).strftime("%Y-%m-%d 00:00 UTC")
            return AttemptResult(USAGE_LIMIT, message=f"OpenCode's shared free-model limit was reached; it resets at {when}. "
                                 "Changing accounts does not add free quota; models outside the free tier are not blocked.", resets_at=resets, no_rotation=True, account_cooldown=False,
                                 error_text=details[-4000:], **common)
        if kind == "provider.auth" or AUTH_RE.search(details):
            return AttemptResult(AUTH, message=message or "OpenCode provider authentication failed", error_text=details[-4000:], **common)
        if kind in ("provider.internal", "unknown", "") and CAPACITY_RE.search(details):
            return AttemptResult(ERROR, message=message or "OpenCode model is at capacity", at_capacity=True,
                                 error_text=details[-4000:], **common)
        if kind in ("provider.rate-limit", "provider.quota") or LIMIT_RE.search(_without_storage_errors(details)):
            delay = error.get("retryAfterMs")
            reset = time.time() + float(delay) / 1000 if _numeric(delay) and delay > 0 else None
            return AttemptResult(USAGE_LIMIT, message=message or "OpenCode provider usage limit reached", resets_at=reset,
                                 error_text=details[-4000:], **common)
        detail = message or ("no JSON events" if not self._events else "run failed")
        interruption = INTERRUPTION_KINDS.get(kind, "")
        if not interruption and kind in ("unknown", "") and error and CONNECTION_RE.search(self._message(error)):
            interruption = INTERRUPTION_KINDS["provider.transport"]
        if hidden:
            # A resumed run is a new process: it either carries on or reports the real error.
            interruption = "stopped by an error OpenCode did not report"
        return AttemptResult(ERROR, message=f"opencode exited with status {exit_code}: {detail}", interruption=interruption,
                             error_text=details[-4000:], **common)


class OpenCodeRuntime:
    name = "opencode"
    # The runner enables the integration; the worker itself remains on the host.
    sandbox_integration = "opencode"
    # `run -s <id>` resolves the session's own saved folder, not the caller's
    # (packages/cli/src/session-target.ts in v2.4.2), so a continuation can't move it.
    resume_folder_fixed = ("OpenCode continues a session in the folder it started in, so a continuation can't "
                           "change its folder")

    def __init__(self) -> None:
        self._checked: tuple[tuple[str, ...], str | None] | None = None

    def find_binary(self, config: RuntimeConfig) -> list[str] | None:
        if not getattr(config, "enabled", True):
            return None
        override = os.environ.get("CLI_SUBAGENTS_OPENCODE_COMMAND")
        if override:
            return list(json.loads(override))
        found = locate_program(config.binary) if config.binary else find_program("opencode")
        if not found:
            return None
        path = Path(found)
        if path.suffix.lower() in (".cmd", ".bat", ".ps1"):
            # Bypass cmd/PowerShell shims, including v1 so --version can explain the mismatch.
            # The published v2 package links the native binary itself; source builds use a Node launcher.
            native = path.parent / "node_modules/@opencode/cli/bin/opencode.exe"
            if native.is_file():
                return [str(native)]
            for relative in ("node_modules/@opencode/cli/bin/opencode.cjs", "node_modules/opencode-ai/bin/opencode"):
                launcher = path.parent / relative
                node = path.parent / "node.exe"
                node_path = str(node) if node.is_file() else find_program("node")
                if launcher.is_file() and node_path:
                    return [node_path, str(launcher)]
        return [found]

    def account_env(self, config: RuntimeConfig, account: Account) -> dict[str, str]:
        env = clean_environment()
        apply_proxy_env(env, effective_proxy(config, account))
        # This runtime deliberately uses the user's own providers/config and XDG state.
        # Other runtimes scrub these variables; restore them only for OpenCode.
        env.update({key: value for key, value in os.environ.items() if key.upper().startswith("OPENCODE_")})
        # RT-29: also restore variables the user's provider config explicitly
        # references as {env:NAME} (e.g. OPENAI_API_KEY for a native provider),
        # which clean_environment scrubbed. OpenCode only: the shared scrub for
        # every other runtime/account is unchanged. Missing vars stay missing.
        for name in referenced_provider_env(config):
            if name in env:
                continue
            if name in os.environ:
                env[name] = os.environ[name]
                continue
            for key, value in os.environ.items():
                if key.upper() == name.upper():
                    env[name] = value
                    break
        return env

    def version(self, config: RuntimeConfig) -> str | None:
        try:
            command = self.find_binary(config)
            if not command:
                return None
            env = self.account_env(config, config.primary_account())
            # account_env restores OPENCODE_* and provider-referenced variables from
            # os.environ, so the env fingerprint belongs in the key, conservatively.
            key = ("opencode", "version", tuple(command), env_fingerprint(env))
        except Exception:
            key = None  # unkeyable config (e.g. a test double): probe uncached, as before
            command = self.find_binary(config) if key is None else command
            if not command:
                return None
        if key is None:
            return self._version_probe(command, self.account_env(config, config.primary_account()))
        return cached_probe(key, lambda: self._version_probe(command, env),
                            cacheable=lambda value: value is not None)

    @staticmethod
    def _version_probe(command: list[str], env: dict[str, str]) -> str | None:
        try:
            result = subprocess.run([*command, "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=30,
                                    env=env, **no_window_kwargs())
        except (OSError, subprocess.TimeoutExpired):
            return None
        output = result.stdout.strip() or result.stderr.strip()
        return output.splitlines()[0] if result.returncode == 0 and output else None

    def preflight(self, config: RuntimeConfig, account: Account) -> AttemptResult | None:
        command = self.find_binary(config)
        if not command:
            return AttemptResult(ERROR, message="OpenCode is disabled or its binary was not found", before_start=True)
        if self._checked is None or self._checked[0] != tuple(command):
            self._checked = (tuple(command), self.version(config))
        version = self._checked[1]
        match = VERSION_RE.search(version or "")
        if not match or int(match.group(1)) != 2:
            detail = f"found {version}" if version else "could not determine the installed version"
            return AttemptResult(ERROR, message=f"OpenCode v2 (@opencode/cli) is required; {detail}. "
                                 "OpenCode v1 (opencode-ai) is not supported by this adapter.", before_start=True)
        return None

    def auth_status(self, config: RuntimeConfig, account: Account) -> dict[str, Any]:
        blocked = self.preflight(config, account)
        return {"loggedIn": blocked is None, "authMethod": "anonymous_or_configured" if blocked is None else None,
                "detail": blocked.message if blocked else "Free models need no login; configured providers use OpenCode's own credentials."}

    def login_command(self, config: RuntimeConfig, account: Account) -> tuple[list[str], dict[str, str]]:
        command = self.find_binary(config)
        if not command:
            raise RuntimeError("opencode binary not found; install OpenCode v2 (@opencode/cli)")
        return [*command, "auth", "login"], self.account_env(config, account)

    def interactive(self, config: RuntimeConfig, account: Account, setup: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
        command = self.find_binary(config)
        if not command:
            raise RuntimeError("opencode binary not found")
        return command, self.account_env(config, account)

    def prepare(self, config: RuntimeConfig, account: Account, spec: JobSpec) -> dict[str, Any]:
        # RT-35: resolve the model the plugin will select (launch recomputes it with the
        # generated OPENCODE_CONFIG_CONTENT, which only exists there).
        return {"warnings": [], "conflicts": [], "effective_model": effective_model(config, spec.model)}

    def _permissions(self, spec: JobSpec) -> list[dict[str, str]]:
        def rule(action: str, effect: str, resource: str = "*") -> dict[str, str]:
            return {"action": action, "resource": resource, "effect": effect}
        if spec.access == "full":
            return []
        rules = [rule("external_directory", "ask")]
        for folder in (spec.cwd, *spec.add_dirs):
            rules += [rule("external_directory", "allow", Path(folder).resolve().as_posix() + "/*")]
        if spec.access == "read":
            rules += [rule(action, "deny") for action in ("edit", "shell", "subagent")]
        return rules

    def _plugin(self, config: RuntimeConfig, spec: JobSpec, model: str | None, variant: str | None,
                warnings: list[str], env: dict[str, str] | None = None,
                read_paths: list[str] | None = None) -> Path:
        job = jobs_dir() / spec.job_id
        folder = job / "opencode-plugin"
        make_private_dir(folder)
        context: Path | None = None
        reviewers: list[dict[str, Any]] = []
        if spec.access in ("read", "edit"):
            from cli_subagents.sandbox import policy as sandbox_policy

            effective_env = dict(os.environ) if env is None else env
            # The shared reviewer chain handles what the fixed rules cannot settle.
            reviewers = build_chain(config, job, warnings)
            parent = spec.parent or {}
            # The gate and reviewers are on the host, outside every command grant.
            records = job
            command_sandbox = None
            host_paths: list[str] = []
            if spec.sandbox:
                from cli_subagents.sandbox import add_shims
                sandbox_env = add_shims(dict(os.environ), job)
                for key, value in effective_env.items():
                    if key.upper().startswith(("OPENCODE_", "XDG_")):
                        sandbox_env[key] = value
                grants = sandbox_policy.command_policy([spec.cwd, *spec.add_dirs], sandbox_env)
                grants.readonly.append(str(job / "sandbox-bin"))
                host_paths = sandbox_policy._unique([
                    *sandbox_policy.host_paths((spec.sandbox_backend or {}).get("command") or []),
                    *sandbox_policy.host_paths(self.find_binary(config) or []),
                    *(path for entry in reviewers for path in sandbox_policy.host_paths(entry.get("command") or [])),
                ])
                grants = replace(grants, pinned=sandbox_policy._unique([*grants.pinned, *host_paths]))
                command_sandbox = {"backend": spec.sandbox_backend or {"name": "mxc", "command": []},
                                   "policy": grants.to_dict(),
                                   "command_path": next((value for key, value in sandbox_env.items() if key.upper() == "PATH"), "")}
            xdg_data = effective_env.get("XDG_DATA_HOME") or os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
            xdg_config = effective_env.get("XDG_CONFIG_HOME") or os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
            secret_paths = sandbox_policy._unique([
                str(Path(xdg_data) / "opencode" / "auth.json"),
                str(Path(xdg_config) / "opencode" / "service.json"),
                *sandbox_policy.opencode_db_paths(effective_env, spec.cwd),
            ])
            context = write_context(job / "review-context.json", {
                "version": 1, "job": spec.job_id, "task": spec.prompt, "access": spec.access, "sandbox": bool(spec.sandbox),
                **({"sandbox_kind": (spec.sandbox_backend or {}).get("name", "mxc"), "sandbox_network": False, "sandbox_mode": "command",
                    "command_sandbox": command_sandbox, "review_network": "egress"} if spec.sandbox else {}),
                "workspaces": [spec.cwd, *spec.add_dirs],
                "read_paths": [*(parent.get("instructions") or []), *(parent.get("skills") or [])] if read_paths is None else read_paths,
                # opencode_review refuses edits to csa's own package (with an editable
                # install it is the gate's source) but still lets jobs read it.
                "protected_paths": [str(home())], "write_protected_paths": host_paths,
                "secret_paths": secret_paths,
                "agent_home": "", "user_home": str(Path.home()),
                "trusted_mcp_servers": [PARENT_SERVER], "reviewers": reviewers,
                "review_budget": OPENCODE_REVIEW_BUDGET,
                **messages.review_context(spec.job_id, spec.depth),
                "log": str(records / "review.jsonl"), "cache": str(records / "review-cache.json"),
            })
        source = opencode_review.plugin_source(python_executable(), Path(opencode_review.__file__).with_name("__main__.py"),
                                               context, steps=spec.max_turns, model=model, variant=variant,
                                               fallback=DEFAULT_MODEL, restricted=RESTRICTED_FREE,
                                               permissions=self._permissions(spec),
                                               # A project or user plugin can't take this id and displace csa's.
                                               plugin_id="cli-subagents.worker." + secrets.token_hex(12),
                                               guarded=spec.access in ("read", "edit"),
                                               review_seconds=REVIEW_HOOK_SECONDS if reviewers else 10,
                                               sandbox=bool(spec.sandbox))
        write_text(folder / "package.json", '{"name":"cli-subagents-worker","type":"module","main":"server.js"}\n')
        write_text(folder / "server.js", source)
        return folder

    def _parent_servers(self, config: RuntimeConfig, spec: JobSpec, warnings: list[str]) -> dict[str, dict[str, Any]]:
        if not config.share_parent_mcp or not spec.parent or spec.parent.get("host") not in ("claude", "codex", "antigravity"):
            return {}
        try:
            from cli_subagents.config import load_config

            host = str(spec.parent["host"])
            primary = load_config().runtime(host).primary
            collected = mcp_translate.collect_native_servers(host, primary, spec.cwd)
            warnings.extend(collected.warnings)
            return collected.servers
        except Exception as exc:
            warnings.append(f"could not read the parent session's MCP servers: {type(exc).__name__}")
            return {}

    def launch(self, config: RuntimeConfig, account: Account, spec: JobSpec, prompt: str, setup: dict[str, Any]) -> Launch:
        blocked = self.preflight(config, account)
        if blocked is not None:
            raise RuntimeError(blocked.message)
        command = self.find_binary(config)
        assert command is not None
        # The explicit, unavailable session model prevents any provider request
        # if the plugin fails to load. Its prompt hook selects the real model.
        argv = [*command, "run", "--format", "json", "--standalone", "--thinking", "--agent", WORKER_AGENT, "-m", GATE_MODEL]
        if not spec.resume_session:
            argv += ["--title", "CLI Subagents worker"]
        if spec.resume_session:
            argv += ["-s", spec.resume_session]
        if spec.access == "full":
            argv.append("--auto")
        warnings: list[str] = []
        model, variant = self.model_and_variant(config, spec)
        env = self.account_env(config, account)
        if spec.sandbox:
            from cli_subagents.sandbox.policy import host_environment
            env = host_environment(env, [spec.cwd, *spec.add_dirs])
        # v2 chooses PWD before process.cwd(); a stale parent-shell PWD would
        # otherwise move the worker away from the scope the gate checks.
        env["PWD"] = str(Path(spec.cwd).resolve())
        guarded = spec.access in ("read", "edit")
        if guarded:
            # Project opencode.json/.opencode (in the cwd and every parent) can add
            # plugins, MCP commands and models that run outside the gate
            # (packages/core/src/config/discovery.ts). The first name wins in
            # packages/cli/src/server-process.ts, so set both.
            env["OPENCODE_CONFIG_PROJECT_DISABLE"] = "1"
            env["OPENCODE_DISABLE_PROJECT_CONFIG"] = "1"
        try:
            generated = json.loads(env.get("OPENCODE_CONFIG_CONTENT") or "{}")
        except ValueError as exc:
            raise RuntimeError("OPENCODE_CONFIG_CONTENT is not valid JSON") from exc
        if not isinstance(generated, dict):
            raise RuntimeError("OPENCODE_CONFIG_CONTENT must be a JSON object")
        generated.update(update="disable", autoupdate=False)
        if guarded:
            # Formatters and language servers run project code (prettier.config.*,
            # eslint configs) after edits, outside the review gate.
            generated.update(formatter=False, lsp=False)
        # User agent-specific rules can override root permissions. A dedicated
        # worker keeps the fallback ask rule last even when such agents exist.
        agents = generated.get("agents")
        agents = dict(agents) if isinstance(agents, dict) else {}
        agents[WORKER_AGENT] = {"mode": "primary", "hidden": True,
                                "permissions": [{"action": "*", "resource": "*", "effect": "ask"}]}
        # Auxiliary title generation can run before primary model resolution.
        agents["title"] = {"disabled": True}
        generated["agents"] = agents
        parent = spec.parent or {}
        instructions = list(generated.get("instructions") or [])
        skills = list(generated.get("skills") or [])
        read_paths: list[str] | None = None
        if guarded:
            parent_instructions, parent_skills, read_paths = _validated_parent_context(
                parent, [spec.cwd, *spec.add_dirs], warnings
            )
            instructions += [item for item in parent_instructions if item not in instructions]
            skills += parent_skills
            found_instructions, found_skills = project_context(spec.cwd, workspaces=[spec.cwd, *spec.add_dirs])
            instructions += [item for item in found_instructions if item not in instructions]
            skills += found_skills
        else:
            for value in parent.get("instructions") or []:
                path = Path(value)
                selected = str(path / "**" / "*.md") if _safe_is_dir(path) else str(path)
                if selected not in instructions:
                    instructions.append(selected)
            skills += list(parent.get("skills") or [])
        if instructions:
            generated["instructions"] = instructions
        if skills:
            generated["skills"] = list(dict.fromkeys(skills))
        plugin = self._plugin(config, spec, model, variant, warnings, env=env, read_paths=read_paths)
        generated["plugins"] = [*(generated.get("plugins") or []), str(plugin)]
        # Guarded jobs don't get the parent's other MCP servers: the gate denies their tools.
        # Servers from the user's global OpenCode config still start, and are denied the same way.
        servers = {} if guarded else self._parent_servers(config, spec, warnings)
        servers[PARENT_SERVER] = parent_server(spec.job_id)
        translated = mcp_translate.to_opencode(servers)
        warnings.extend(translated.warnings)
        env.update(translated.env)
        existing_mcp = generated.get("mcp")
        existing_mcp = dict(existing_mcp) if isinstance(existing_mcp, dict) else {}
        native = existing_mcp.get("servers")
        # Inline v1-shaped server dictionaries are accepted by v2 too.
        own = dict(native) if isinstance(native, dict) else existing_mcp
        for name, entry in translated.servers.items():
            if name == PARENT_SERVER or name not in own:
                own[name] = entry
        parent_entry = dict(own[PARENT_SERVER])
        parent_entry["environment"] = {**(parent_entry.get("environment") or {}),
                                       FORCE_ESCAPE_VARIABLE: "{env:" + FORCE_ESCAPE_VARIABLE + "}"}
        own[PARENT_SERVER] = parent_entry
        env[FORCE_ESCAPE_VARIABLE] = '"'
        generated["mcp"] = {"servers": own}
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(generated, ensure_ascii=False)
        env["CLI_SUBAGENTS_DEPTH"] = str(spec.depth)
        env["CLI_SUBAGENTS_JOB_ID"] = spec.job_id
        gate_note = (SANDBOX_GATE_NOTE if spec.sandbox else GATE_NOTE) if spec.access in ("read", "edit") else ""
        # RT-35: gate on the model the plugin will select, not only the explicit one.
        note = WORKER_NOTE + (STATUS_NOTE if thinks_aloud(effective_model(config, model, generated)) else "") \
            + WORKER_TOOLS_NOTE + gate_note + "]\n\n"
        # OpenCode keeps its normal state and logins. Only shell invocations are wrapped.
        return Launch(argv=argv, env=env, stdin=note + prompt, session_id=spec.resume_session, warnings=warnings)

    @staticmethod
    def model_and_variant(config: RuntimeConfig, spec: JobSpec) -> tuple[str | None, str | None]:
        """The user's explicit model (job, then csa config) and the variant csa asks for.

        No model means the plugin keeps the user's OpenCode model, else csa's
        default. effort wins over a `#variant` in the model id and applies to
        whichever model is used.
        """

        given = (spec.model or config.default_model or "").strip()
        model: str | None = None
        variant: str | None = None
        if given:
            model, mark, variant = given.partition("#")
            provider, _, name = model.partition("/")
            if not provider or not name or (mark and not variant):
                raise ValueError(f"OpenCode models are written provider/model[#variant], e.g. {DEFAULT_MODEL}; got '{given}'")
            variant = variant or None
        if spec.effort:
            variant = spec.effort.strip()
        if variant is not None and not VARIANT_RE.fullmatch(variant):
            raise ValueError(f"'{variant}' is not a valid OpenCode variant name")
        return model, variant

    def new_parser(self) -> OpenCodeParser:
        return OpenCodeParser()
