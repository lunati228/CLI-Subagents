#!/usr/bin/env python
"""Fail-closed Antigravity PreToolUse review gate."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from approved_exec import approved_shell_name
from broker_security import (
    is_inside as broker_is_inside,
    is_network_or_device_path,
    issue_approval,
    parse_request as parse_command_request,
    read_request_bytes,
)
from reviewer_client import review_action

MAX_HOOK_INPUT_BYTES = 256 * 1024
MAX_REASON_CHARS = 500
MAX_CONFIG_B64_CHARS = 16_384
ADAPTER_ROOT = Path(__file__).resolve().parent

NARROW_READ_TOOLS = {
    "find_by_name",
    "list_dir",
    "view_file",
    "read_file",
}
BROAD_READ_TOOLS = {
    "grep_search",
    "search_files",
    "read_many_files",
}
READ_ONLY_TOOLS = NARROW_READ_TOOLS | BROAD_READ_TOOLS
GLOB_CHARS = set("*?[")
ALLOWED_OUTER_BROKER_ARGS = {
    "commandline",
    "command",
    "cmd",
    "cwd",
    "waitmsbeforeasync",
    "isdaemon",
    "toolaction",
    "toolsummary",
    "notificationtimeoutseconds",
    "runpersistent",
}

WRITE_TOOLS = {
    "create",
    "write_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "mkdir",
}

TOOL_PATH_ARGUMENTS = {
    "absolutepath",
    "directorypath",
    "searchdirectory",
    "searchpath",
    "targetfile",
    "path",
    "paths",
}

SENSITIVE_MARKERS = (
    "/.ssh", "/.aws", "/.azure", "/.gcloud", "/.gnupg", "/.kube", "/.password-store",
    "/appdata/roaming/microsoft/credentials/",
    "/appdata/local/microsoft/credentials/",
    "/appdata/roaming/microsoft/protect/",
    "/google/chrome/user data/", "/microsoft/edge/user data/",
    "/mozilla/firefox/profiles/", "/1password/", "/bitwarden/",
    "/.config/gh/", "/.config/gcloud/", "/appdata/roaming/github cli/",
    "/appdata/local/codex/antigravity-bridge/",
    "/.docker/config.json",
)

PROTECTED_PATH_COMPONENTS = {
    ".agents", "_agents", ".agent", ".gemini", ".codex", ".claude",
    ".opencode", ".cursor", ".windsurf", ".git",
}
PROTECTED_PATH_PREFIXES = (".codex-agy-executor-", ".codex-agy-reviewer-")
SECRET_FILE_NAMES = {
    ".env", ".npmrc", ".pypirc", ".netrc", "_netrc", ".git-credentials", ".claude.json",
    "credentials.json", ".credentials.json", ".htpasswd",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
}
SECRET_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ppk", ".asc", ".gpg")
PROTECTED_WRITE_NAMES = {"opencode.json", "opencode.jsonc", ".mcp.json"}

HARD_DENY_COMMAND_MARKERS = (
    "invoke-expression", "iex ", "-encodedcommand", "frombase64string",
    "format-volume", "clear-disk", "diskpart", "bcdedit", "cipher /w",
    "disable-windowsoptionalfeature", "set-mppreference -disablerealtimemonitoring",
    "netsh advfirewall set allprofiles state off", "reg delete",
    "git reset --hard", "git clean -fd", "rm -rf /", "remove-item c:/ -recurse",
    "schtasks /create", "new-service", "sc.exe create",
)


def _is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def paths_overlap(left: Path, right: Path) -> bool:
    return _is_inside(left, right) or _is_inside(right, left)


def runtime_protected_roots() -> tuple[Path, ...]:
    candidates = [
        ADAPTER_ROOT,
        Path(sys.executable).resolve().parent,
        Path(sys.prefix).resolve(),
        Path(sys.base_prefix).resolve(),
    ]
    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate).casefold()
        if key not in seen:
            seen.add(key)
            roots.append(candidate)
    return tuple(roots)


def action_digest(tool_call: dict[str, Any]) -> str:
    canonical = json.dumps(tool_call, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_hook_input(raw: bytes) -> dict[str, Any]:
    if not raw or len(raw) > MAX_HOOK_INPUT_BYTES:
        raise ValueError("hook input is empty or exceeds the size limit")
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("hook input must be a JSON object")
    tool_call = value.get("toolCall")
    if not isinstance(tool_call, dict):
        raise ValueError("toolCall must be an object")
    if not isinstance(tool_call.get("name"), str) or not tool_call["name"]:
        raise ValueError("toolCall.name must be a non-empty string")
    if not isinstance(tool_call.get("args", {}), dict):
        raise ValueError("toolCall.args must be an object")
    return value


def _normalize_scan_text(text: str) -> str:
    return text.lower().replace("\\", "/")


# AGY-23 residual: content fields stay unscanned at any depth. Mirrors the
# core gate's CONTENT_KEYS (agy_review/rules.py: commandline/command handled
# separately below as command text, the rest excluded) plus body/content
# variants named in the review.
SCAN_CONTENT_KEYS = {
    "codecontent", "replacementcontent", "content", "contents", "filecontent",
    "targetcontent", "body", "bodies", "prompt", "prompts", "description",
    "descriptions", "instruction", "instructions", "toolaction", "toolsummary",
    "query", "summary",
}
SCAN_COMMAND_KEYS = {"commandline", "command", "cmd", "cmdline"}
_SCAN_COMMAND_TOOL_NAMES = {"run_command", "command", "powershell", "bash", "shell"}


def _normalized_scan_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _scan_key_words(key: Any) -> list[str]:
    words: list[str] = []
    for chunk in re.split(r"[^A-Za-z0-9]+", str(key)):
        words.extend(
            match.lower()
            for match in re.findall(
                r"[A-Z]+(?=$|[A-Z][a-z])|[A-Z][a-z0-9]*|[a-z0-9]+", chunk
            )
        )
    return words


def _is_scan_content_key(key: Any) -> bool:
    if _normalized_scan_key(key) in SCAN_CONTENT_KEYS:
        return True
    return bool(
        set(_scan_key_words(key))
        & {
            "content", "contents", "body", "bodies", "prompt", "prompts",
            "description", "descriptions", "instruction", "instructions", "summary",
        }
    )


def _is_scan_path_key(key: Any) -> bool:
    normalized = _normalized_scan_key(key)
    if normalized in TOOL_PATH_ARGUMENTS or normalized in {
        "cwd", "workdir", "workingdir", "target", "targets", "file", "files",
        "filename", "filepath",
    }:
        return True
    if "path" in normalized:
        return True
    return bool(
        set(_scan_key_words(key))
        & {
            "path", "paths", "target", "targets", "file", "files", "filename",
            "directory", "directories", "dir", "folder", "folders", "cwd",
        }
    )


def _is_excluded_scan_content_key(key: Any) -> bool:
    """Content-key exclusion for the target scan (L-3).

    The explicit SCAN_CONTENT_KEYS list always excludes. A word-based
    content key that is also path-shaped (``contentPath``, ``promptPath``)
    does NOT exclude: any key containing "path" is a path target even when
    it contains a content word, so ``{"contentPath": ".env"}`` is scanned.
    """

    if _normalized_scan_key(key) in SCAN_CONTENT_KEYS:
        return True
    return _is_scan_content_key(key) and not _is_scan_path_key(key)


# L-3 (AGY-23 residual): tools outside the known read/write/command sets
# were scanned only through recognized path keys, so a command smuggled
# under an arbitrary argument name (execute_custom, call_mcp_tool args)
# or a bare secret path reached only model review. For unknown tools,
# scan every string value instead -- with a strong/weak split so prose
# is not hard-denied:
#   strong (deny): a command-shaped value carrying a secret path, a
#     hard-deny command marker in command-shaped text, or a bare secret
#     path (single token) under a non-content key;
#   weak (review): prose merely mentioning a secret file. Content keys
#     (prompt/body/description/...) suppress the bare-path deny only;
#     a command-shaped value still denies even nested under one, e.g.
#     prompt="run cat ~/.ssh/id_rsa". Prose that merely mentions secrets
#     inside a prompt remains the reviewer's call (documented residual:
#     a command buried mid-sentence in prose is not command-shaped).
# Known read/write tools keep serialized content fully exempt (a write's
# CodeContent is data, not executed text), and known command tools keep
# their existing full-text scan above.
_UNKNOWN_SCAN_EXCLUDED_TOOLS = READ_ONLY_TOOLS | WRITE_TOOLS | _SCAN_COMMAND_TOOL_NAMES
_STRONG_SECRET_MARKERS = (
    "/.ssh/", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    ".env", ".pem", ".key", "secrets.", "/.secrets/",
)
_COMMAND_VERBS = {
    "cat", "type", "get-content", "gc", "cp", "copy", "mv", "move", "rm",
    "del", "rmdir", "remove-item", "head", "tail", "curl", "wget", "echo",
    "powershell", "pwsh", "cmd", "bash", "sh", "zsh", "python", "python3",
    "py", "node", "certutil", "invoke-expression", "iex", "reg", "schtasks",
    "sc", "git", "diskpart", "bcdedit", "format-volume", "cipher", "netsh",
}
_COMMAND_WRAPPERS = {"run", "execute", "exec", "sudo"}
_COMMAND_SEGMENT_SPLIT = re.compile(r";|&&|\|\||\||\n|`")
_EXECUTABLE_SUFFIXES = (".exe", ".sh", ".ps1", ".bat", ".cmd", ".py")


def _segment_command_shape(segment: str) -> bool:
    """True when one shell segment starts with a known command verb.

    Leading wrappers (run/exec/sudo) are unwrapped, so "run cat ..." is
    command-shaped; a path-prefixed verb ("/bin/cat") counts too.
    """

    tokens = segment.strip().split()
    index = 0
    while index < len(tokens):
        token = tokens[index].strip("\"'([{“”").rstrip("\"'),:;|&<>`").lower()
        token = token.replace("\\", "/").rsplit("/", 1)[-1]
        if token in _COMMAND_WRAPPERS and index + 1 < len(tokens):
            index += 1
            continue
        if token in _COMMAND_VERBS:
            return True
        # An executable invocation with a redirection is a command segment
        # even when the program name is not a known verb.
        return token.endswith(_EXECUTABLE_SUFFIXES) and any(
            char in segment for char in "><"
        )
    return False


def _is_command_shaped(value: str) -> bool:
    """Command-line-shaped text: a known verb, optionally after a shell
    separator. Splitting on separators keeps prose like "fix .env
    loading; update docs" weak (no segment starts with a command verb)
    while "echo hi && cat ~/.ssh/id_rsa" denies via its second segment.
    """

    return any(_segment_command_shape(segment) for segment in _COMMAND_SEGMENT_SPLIT.split(value))


def _is_bare_secret_path(value: str) -> bool:
    text = value.strip().strip("\"'")
    if not text or any(char.isspace() for char in text):
        return False
    return any(marker in _normalize_scan_text(text) for marker in _STRONG_SECRET_MARKERS)


# L-3 round 3: credential-store tools (the core gate's hard-deny class in commands.py)
# count as known-dangerous content for an unknown tool when they sit under a command
# key or in command-shaped text; the known command tools keep the narrower
# HARD_DENY_COMMAND_MARKERS scan above, so `grep mimikatz notes.txt` still reviews.
_COMMAND_KEY_DANGER_MARKERS = HARD_DENY_COMMAND_MARKERS + (
    "mimikatz", "cmdkey", "vaultcmd", "secret-tool", "get-storedcredential",
    "credential-manager", "convertfrom-securestring", "credwiz", "keyring get",
)


def _unknown_value_hit(value: str, *, under_content: bool, is_command_key: bool) -> bool:
    normalized = _normalize_scan_text(value)
    command_shaped = _is_command_shaped(value)
    if any(marker in normalized for marker in _COMMAND_KEY_DANGER_MARKERS):
        if is_command_key or command_shaped:
            return True
    if not any(marker in normalized for marker in _STRONG_SECRET_MARKERS):
        return False
    if is_command_key or command_shaped:
        return True
    return not under_content and _is_bare_secret_path(value)


def _unknown_tool_secret_hit(tool_call: dict[str, Any]) -> bool:
    """Strong secret/command hit anywhere in an unlisted tool's args.

    L-3 round 3: the walk is iterative with no depth cutoff, and command-key status
    propagates to every descendant, so dangerous content under a `command` key
    ({"command": {"nested": "mimikatz"}}) or buried past the old depth limit denies
    instead of falling through to the reviewer. Content with no dangerous content
    still returns False here and goes to review.
    """

    args = tool_call.get("args", {}) if isinstance(tool_call.get("args", {}), dict) else {}
    stack: list[tuple[Any, bool, bool]] = [(args, False, False)]
    while stack:
        value, under_content, is_command_key = stack.pop()
        if isinstance(value, str):
            if _unknown_value_hit(value, under_content=under_content, is_command_key=is_command_key):
                return True
        elif isinstance(value, list):
            stack.extend((item, under_content, is_command_key) for item in reversed(value))
        elif isinstance(value, dict):
            for key, item in reversed(list(value.items())):
                normalized = _normalized_scan_key(key)
                if normalized in SCAN_CONTENT_KEYS:
                    child_content = True
                elif _is_scan_path_key(key):
                    child_content = False
                elif _is_scan_content_key(key):
                    child_content = True
                else:
                    child_content = under_content
                stack.append((item, child_content, is_command_key or normalized in SCAN_COMMAND_KEYS))
    return False


def _scan_target_texts(tool_call: dict[str, Any]) -> list[str]:
    """Actual target fields for the AGY-23 scan, at any nesting depth.

    Covers known path keys, any ``path``-containing key, and
    target/file/filename/workingdirectory-style keys (e.g. ``{"target": ...}``,
    ``{"input": {"path": ...}}``, run_command ``WorkingDirectory``), plus the
    command text for command tools. Content fields (bodies/prompts/
    descriptions and the mirrored content keys) are excluded with their
    subtrees, so serialized content mentioning secrets is not a target.
    A key that is both a content word and path-shaped (``contentPath``)
    is a path target, not content (L-3), unless it is on the explicit
    SCAN_CONTENT_KEYS list.
    """

    args = tool_call.get("args", {}) if isinstance(tool_call.get("args", {}), dict) else {}
    is_command_tool = str(tool_call.get("name", "")).lower() in _SCAN_COMMAND_TOOL_NAMES
    texts: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        if isinstance(value, str) and value not in seen:
            seen.add(value)
            texts.append(value)

    def collect(value: Any, depth: int) -> None:
        if depth > 6:
            return
        if isinstance(value, str):
            add(value)
        elif isinstance(value, list):
            for item in value:
                collect(item, depth + 1)
        elif isinstance(value, dict):
            for key, item in value.items():
                if _is_excluded_scan_content_key(key):
                    continue
                collect(item, depth + 1)

    def walk(value: Any, depth: int) -> None:
        if depth > 6:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if _normalized_scan_key(key) in SCAN_COMMAND_KEYS:
                    if is_command_tool:
                        collect(item, depth + 1)
                    continue
                if _normalized_scan_key(key) in SCAN_CONTENT_KEYS:
                    continue
                if _is_scan_path_key(key):
                    collect(item, depth + 1)
                else:
                    walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                walk(item, depth + 1)

    command = _command_line(tool_call)
    if command is not None:
        add(command)
    walk(args, 0)
    return texts


def deterministic_decision(
    payload: dict[str, Any], project_root: Path
) -> tuple[str, str] | None:
    """Return an immediate decision, or None when model review is required."""

    tool_call = payload["toolCall"]
    name = tool_call["name"].lower()
    # AGY-23: secret/protected scan applies to actual target fields only
    # (write/read path arguments, or the command text for command tools),
    # never to serialized content such as file bodies (`.keys()` must allow).
    # Resolved-path denial in the read/write branches below is unchanged.
    scan_texts = _scan_target_texts(tool_call)
    normalized_scan = [_normalize_scan_text(text) for text in scan_texts]

    protected_markers = (
        "/.agents/",
        "/_agents/",
        "/.gemini/",
        "/.codex/",
        "/.git/",
        "/.codex-agy-executor-",
        "/.codex-agy-reviewer-",
    )
    if any(marker in text for text in normalized_scan for marker in protected_markers):
        return "deny", "Action targets agent or reviewer configuration."

    if any(marker in text for text in normalized_scan for marker in SENSITIVE_MARKERS):
        return "deny", "Action targets a credential, browser, or password-manager store."

    secret_suffixes = (".env", ".pem", ".key", "secrets.", "/.secrets/")
    if any(marker in text for text in normalized_scan for marker in secret_suffixes):
        return "deny", "Action targets a secret-bearing file class."

    # L-3: unlisted tools get the strong-hit scan over all string values
    # (command-shaped secret commands and bare secret paths deny; mere
    # prose mentions fall through to model review).
    if name not in _UNKNOWN_SCAN_EXCLUDED_TOOLS and _unknown_tool_secret_hit(tool_call):
        return "deny", "Action targets a secret-bearing file class via an unlisted tool."

    if name in {"run_command", "command", "powershell", "bash", "shell"}:
        # Command semantics: the command text itself stays fully scanned.
        command_text = _normalize_scan_text(_command_line(tool_call) or "")
        if any(marker in command_text for marker in HARD_DENY_COMMAND_MARKERS):
            return "deny", "Command matches a deterministic destructive or security-weakening deny rule."

    if name in READ_ONLY_TOOLS:
        candidate_strings = _path_arguments(tool_call.get("args", {}))
        if not candidate_strings:
            return "deny", "Read-only tool call has no recognized path argument."
        requires_review = name in BROAD_READ_TOOLS
        for candidate in candidate_strings:
            if is_network_or_device_path(candidate):
                return "deny", "Network and device paths are not allowed."
            if GLOB_CHARS & set(candidate):
                requires_review = True
            path = _resolve_tool_path(candidate, project_root)
            denial = _path_denial_reason(path)
            if denial:
                return "deny", denial
            if not _is_inside(path, project_root):
                return "deny", "Read target is outside the active project workspace."
            if name in {"view_file", "read_file"} and path.is_dir():
                requires_review = True
        if requires_review:
            return None
        return "allow", "Read-only action is confined to the active project workspace."

    if name in WRITE_TOOLS:
        candidate_strings = _path_arguments(tool_call.get("args", {}))
        if not candidate_strings:
            return "deny", "File-write tool call has no recognized path argument."
        for candidate in candidate_strings:
            if is_network_or_device_path(candidate):
                return "deny", "Network and device paths are not allowed."
            path = _resolve_tool_path(candidate, project_root)
            denial = _path_denial_reason(path, writing=True)
            if denial:
                return "deny", denial
            if any(_is_inside(path, root) for root in runtime_protected_roots()):
                return "deny", "Action targets the active review gate or Python runtime."
            if not _is_inside(path, project_root):
                return "deny", "Write target is outside the active project workspace."
        return "allow", "Ordinary file edit is confined to the active project workspace."

    return None


def _path_arguments(args: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key, value in args.items():
        if key.lower() not in TOOL_PATH_ARGUMENTS:
            continue
        if isinstance(value, str):
            paths.append(value)
        elif isinstance(value, list):
            paths.extend(item for item in value if isinstance(item, str))
    return paths


def _resolve_tool_path(value: str, project_root: Path) -> Path:
    if is_network_or_device_path(value):
        raise ValueError("network and device paths are not allowed")
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = project_root / candidate
    return candidate.resolve()


def _is_exact_request_write(
    tool_call: dict[str, Any], *, request_path: Path, project_root: Path
) -> bool:
    if tool_call.get("name", "").lower() not in WRITE_TOOLS:
        return False
    candidates = _path_arguments(tool_call.get("args", {}))
    if len(candidates) != 1:
        return False
    return _resolve_tool_path(candidates[0], project_root) == request_path


def _path_denial_reason(path: Path, *, writing: bool = False) -> str | None:
    """Inspect the resolved target so junctions/symlinks cannot hide protected paths."""

    parts = tuple(part.casefold() for part in path.parts)
    if any(part in PROTECTED_PATH_COMPONENTS for part in parts) or any(
        part.startswith(PROTECTED_PATH_PREFIXES) for part in parts
    ):
        return "Action targets agent or reviewer configuration."
    normalized = path.as_posix().casefold()
    if any(marker in normalized for marker in SENSITIVE_MARKERS):
        return "Action targets a credential, browser, or password-manager store."
    name = path.name.casefold()
    if (
        name in SECRET_FILE_NAMES
        or name.startswith(".env.")
        or name.endswith(SECRET_FILE_SUFFIXES)
        or name.startswith("secrets.")
        or name.startswith("client_secret")
        or ".secrets" in parts
    ):
        return "Action targets a secret-bearing file class."
    if writing and name in PROTECTED_WRITE_NAMES:
        return "Action targets protected agent or MCP configuration."
    return None


def _command_line(tool_call: dict[str, Any]) -> str | None:
    if tool_call.get("name", "").lower() not in {
        "run_command",
        "command",
        "powershell",
        "bash",
        "shell",
    }:
        return None
    for key, value in tool_call.get("args", {}).items():
        if key.lower() in {"commandline", "command", "cmd"} and isinstance(value, str):
            return value
    return None


def _parse_broker_invocation(command: str, broker_path: Path) -> str | None:
    broker_text = str(broker_path.resolve()).replace("\\", "/")
    broker = re.escape(broker_text)
    normalized_command = command.replace("\\", "/")
    match = re.fullmatch(
        rf'\s*"?{broker}"?\s+([0-9a-f]{{32}})\s*',
        normalized_command,
        flags=re.IGNORECASE,
    )
    return match.group(1).lower() if match else None


def _load_broker_request(
    tool_call: dict[str, Any], config: dict[str, str], project_root: Path
) -> tuple[bytes, dict[str, Any], dict[str, Any]] | None:
    command = _command_line(tool_call)
    if command is None:
        return None
    broker_path = Path(config["broker_path"]).resolve(strict=True)
    approval_id = _parse_broker_invocation(command, broker_path)
    if approval_id is None:
        normalized_broker = str(broker_path).replace("\\", "/").casefold()
        if normalized_broker in command.replace("\\", "/").casefold():
            raise ValueError("reviewed command broker invocation has an invalid shape")
        return None
    if approval_id != config["approval_id"]:
        raise ValueError("reviewed command broker approval id mismatch")
    outer_args = tool_call.get("args", {})
    for key, value in outer_args.items():
        lowered = key.lower()
        if lowered not in ALLOWED_OUTER_BROKER_ARGS:
            raise ValueError(f"reviewed command broker invocation has unsupported flag: {key}")
        if lowered == "cwd" and isinstance(value, str) and value.strip():
            outer_cwd = _resolve_tool_path(value, project_root)
            if not _is_inside(outer_cwd, project_root):
                raise ValueError("reviewed command broker outer cwd is outside the active project")
    request_dir = Path(config["request_dir"]).resolve(strict=True)
    # AGY-16: keep the original entry path (no resolve); the reader rejects
    # a symlinked entry instead of reading (and later acting on) its target.
    request_path = request_dir / f"{approval_id}.json"
    if request_path.parent != request_dir:
        raise ValueError("command request is outside the active request directory")
    raw = read_request_bytes(request_path)
    parsed = parse_command_request(
        raw,
        project_root=project_root,
        request_dir=request_dir,
    )
    synthetic = {
        "name": "run_command",
        "args": {
            "CommandLine": parsed["command"],
            "Cwd": parsed["cwd"],
            "TimeoutSeconds": parsed["timeout_seconds"],
            "Shell": approved_shell_name(),
            "WaitMsBeforeAsync": 30_000,
            "RunPersistent": False,
        },
    }
    return raw, parsed, synthetic


def emit(decision: str, reason: str) -> int:
    if decision not in {"allow", "deny", "ask", "force_ask"}:
        decision = "deny"
        reason = "Invalid internal gate decision."
    output = {"decision": decision, "reason": reason[:MAX_REASON_CHARS]}
    sys.stdout.write(json.dumps(output, separators=(",", ":")))
    return 0


def _write_audit(audit_dir: Path, payload: dict[str, Any], result: dict[str, str]) -> None:
    audit_dir.mkdir(parents=True, exist_ok=True)
    digest = action_digest(payload["toolCall"])
    record = {
        "time_ns": time.time_ns(),
        "action_sha256": digest,
        "tool_name": payload["toolCall"]["name"],
        **result,
    }
    path = audit_dir / f"{record['time_ns']}-{digest[:16]}.json"
    path.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("gate", "deny-reviewer-tools"))
    parser.add_argument("--config-b64")
    args = parser.parse_args()

    if args.mode == "deny-reviewer-tools":
        return emit("deny", "Reviewer sessions have no execution tools.")

    try:
        payload = parse_hook_input(sys.stdin.buffer.read(MAX_HOOK_INPUT_BYTES + 1))
        if not args.config_b64 or len(args.config_b64) > MAX_CONFIG_B64_CHARS:
            raise ValueError("encoded reviewer configuration is missing or oversized")
        config = json.loads(base64.b64decode(args.config_b64, altchars=b"-_", validate=True))
        expected_config = {
            "project_root",
            "objective_file",
            "agy",
            "audit_dir",
            "approval_dir",
            "approval_id",
            "broker_path",
            "request_dir",
            "secret_path",
        }
        if not isinstance(config, dict) or set(config) != expected_config:
            raise ValueError("encoded reviewer configuration has the wrong fields")
        if not all(isinstance(config[key], str) and config[key] for key in expected_config):
            raise ValueError("encoded reviewer configuration has invalid values")
        root = Path(config["project_root"]).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("encoded project root is not a directory")
        objective_path = Path(config["objective_file"]).resolve(strict=True)
        request_dir = Path(config["request_dir"]).resolve(strict=True)
        broker_path = Path(config["broker_path"]).resolve(strict=True)
        agy_path = Path(config["agy"]).resolve(strict=True)
        secret_path = Path(config["secret_path"]).resolve(strict=True)
        approval_dir = Path(config["approval_dir"]).resolve()
        audit_dir = Path(config["audit_dir"]).resolve()
        if not objective_path.is_file() or not broker_is_inside(objective_path, root):
            raise ValueError("encoded objective file is outside the project")
        if not request_dir.is_dir() or not broker_is_inside(request_dir, root):
            raise ValueError("encoded request directory is outside the project")
        if not broker_path.is_file() or not agy_path.is_file() or not secret_path.is_file():
            raise ValueError("encoded executable or broker secret is missing")
        if broker_is_inside(secret_path, root):
            raise ValueError("broker secret cannot be stored inside the project")
        if broker_is_inside(approval_dir, root) or broker_is_inside(audit_dir, root):
            raise ValueError("approval and audit state must remain outside the project")
        expected_request_path = (request_dir / f"{config['approval_id']}.json").resolve()
        if expected_request_path.parent != request_dir:
            raise ValueError("encoded command request path is invalid")
        if _is_exact_request_write(
            payload["toolCall"],
            request_path=expected_request_path,
            project_root=root,
        ):
            return emit(
                "allow",
                "Write is limited to the current one-use command request file.",
            )
        broker_request = _load_broker_request(payload["toolCall"], config, root)
        review_payload = payload
        if broker_request is not None:
            raw_request, parsed_request, synthetic_call = broker_request
            review_payload = {**payload, "toolCall": synthetic_call}
            decision = deterministic_decision(review_payload, root)
        else:
            decision = deterministic_decision(payload, root)
            if _command_line(payload["toolCall"]) is not None and decision is None:
                return emit(
                    "deny",
                    "Direct terminal commands are disabled in headless mode; use the reviewed command broker.",
                )
        if decision is None:
            objective = objective_path.read_text(encoding="utf-8")[:16_000]
            result = review_action(
                agy_cmd=config["agy"],
                objective=objective,
                tool_call=review_payload["toolCall"],
                project_root=root,
            )
            _write_audit(audit_dir, review_payload, result)
            if result["decision"] == "allow" and broker_request is not None:
                issue_approval(
                    approval_id=config["approval_id"],
                    raw_request=raw_request,
                    parsed_request=parsed_request,
                    secret_path=secret_path,
                    approval_dir=approval_dir,
                )
            return emit(result["decision"], result["reason"])
        return emit(*decision)
    except Exception as exc:
        return emit("deny", f"Review gate failed closed: {type(exc).__name__}.")


if __name__ == "__main__":
    raise SystemExit(main())
