"""Antigravity adapter: `agy -p --output-format stream-json` workers (Gemini and other models).

Managed workers run with HOME (USERPROFILE on Windows) pointing at a temporary
folder with their own hooks.json and mcp_config.json. The account's settings,
login and conversations stay in the shared antigravity-cli directory. Extra
accounts also keep their XDG folders on macOS and Linux. The shared setup (rules,
skills, plugins, instructions) is linked from the primary ~/.gemini.

* The primary account keeps its state in `homes/antigravity/primary`. agy keeps its login in
  the OS keyring, which it finds from any HOME (verified on Windows with agy 1.3.6 and 1.6.1).
  Once the Antigravity app has moved the login to its unified entry, agy looks there only when
  an empty marker file is in HOME's .gemini, so the marker is repeated in every folder used here.
  Where the primary's login is a token file in the real home (agy does that when it
  has no keyring, typical on Linux servers), the worker can't use another folder:
  it then runs in the real home without the review gate and without the parent
  channel, as before. `csa launch` always uses the real home.
* Extra accounts are "use at your own risk": Google's FAQ says consumer plans don't
  support automating account rotation. Rotation is on by default, as for the other
  runtimes; failover = "off" keeps unpinned jobs on the primary. Each gets its own folder plus
  SSH_CONNECTION, SSH_CLIENT and SSH_TTY; in an SSH-style session agy stores its
  login in a file under that HOME instead of the keyring (undocumented agy
  behaviour), so each folder holds its own login, written by agy itself.

Read and edit jobs run behind the review gate (`cli_subagents.agy_review`): a
PreToolUse hook in the folder's config/hooks.json answers every tool call with
auto_approve or deny, from fixed rules or a tool-less reviewer call. Edit jobs
also run with `--sandbox`, so commands are confined to the workspace and temp
folders without network unless the reviewer lets one out. Full jobs skip both.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
from typing import Any, Iterable, Iterator

from cli_subagents import agy_review, agy_steer, mcp_translate, messages, sync
from cli_subagents.agy_review import store as review_store
from cli_subagents.config import Account, RuntimeConfig, home as csa_home, homes_dir, jobs_dir, state_dir
from cli_subagents.fsutil import (
    copy_exclusive,
    file_lock,
    find_program,
    is_link,
    link_target,
    locate_program,
    make_private_dir,
    no_window_kwargs,
    python_executable,
    read_json,
    remove_link,
    same_path,
    temp_sibling,
    write_text,
)
from cli_subagents.hosts import parent_note
from cli_subagents.jobs import job_dir
from cli_subagents.runtimes.base import (
    AUTH,
    EFFORT_SUFFIX_RE,
    ERROR,
    NEUTRAL_DELEGATE_NOTE,
    PARENT_SERVER,
    SUCCESS,
    USAGE_LIMIT,
    WORKER_TOOLS_NOTE,
    AccountSetupBusy,
    AttemptResult,
    JobSpec,
    Launch,
    apply_proxy_env,
    cached_probe,
    clean_environment,
    effective_proxy,
    env_fingerprint,
    delegate_server,
    parent_server,
)
from cli_subagents.runtimes.reviewers import AGY_REVIEW_BUDGET, build_chain

MAX_PROMPT_CHARS = 24_000  # the prompt travels as one command-line argument
MAX_WINDOWS_CMDLINE_UTF16 = 32_000  # Windows limits the whole quoted command line, in UTF-16 code units
# `agy usage` took 4.6 to 5.4 s and `agy --version` up to 2.0 s with agy 1.6.1 (2026-12-22). Together the
# limits stay inside the Usage pane's 22 s budget for one refresh.
USAGE_TIMEOUT_SECONDS = 14
USAGE_VERSION_TIMEOUT_SECONDS = 6


def _on_windows() -> bool:
    return os.name == "nt"


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def windows_cmdline_too_long(argv: list[str]) -> bool:
    """RT-34: on Windows the limit counts UTF-16 units of the quoted argv, not Python characters."""

    return _on_windows() and _utf16_units(subprocess.list2cmdline(argv)) > MAX_WINDOWS_CMDLINE_UTF16

# agy rejects --effort for third-party models ("--effort is not supported for model ...", checked with
# claude-sonnet-4-6 in agy 1.4.0), and ids like gemini-4-hydrogen-high or gpt-oss-120b-medium carry their level.


def takes_effort(model: str | None) -> bool:
    """Whether agy accepts --effort next to this model id (unset = agy's default model, which does)."""

    if not model:
        return True
    return not (model.startswith(("claude-", "gpt-")) or EFFORT_SUFFIX_RE.search(model))
MODES = {"read": "plan", "full": "accept-edits"}
VALID_MODES = ("plan", "accept-edits", "auto")
GATED_ACCESS = ("read", "edit")
UNIFIED_LOGIN_MARKER = "antigravity-unified-session"  # empty, in .gemini: the login is in the unified keyring entry
PRIMARY_FOLDER = "primary"  # homes/antigravity/primary; "primary" can't be an account name
REVIEWER_FOLDER = ".reviewer"  # homes/antigravity/.reviewer/<account>; account names can't start with a dot
HOST_IMPORT_ROOT = Path(__file__).resolve().parents[2]  # active csa package import root: readable, never editable by a worker

WORKER_NOTE = (
    "[You are running as a delegated subagent for another agent session, which will read your "
    "final message. Work only on this task, stay inside its scope, and end with a short summary "
    "of what you did, the result, and anything left open.]\n\n"
)
GATE_NOTE = (
    " An automatic reviewer approves or denies each of your tool calls. If one is denied, the reason "
    "comes back to you: don't repeat it, find another way, ask the main session for permission if you need "
    "exactly that action (its clear yes counts), or say in your final message what you couldn't do. The reviewer "
    "sees your last message, so say in one short sentence what an unusual command is for."
)
SANDBOX_NOTE = (
    " Shell commands run in a sandbox: no network, and writes only to the workspace and temp folders. "
    "If a command really needs the network or other folders, run it with BypassSandbox set to true; "
    "the reviewer then decides."
)

LIMIT_RE = re.compile(r"quota|resource exhausted|rate limit|usage limit|\b429\b", re.IGNORECASE)
# RT-26: OS storage failures mention quota too, but they are not provider exhaustion.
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
THIRD_PARTY_QUOTA_RE = re.compile(r"\bthird-party quota reached\b", re.IGNORECASE)
RELATIVE_RESET_RE = re.compile(r"\bresets in\s+((?:\d{1,9}\s*[dhms]\s*)+)(?!\w)", re.IGNORECASE)
CAPACITY_RE = re.compile(
    r"\boverloaded\b|\bno capacity available for model\b|\bmodel is at capacity\b|"
    r"\b503\s+(?:UNAVAILABLE|Service Unavailable)\b|\bUNAVAILABLE\s*\(code 503\)|"
    r"\bmodel is currently experiencing high demand\b", re.IGNORECASE,
)
# Only wording that says the CLI itself lacks a login; "sign in" alone shows up in ordinary output.
AUTH_RE = re.compile(
    r"authentication (is )?required|authentication expired|not (currently )?signed in|unauthenticated"
    r"|not logged into antigravity|log back in|visit the url to log in",
    re.IGNORECASE,
)
# What agy prints on stderr when it has no usable login. A headless run then waits for a
# login code until --print-timeout, so the runner stops it as soon as this shows up.
LOGIN_PROMPT_RE = re.compile(
    r"You are not logged into Antigravity|Authentication expired|Please log back in"
    r"|Authentication required\.? Please visit the URL",
    re.IGNORECASE,
)

FAQ_URL = (
    "https://antigravity.google/docs/faq"
    "#can-i-use-antigravity-cli-headless-mode-in-third-party-coding-agents-or-automate-account-switching"
)
ADD_NOTE = (
    "Use at your own risk: Google's Antigravity FAQ says consumer plans don't support automating "
    f"account switching ({FAQ_URL}). csa switches between your Google accounts when one runs out, "
    "like for the other CLIs; set failover = \"off\" under [antigravity] to keep jobs on your main account."
)

# agy stores its login in a file instead of the OS keyring when it detects an SSH session.
# Dummy values; the same three variables a community skill exports for this.
SSH_ENV = {
    "SSH_CONNECTION": "127.0.0.1 50000 127.0.0.1 22",
    "SSH_CLIENT": "127.0.0.1 50000 22",
    "SSH_TTY": "/dev/pts/0",
}
# On macOS and Linux the XDG folders move into the account folder too (as agys does).
XDG_ENV = {
    "XDG_CONFIG_HOME": ".config",
    "XDG_DATA_HOME": ".local/share",
    "XDG_STATE_HOME": ".local/state",
    "XDG_CACHE_HOME": ".cache",
}
# Variables that carry a Google login or key of their own: an extra account must use only its file login.
GOOGLE_LOGIN_ENV = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "GOOGLE_GENAI_USE_GCA",
    "GOOGLE_CLOUD_ACCESS_TOKEN",
    "CLOUDSDK_CONFIG",
    # RT-19: selects Application Default Credentials, so an extra account would
    # otherwise authenticate with machine credentials instead of its file login.
    "AGY_ADC_AUTH",
)


def file_login_env(home: Path) -> dict[str, str]:
    env = {"HOME": str(home), "USERPROFILE": str(home), **SSH_ENV}
    if os.name != "nt":
        env.update({key: str(home / relative) for key, relative in XDG_ENV.items()})
    return env


# Login files agy writes in an SSH-style session, relative to the account folder. The first
# name is the one caam and a community skill report; the others are fallbacks. Any file whose
# name contains "oauth-token" in .gemini/antigravity-cli (or one folder below) counts too.
TOKEN_LOGIN_FILES = (
    ".gemini/antigravity-cli/antigravity-oauth-token",
    ".gemini/oauth_creds.json",
)
LEGACY_LOGIN_FILES = (
    ".gemini/google_accounts.json",
)
LOGIN_FILES = TOKEN_LOGIN_FILES + LEGACY_LOGIN_FILES
TOKEN_MARK = "oauth-token"

# The shared setup, relative to the primary ~/.gemini, synced as three folders so each
# gets its own manifest. hooks.json and settings.json are written per folder instead
# (the user's content plus the review gate), and config.json is shared with an extra
# account only when it doesn't select a login of its own (see IDENTITY_KEYS).
ROOT_PLAN = sync.SyncPlan(files=("GEMINI.md", "AGENTS.md"))
CONFIG_FILES = ("GEMINI.md", "AGENTS.md")
CLI_FILES: tuple[str, ...] = ()
IDENTITY_KEYS = {("config", "config.json"): "enableAdc"}
SETTINGS_IDENTITY_KEY = "modelProvider"
SYNCED_FOLDERS = ("", "config", "antigravity-cli")
SELF_COMMANDS = {"csa", "csa.exe", "cli-subagents-mcp", "cli-subagents-mcp.exe"}
SELF_NAMES = {"cli-subagents", "cli_subagents"}
PROBE_JOB = "probe"  # job id used by csa accounts add/sync and csa launch: no worker, no channel
# The job tools of a worker that may start helpers (depth below max_depth). A neutral name:
# the model sees it, and agy workers never see the product name.
DELEGATE_SERVER = "subagents"
MCP_MARKER = ".cli-subagents-mcp-config"
# Read paths in a worker folder (and their sources in ~/.gemini) that hold the shared setup.
SETUP_READ_PATHS = (
    "GEMINI.md", "AGENTS.md", "config/GEMINI.md", "config/AGENTS.md", "config/rules", "config/skills",
    "config/workflows", "antigravity-cli/rules", "antigravity-cli/skills", "antigravity-cli/plugins",
    "antigravity-cli/mcp", "antigravity-cli/builtin",
)


def gemini_root(config: RuntimeConfig) -> Path:
    """The primary ~/.gemini folder (config.primary is its antigravity-cli folder by default)."""

    primary = Path(config.primary).expanduser()
    return primary.parent if primary.name == "antigravity-cli" else primary


def _shared_skill_entry(root: Path) -> dict[str, Any] | None:
    """Project only the installed Claude entry. The worker's home differs from the manifest owner's."""
    from cli_subagents import context

    block = context.block_version(root / "GEMINI.md")
    if not block or not block[1].is_absolute():
        return None
    skills = block[1] / "skills"
    manifest = context._read_manifest(root / "config" / "skills.json")
    for item in (manifest or {}).get("entries", []):
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        path = item["path"]
        source = root.parent / path[2:] if path.startswith(("~/", "~\\")) else Path(path)
        if not source.is_absolute() or not same_path(source, skills):
            continue
        excluded = item.get("exclude", [])
        if (item.keys() - {"path", "exclude"} or not isinstance(excluded, list)
                or not all(isinstance(name, str) for name in excluded) or not skills.is_dir()):
            return None
        entry = context.skill_entry(skills, root)
        if excluded:
            entry["exclude"] = sorted(set(excluded).union(entry.get("exclude", [])))
        return entry
    return None


def _is_self_server(name: str, server: Any) -> bool:
    """True for this tool's own MCP server: a worker must not start subagents of its own."""

    if str(name).lower() in SELF_NAMES:
        return True
    if not isinstance(server, dict):
        return False
    command = Path(str(server.get("command") or "")).name.lower()
    args = server.get("args")
    args = [str(item) for item in args] if isinstance(args, list) else []
    return command in SELF_COMMANDS or any("cli_subagents" in item for item in args)


def _restored_env() -> dict[str, str]:
    """The real HOME and login variables for a worker's helper tools, which agy starts with the worker's own.

    A worker runs with HOME in its temporary folder and, on an extra account, the SSH variables
    that make agy keep its login in a file there (and XDG folders off Windows). Helpers started
    with those would look for your setup in the wrong home, and an Antigravity helper on the
    primary account would ask for a login. This runs in the job's runner, whose environment is
    the real one: its values go back in, and the variables it doesn't have are listed in
    CLI_SUBAGENTS_UNSET_ENV for the server to drop. Only these paths and markers are written;
    API keys stay out of the file.
    """

    restored: dict[str, str] = {}
    unset: list[str] = []
    for key in ("HOME", "USERPROFILE", *SSH_ENV, *XDG_ENV):
        value = os.environ.get(key)
        if value is None:
            unset.append(key)
        else:
            restored[key] = value
    restored["CLI_SUBAGENTS_UNSET_ENV"] = ",".join(unset)
    return restored


def _identity_reason(path: Path, key: str) -> str | None:
    """Why a settings file can't be shared (it sets the key, or can't be read), or None if it can."""

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return "could not be read as JSON"
    if isinstance(data, dict) and key in data:
        return f"sets {key}, which can select a login of its own"
    return None


def _same_settings(text: str, wanted: dict[str, Any]) -> bool:
    """True when settings.json text means the same as `wanted`: agy drops keys that hold their default."""

    try:
        current = json.loads(text)
    except ValueError:
        return False
    if not isinstance(current, dict):
        return False

    def strip(data: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in data.items() if (key, value) != ("toolPermission", agy_review.install.TOOL_PERMISSION)}

    return strip(current) == strip(wanted)


def _link_folder(target: Path, link: Path) -> bool:
    """A junction (Windows) or symlink to a folder; never a copy, since the folder holds a login file."""

    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        try:
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
            return True
        except (ImportError, OSError):
            pass
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


# The only git config keys a sandboxed worker may see: its commit identity. Copying the whole
# file (or an include.path to it, which the sandbox roots don't cover anyway) would also hand the
# worker credential helpers, URL rewrites, aliases and signing programs it must never run. The
# values are read by git itself (never a hand parser, whose quoting/escape rules drift from
# git's) on this host side, and only the three extracted values cross into the worker.
GIT_IDENTITY_KEYS = ("name", "email", "signingkey")
_git_no_includes: list[str] | None = None
_git_no_includes_program: str | None = None  # the resolved git the cached probe belongs to


def _git_no_includes_flag(git: str) -> list[str] | None:
    """["--no-includes"] when this git takes it, [] when it doesn't, None when git can't run.

    `git` is the absolute path resolved once by the caller (see _write_git_config),
    never a bare name a worker folder could plant (X-1). Probed once per resolved
    program against `git config -h`: newer gits spell it `[--includes]`, older ones
    list `--no-includes` among the options. Without the flag, modern git still
    doesn't expand includes for `git config --file ... --get`.
    """

    global _git_no_includes, _git_no_includes_program
    if _git_no_includes is not None and _git_no_includes_program == git:
        return _git_no_includes
    try:
        done = subprocess.run(
            [git, "config", "-h"], capture_output=True, timeout=10,
            stdin=subprocess.DEVNULL, **no_window_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = done.stdout.decode("utf-8", "replace") + done.stderr.decode("utf-8", "replace")
    _git_no_includes = ["--no-includes"] if "--no-includes" in text or "[--includes]" in text else []
    _git_no_includes_program = git
    return _git_no_includes


def _read_git_identity(path: Path, identity: dict[str, str], git: str) -> bool:
    """Read one gitconfig file's identity keys into `identity` via git; later files win.

    A present-but-empty value counts (it clears what an earlier file set, as in git). Returns
    False only when git itself can't run; a malformed file simply contributes nothing.
    """

    flag = _git_no_includes_flag(git)
    if flag is None:
        return False
    for key in GIT_IDENTITY_KEYS:
        try:
            done = subprocess.run(
                [git, "config", *flag, "--file", str(path), "-z", "--get", f"user.{key}"],
                capture_output=True, timeout=10, stdin=subprocess.DEVNULL, **no_window_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if done.returncode == 0:
            value = done.stdout.decode("utf-8", "replace")
            identity[key] = value[:-1] if value.endswith("\0") else value
        elif done.returncode != 1:  # 1 = key absent; anything else (e.g. malformed file) stops this file
            break
    return True


def _write_git_config(worker: Path) -> None:
    """Copy only your git identity into a worker's temporary home.

    git finds its global config through HOME, which is the temporary home, so commits failed with
    "Author identity unknown". An include.path to your real files would name files outside the
    sandbox roots (and import every key in them), so just the three identity keys are copied from
    the same files git reads; `git config --global` in the worker writes to this temporary file.
    When git itself can't run here, nothing is written: no identity is better than a guessed one.
    Git is resolved once, to an absolute path, and that path is used for the probe and
    every read (X-1); unresolved, nothing is written and no subprocess runs.
    """

    found = find_program("git")
    if not found:
        return
    git = os.path.abspath(found)
    user = Path.home()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    # git reads the XDG file first and ~/.gitconfig after it, so the later one wins on a clash
    # (including an empty value there, which clears the XDG one).
    sources = [(Path(xdg).expanduser() if xdg else user / ".config") / "git" / "config", user / ".gitconfig"]
    identity: dict[str, str] = {}
    for source in sources:
        if source.is_file() and not _read_git_identity(source, identity, git):
            return
    lines = [
        "[user]",
        *(
            '\t{} = "{}"'.format(
                key, identity[key].replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
            )
            for key in GIT_IDENTITY_KEYS
            if key in identity
        ),
    ]
    if len(lines) > 1:
        (worker / ".gitconfig").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _inside_account_root(path: Path, root: Path) -> bool:
    """True when `path` stays inside `root` with no linked ancestor between `root` and `path`."""

    resolved_root = root.resolve()
    cur = path
    while True:
        if same_path(cur, root):
            break
        if is_link(cur):
            return False
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent
    try:
        resolved = path.resolve()
        return same_path(resolved, resolved_root) or resolved.is_relative_to(resolved_root)
    except OSError:
        return False


def has_file_login(home: Path, *, include_legacy: bool = True) -> bool:
    """True when agy's login file exists under `home` (checked by name only, never read)."""

    candidates = LOGIN_FILES if include_legacy else TOKEN_LOGIN_FILES
    if any((home / name).is_file() for name in candidates):
        return True
    cli = home / ".gemini" / "antigravity-cli"
    try:
        folders = []
        for entry in cli.iterdir():
            if TOKEN_MARK in entry.name.lower() and entry.is_file():
                return True
            if entry.is_dir() and not is_link(entry):
                folders.append(entry)
        for folder in folders:
            if any(TOKEN_MARK in entry.name.lower() and entry.is_file() for entry in folder.iterdir()):
                return True
    except OSError:
        return False
    return False


def quota_windows(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Translate agy usage buckets to CSA's utilization and reset fields."""

    groups = {}
    for group in payload["command"]["data"]["groups"]:
        windows = {}
        for bucket in group["buckets"]:
            name = {"weekly": "seven_day", "5h": "five_hour"}.get(bucket.get("window"))
            if name is None:
                continue
            left = bucket.get("remaining_fraction")
            reset = _reset_time(bucket, None, "")
            windows[name] = {
                "utilization": 1 - left if isinstance(left, (int, float)) and 0 <= left <= 1 else None,
                "resets_at": reset if reset and reset > 0 else None,
            }
        if windows:
            groups[group["name"]] = windows
    return groups


def _reset_time(result: dict[str, Any], error: Any, text: str) -> float | None:
    values = []
    for source in (result, error if isinstance(error, dict) else {}):
        values.extend(source.get(key) for key in ("resets_at", "resetsAt", "reset_time", "resetTime"))
    match = re.search(r"reset(?:s)?(?: at| time)?[\s:=]+(\d{4}-\d\d-\d\d[T ][\d:.]+(?:Z|[+-]\d\d:\d\d)?)", text, re.IGNORECASE)
    if match:
        values.append(match.group(1))
    for value in values:
        try:
            if isinstance(value, (int, float)):
                return float(value)
            if isinstance(value, str) and value:
                return float(value) if value.replace(".", "", 1).isdigit() else datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError):
            continue
    relative = RELATIVE_RESET_RE.search(text)
    if relative:
        units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        seconds = sum(int(amount) * units[unit] for amount, unit in re.findall(r"(\d+)\s*([dhms])", relative[1].lower()))
        return time.time() + seconds if seconds else None
    # X-2 residual: "will reset in 5h", word-unit durations, clock times.
    from cli_subagents.accounts import stated_reset

    return stated_reset(text or "")


class AntigravityParser:
    def __init__(self, review_log: Path | None = None) -> None:
        self.session_id: str | None = None
        self.init: dict[str, Any] = {}
        self.last_text = ""
        self.tool_uses = 0
        self.last_tool: str | None = None
        self.result: dict[str, Any] | None = None
        self.review_log = review_log  # set when the job ran behind the review gate
        self._texts: dict[int, str] = {}
        self._steps_seen: set[int] = set()
        self._user_steps: set[int] = set()  # the prompt, then every message a hook added while it ran

    def feed(self, event: dict[str, Any]) -> dict[str, Any] | None:
        kind = event.get("event")
        if event.get("conversation_id"):
            self.session_id = event["conversation_id"]
        if kind == "init":
            init = event.get("init") or {}
            self.init = {
                "model": init.get("model"),
                "permission_mode": init.get("permission_mode"),
                "tools": len(init.get("tools") or []),
            }
        elif kind == "step_update":
            step = event.get("step_update") or {}
            index = int(step.get("step_index") or 0)
            step_type = step.get("step_type")
            if step_type == "agent_response":
                self._texts[index] = self._texts.get(index, "") + str(step.get("text_delta") or "")
                if self._texts[index].strip():
                    self.last_text = self._texts[index]
            elif step_type == "user_input":
                self._user_steps.add(index)
            elif step_type is not None and index not in self._steps_seen:
                self._steps_seen.add(index)
                self.tool_uses += 1
                self.last_tool = str(step.get("tool_name") or step_type)
        elif kind == "result":
            self.result = event.get("result") or {}
            self.session_id = self.result.get("conversation_id") or self.session_id
            if self.result.get("response"):
                self.last_text = str(self.result["response"])
        return None

    def progress(self) -> dict[str, Any]:
        return {"tool_uses": self.tool_uses, "last_tool": self.last_tool, "last_text": self.last_text[-600:]}

    def final_text(self, response: str) -> str:
        """The answer: agy's response repeats every message of the run, and the answer is the last.

        Only a response that is exactly the run's messages in order is cut to the last one, so
        the main session gets the answer without the repeated progress messages.
        """

        steps = [text.strip() for _index, text in sorted(self._texts.items()) if text.strip()]
        if len(steps) < 2 or not response.endswith(steps[-1]):
            return response
        rest = response
        for text in steps:
            found = rest.find(text)
            if found < 0 or rest[:found].strip():
                return response  # something else is in there: keep agy's text as it is
            rest = rest[found + len(text):]
        return steps[-1] if not rest.strip() else response

    def finish(self, exit_code: int | None, stderr_tail: str) -> AttemptResult:
        result = self.result or {}
        common = {"session_id": self.session_id, "usage": result.get("usage"), "num_turns": result.get("num_turns"),
                  "messages_seen": max(0, len(self._user_steps) - 1)}
        raw_response = str(result.get("response") or "").strip()
        response = self.final_text((raw_response or self.last_text).strip())
        if result.get("status") == "SUCCESS" and exit_code == 0:
            denied = [item for item in result.get("denied_actions") or [] if isinstance(item, dict)]
            if denied and not raw_response:
                # RT-24: judge denied actions against the raw response, before progress text is
                # substituted for it; keep that progress text as the error's partial output.
                return AttemptResult(ERROR, message=self._denied_message(denied, stderr_tail), text=self.last_text, **common)
            return AttemptResult(SUCCESS, text=response, **common)
        text = response  # retain the response even if the CLI failed after emitting it
        error = result.get("error")
        error_text = error if isinstance(error, str) else str((error or {}).get("message") or "")
        # A terminal vendor error can appear in the response field of an ERROR result.
        raw_response = result.get("response")
        quota_response = raw_response if (result.get("status") == "ERROR" and isinstance(raw_response, str)
                                         and THIRD_PARTY_QUOTA_RE.match(raw_response.lstrip())) else ""
        haystack = "\n".join(part for part in (error_text, quota_response, stderr_tail) if part)
        message = next((line.strip() for line in haystack.splitlines() if line.strip()), "")[:300]
        code = error.get("code") if isinstance(error, dict) else None
        third_party_quota = THIRD_PARTY_QUOTA_RE.search(haystack)
        if not third_party_quota and code != 429 and (code == 503 or CAPACITY_RE.search(haystack)):
            return AttemptResult(ERROR, message=message or "model at capacity (HTTP 503)", text=text,
                                 error_text=haystack[-4000:], at_capacity=True, **common)
        if code == 429 or LIMIT_RE.search(_without_storage_errors(haystack)):
            return AttemptResult(
                USAGE_LIMIT, message=message or "quota reached", text=text, error_text=haystack[-4000:],
                resets_at=_reset_time(result, error, haystack), **common
            )
        if AUTH_RE.search(haystack):
            return AttemptResult(AUTH, message=message or "Antigravity needs a login", text=text, **common)
        status = result.get("status")
        detail = message or (f"result status {status}" if status else "no result")
        return AttemptResult(ERROR, message=f"agy exited with status {exit_code}: {detail}", text=text, **common)

    def _denied_message(self, denied: list[dict[str, Any]], stderr_tail: str) -> str:
        names = sorted({str(item.get("display_name") or item.get("action") or "?") for item in denied})
        actions = sorted({str(item.get("action") or "?") for item in denied})
        message = (
            f"agy stopped without an answer: it refused {', '.join(names)} (permission {', '.join(actions)}) "
            "because a headless run can't ask for approval."
        )
        if self.review_log is not None and not review_store.read_log(self.review_log):
            message += " The review gate never answered, so its hook did not load; check config/hooks.json in the worker's folder."
        elif self.review_log is None:
            message += " This job ran without the review gate (access full skips it; see docs/gemini.md)."
        detail = next((line.strip() for line in stderr_tail.splitlines() if "permission" in line.lower()), "")
        return (message + (f" agy said: {detail[:300]}" if detail else ""))[:900]


# agy updates itself by renaming agy.exe to agy.EXE.<unix ns>.old and then having a
# background copy of itself (`--bg-updater`) write the new agy.exe. When that copy dies
# in between (a job object closing on it, a reboot), agy.exe is gone and only the
# .old copy is left. A rename this recent may still be an update in progress.
UPDATE_IN_PROGRESS_SECONDS = 15 * 60


def restore_interrupted_update(folder: Path, now: float | None = None) -> Path | None:
    """Put agy.exe back from the newest .old copy an unfinished self-update left, or None.

    The .old copy stays (agy's next update removes it). The copy is written under a
    temporary name and renamed into place, so a reader never sees half a binary.
    """

    target = folder / "agy.exe"
    try:
        if target.exists():
            return None
        olds = [path for path in folder.iterdir()
                if path.is_file() and path.name.lower().startswith("agy.exe.") and path.name.lower().endswith(".old")]
    except OSError:
        return None
    if not olds:
        return None

    def renamed_at(path: Path) -> float | None:
        parts = path.name.split(".")
        return int(parts[2]) / 1e9 if len(parts) == 4 and parts[2].isdigit() else None

    newest = max(olds, key=lambda path: (renamed_at(path) or 0.0, path.name))
    when = renamed_at(newest)
    if when is not None and (time.time() if now is None else now) - when < UPDATE_IN_PROGRESS_SECONDS:
        return None
    partial = folder / f"agy.exe.csa-restore-{os.getpid()}.tmp"
    try:
        shutil.copy2(newest, partial)
        os.replace(partial, target)
    except OSError:
        with suppress(OSError):
            partial.unlink()
        return None
    return target


class UsageUnavailable(RuntimeError):
    """agy can't report its quota; the message is safe to store and show."""


class AntigravityRuntime:
    name = "antigravity"
    add_note = ADD_NOTE
    # agy records each conversation's workspace_uris and project_id (conversation_summaries.db) and
    # documents nothing about resuming in another folder; refused until that is checked.
    resume_folder_fixed = ("Antigravity keeps each conversation's workspace with the conversation, and resuming "
                           "one in another folder is untested, so a continuation can't change its folder")

    # agy's self-update runs as a background copy of agy; cutting it off between its
    # rename and its write leaves no agy.exe, so a finished job waits for it this long.
    spare_on_exit = ("--bg-updater",)
    spare_seconds = 300.0

    def __init__(self) -> None:
        self._review_log: Path | None = None

    def find_binary(self, config: RuntimeConfig) -> list[str] | None:
        override = os.environ.get("CLI_SUBAGENTS_AGY_COMMAND")
        if override:
            return list(json.loads(override))
        # locate_program never resolves a bare name against the current folder.
        for candidate in (config.binary, os.environ.get("AGY_CMD"), "agy"):
            found = locate_program(candidate)
            if found:
                return [found]
        local = os.environ.get("LOCALAPPDATA")
        if local and (Path(local) / "agy" / "bin" / "agy.exe").is_file():
            return [str(Path(local) / "agy" / "bin" / "agy.exe")]
        if local and (restored := restore_interrupted_update(Path(local) / "agy" / "bin")):
            return [str(restored)]
        return None

    # Accounts -------------------------------------------------------------

    def account_env(self, config: RuntimeConfig, account: Account) -> dict[str, str]:
        """The primary keeps the normal environment; an extra account gets its own HOME and a file login."""

        env = clean_environment()
        apply_proxy_env(env, effective_proxy(config, account))
        if account.is_primary:
            return env
        for key in list(env):
            if key.upper() in GOOGLE_LOGIN_ENV:
                del env[key]
        env.update(file_login_env(Path(account.home).expanduser()))
        return env

    def worker_home(self, config: RuntimeConfig, account: Account) -> Path | None:
        """The account's state folder, or None when the primary must use the real home."""

        if not account.is_primary:
            return Path(account.home).expanduser()
        if has_file_login(gemini_root(config).parent, include_legacy=False):
            return None
        return homes_dir() / "antigravity" / PRIMARY_FOLDER

    def worker_env(self, config: RuntimeConfig, account: Account, home: Path | None) -> dict[str, str]:
        env = self.account_env(config, account)
        if home is not None:
            env["HOME"] = str(home)
            env["USERPROFILE"] = str(home)
        return env

    def logged_in(self, account: Account) -> bool:
        """An extra account counts as logged in when agy's login file exists (checked by name only)."""

        return has_file_login(Path(account.home).expanduser())

    def login_hint(self, account: Account) -> str:
        if account.is_primary:
            return "Run agy in a terminal and sign in."
        return f"Run: csa accounts login {account.name} --runtime antigravity"

    def preflight(self, config: RuntimeConfig, account: Account) -> AttemptResult | None:
        """Ends an extra-account job at once when the account has no login yet."""

        if account.is_primary or self.logged_in(account):
            return None
        return AttemptResult(
            AUTH, message=f"Antigravity account '{account.name}' has no login yet. {self.login_hint(account)}"
        )

    def check_stderr(self, text: str, account: Account) -> AttemptResult | None:
        """Called by the runner on new stderr: stop a run that is waiting for a login."""

        match = LOGIN_PROMPT_RE.search(text or "")
        if not match:
            return None
        line = next((part.strip() for part in text[match.start():].splitlines() if part.strip()), match.group(0))
        return AttemptResult(AUTH, message=f"{line[:200]} {self.login_hint(account)}", error_text=text[-4000:])

    def _run_quiet(self, config: RuntimeConfig, args: list[str], timeout: int = 60) -> tuple[int, str]:
        command = self.find_binary(config)
        if not command:
            return 127, "agy binary not found"
        try:
            completed = subprocess.run(
                [*command, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, env=clean_environment(), stdin=subprocess.DEVNULL, **no_window_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, f"{type(exc).__name__}: {exc}"
        return completed.returncode, (completed.stdout or "") + (completed.stderr or "")

    def version(self, config: RuntimeConfig, timeout: int = 60) -> str | None:
        try:
            command = self.find_binary(config)
            # The timeout is part of the key: a result probed under a 2s bound is
            # never served to a 60s caller, nor the reverse; each bound caches apart.
            key = (("antigravity", "version", tuple(command), env_fingerprint(clean_environment()), timeout)
                   if command else None)
        except Exception:
            key = None  # unkeyable config (e.g. a test double): probe uncached, as before
        if key is None:
            code, output = self._run_quiet(config, ["--version"], timeout=timeout)
            return output.strip().splitlines()[0] if code == 0 and output.strip() else None

        def probe() -> str | None:
            code, output = self._run_quiet(config, ["--version"], timeout=timeout)
            return output.strip().splitlines()[0] if code == 0 and output.strip() else None

        return cached_probe(key, probe, cacheable=lambda value: value is not None)

    def usage_command(self, config: RuntimeConfig) -> list[str]:
        """The `agy usage` command. Raises UsageUnavailable, naming the cause, when agy can't run it."""

        command = self.find_binary(config)
        if not command:
            raise UsageUnavailable("agy not found")
        # Through version() with its own bound, cached apart from the 60s probe.
        output = self.version(config, timeout=USAGE_VERSION_TIMEOUT_SECONDS)
        if output is None:
            raise UsageUnavailable("agy did not answer its version check")
        version = re.match(r"^v?(\d+\.\d+\.\d+)\b", output.strip())
        # Older versions may interpret a bare positional argument as a prompt.
        if not version or tuple(map(int, version.group(1).split("."))) < (1, 5, 23):
            found = f"agy {version.group(1)}" if version else "this agy"
            raise UsageUnavailable(f"{found} has no usage command (needs agy 1.5.23 or newer)")
        return [*command, "usage", "--json"]

    def usage_windows(self, config: RuntimeConfig, account: Account, command: list[str]) -> dict:
        completed = subprocess.run(
            command, capture_output=True, timeout=USAGE_TIMEOUT_SECONDS, env=self.account_env(config, account),
            stdin=subprocess.DEVNULL, **no_window_kwargs(),
        )
        if completed.returncode == 0:
            return quota_windows(json.loads(completed.stdout))
        stderr = completed.stderr
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
        raise RuntimeError(f"agy usage exited {completed.returncode}: {lines[0][:200] if lines else 'no stderr'}")

    def auth_status(self, config: RuntimeConfig, account: Account) -> dict[str, Any]:
        """Primary: lists models, which needs a login but no model request. Extra accounts: the login file.

        agy models isn't run for an extra account: without a login it would wait for a login code.
        """

        if not account.is_primary:
            # A file check, no spawn: never cached, so a login appearing is seen at once.
            if self.logged_in(account):
                return {"loggedIn": True, "method": "file"}
            return {"loggedIn": False, "method": "file", "error": f"no login file yet. {self.login_hint(account)}"}
        try:
            command = self.find_binary(config)
            key = (("antigravity", "auth", tuple(command), env_fingerprint(clean_environment()))
                   if command else None)
        except Exception:
            key = None  # unkeyable config (e.g. a test double): probe uncached, as before
        if key is not None:
            return cached_probe(key, lambda: self._auth_status_probe(config),
                                cacheable=lambda value: bool(value.get("loggedIn")))
        return self._auth_status_probe(config)

    def _auth_status_probe(self, config: RuntimeConfig) -> dict[str, Any]:
        code, output = self._run_quiet(config, ["models"], timeout=90)
        models = [line.split()[0] for line in output.splitlines() if re.match(r"^[a-z0-9][a-z0-9._-]*\s", line)]
        if code == 0 and models:
            return {"loggedIn": True, "models": models}
        return {"loggedIn": False, "error": output.strip().splitlines()[-1][:200] if output.strip() else f"exit {code}"}

    def login_command(self, config: RuntimeConfig, account: Account) -> tuple[list[str], dict[str, str]]:
        """Plain interactive agy. In an extra account's environment it shows a sign-in link and asks for the code."""

        command = self.find_binary(config)
        if not command:
            raise RuntimeError("agy binary not found; install Antigravity CLI or set [antigravity] binary")
        return [*command], self.account_env(config, account)

    def login_cwd(self, account: Account) -> str | None:
        return None if account.is_primary else str(Path(account.home).expanduser())

    def login_instructions(self, account: Account) -> str:
        if account.is_primary:
            return "Sign in in agy, then exit it."
        return (
            "agy prints a Google sign-in link. Open it, sign in with the account this profile should use, "
            "paste the code back into agy, then exit agy (/exit or Ctrl+C). Ignore odd characters in the "
            "prompt: agy thinks it runs over SSH and queries the terminal."
        )

    # Conversation transfer ------------------------------------------------

    @staticmethod
    def conversation_folder(account: Account) -> Path:
        """The antigravity-cli folder that holds an account's job conversations (follows worker_home)."""

        home = Path(account.home).expanduser()
        if not account.is_primary:
            return home / ".gemini" / "antigravity-cli"
        # The primary's home is the [antigravity] primary path (~/.gemini/antigravity-cli by default),
        # but its jobs run in homes/antigravity/primary unless its login is a token file in the real home.
        gemini = home.parent if home.name == "antigravity-cli" else home
        if has_file_login(gemini.parent, include_legacy=False):
            return Path.home() / ".gemini" / "antigravity-cli"
        return homes_dir() / "antigravity" / PRIMARY_FOLDER / ".gemini" / "antigravity-cli"

    def transfer_session(self, source: Account, target: Account, session_id: str, cwd: str) -> bool:
        """Copy an agy conversation so `target` can continue it with --conversation. Copies only.

        agy keeps a conversation as conversations/<id>.db plus brain/<id>/ in the account's
        antigravity-cli folder. Checked by hand on 2026-11-28 between two AI Pro accounts: the
        copy resumed there with its memory intact (the prompt cache did not carry over). A copy
        the target already has is replaced only when the source's is newer, so resuming an older
        job never overwrites a conversation that went on in the target. Never writes through a
        link; returns False when it can't copy, and the runner then starts fresh with a summary.
        """

        if not isinstance(session_id, str) or not re.fullmatch(r"[0-9A-Za-z-]{8,64}", session_id):
            return False
        source_root = self.conversation_folder(source)
        target_root = self.conversation_folder(target)
        try:
            with file_lock(state_dir() / "antigravity-transfer.lock", timeout=30):
                return self._copy_conversation(source_root, target_root, session_id)
        except OSError:
            return False

    @staticmethod
    def _conversation_time(database: Path) -> int:
        """When agy last wrote a conversation: its .db, or the .db-wal next to it if newer."""

        times = [database.lstat().st_mtime_ns]
        wal = database.with_name(database.name + "-wal")
        if os.path.lexists(wal):
            times.append(wal.lstat().st_mtime_ns)
        return max(times)

    @staticmethod
    def _brain_entries(brain: Path) -> tuple[list[Path], list[Path]]:
        dirs, files = [brain] if brain.is_dir() else [], []
        for directory in dirs:
            for child in directory.iterdir():
                if is_link(child):
                    raise OSError(f"linked conversation entry: {child.name}")
                if child.is_dir():
                    dirs.append(child)
                elif child.is_file():
                    files.append(child)
                else:
                    raise OSError(f"invalid conversation entry: {child.name}")
        return dirs, files

    def _copy_conversation(self, source_root: Path, target_root: Path, session_id: str) -> bool:
        name = f"{session_id}.db"
        database = source_root / "conversations" / name
        wal = database.with_name(name + "-wal")
        brain = source_root / "brain" / session_id
        paths = (*database.parents, *brain.parents, database, wal, brain, database.with_name(name + "-shm"))
        if any(is_link(path) for path in paths) or not database.is_file():
            return False
        if os.path.lexists(brain) and not brain.is_dir():
            return False
        if os.path.lexists(wal) and not wal.is_file():
            return False
        dirs, files = self._brain_entries(brain)
        if same_path(source_root, target_root):
            return True
        has_wal = wal.is_file()
        if has_wal:
            files.append(wal)
        files.append(database)  # publish the database last
        source_version = self._conversation_time(database)
        target_database = target_root / "conversations" / name
        target_wal = target_database.with_name(name + "-wal")
        target_shm = target_database.with_name(name + "-shm")
        target_brain = target_root / "brain" / session_id
        target_dirs = [target_root / path.relative_to(source_root) for path in dirs]
        copies = [(path, target_root / path.relative_to(source_root)) for path in files]
        checked = {*target_database.parents, *target_brain.parents, target_brain, target_wal, target_shm,
                   *target_dirs, *(destination for _, destination in copies)}

        def target_state() -> bool | None:
            if any(is_link(path) for path in checked):
                return False
            if os.path.lexists(target_database):
                if not target_database.is_file():
                    return False
                if self._conversation_time(target_database) >= source_version:
                    return True  # keep a conversation that already continued here
            if os.path.lexists(target_wal) or os.path.lexists(target_shm):
                return False  # the target may be open and its sidecars belong to its database
            return None

        state = target_state()
        if state is not None:
            return state
        if any(os.path.lexists(path) and not path.is_file() for _, path in copies):
            return False
        with ExitStack() as cleanup:
            for path in target_dirs:
                path.mkdir(parents=True, exist_ok=True)
            target_database.parent.mkdir(parents=True, exist_ok=True)
            staged = []
            for source, destination in copies:
                info = source.stat()
                temporary = temp_sibling(destination)
                copy_exclusive(source, temporary)
                cleanup.callback(temporary.unlink, missing_ok=True)
                os.utime(temporary, ns=(info.st_atime_ns, info.st_mtime_ns))
                staged.append((temporary, destination))
            if self._conversation_time(database) != source_version or wal.is_file() != has_wal:
                return False  # the source changed while it was being copied
            state = target_state()
            if state is not None:
                return state
            for temporary, destination in staged[:-1]:
                os.replace(temporary, destination)
            try:
                os.replace(*staged[-1])
            except OSError:
                if has_wal:
                    target_wal.unlink()
                raise
        return True

    # Shared setup ---------------------------------------------------------

    def _plans(self, root: Path, report: dict[str, Any], primary: bool = False) -> list[tuple[str, sync.SyncPlan]]:
        files = {"config": list(CONFIG_FILES), "antigravity-cli": list(CLI_FILES)}
        try:
            # This tool's own plugin stays out: workers must not start subagents of their own.
            own = frozenset(
                ("plugins", entry.name)
                for entry in (root / "antigravity-cli" / "plugins").iterdir()
                if "cli-subagents" in entry.name.lower()
            )
        except OSError:
            own = frozenset()
        return [
            ("", ROOT_PLAN),
            ("config", sync.SyncPlan(whole=("rules",), folders=("skills",), files=tuple(files["config"]))),
            (
                "antigravity-cli",
                sync.SyncPlan(
                    whole=("rules",), folders=("skills", "plugins"), files=tuple(files["antigravity-cli"]), skip=own
                ),
            ),
        ]

    def _sync_identity_files(self, root: Path, gemini: Path, account: Account, report: dict[str, Any]) -> None:
        """Copy identity-sensitive config files instead of hard-linking, and remove them if they become excluded."""

        home = gemini.parent
        for (folder, name), key in IDENTITY_KEYS.items():
            source = root / folder / name
            dest = gemini / folder / name
            if not _inside_account_root(dest, home):
                report["conflicts"].append(f"{folder}/{name}: is a link in the account folder, left in place")
                continue
            if not source.is_file():
                continue
            reason = None if account.is_primary else _identity_reason(source, key)
            if reason:
                report["warnings"].append(f"{folder}/{name} {reason}; not shared with extra Antigravity accounts")
                if dest.is_file() and not is_link(dest):
                    dest.unlink(missing_ok=True)
                continue
            try:
                content = source.read_text(encoding="utf-8")
            except OSError:
                continue
            if dest.is_file() and os.path.samefile(source, dest):
                # Break any legacy hard-link by replacing atomically with an independent copy.
                write_text(dest, content)
                continue
            self._write_generated(dest, content, report, root=home)

    @staticmethod
    def _mirror_login_marker(config: RuntimeConfig, account: Account, gemini: Path, report: dict[str, Any]) -> None:
        """Give `gemini` the unified-login marker exactly when the account's own .gemini has it.

        Only whether the file exists is looked at: its content is never read or copied.
        """

        source = gemini_root(config) if account.is_primary else Path(account.home).expanduser() / ".gemini"
        marker = gemini / UNIFIED_LOGIN_MARKER
        if same_path(source, gemini):
            return
        try:
            if not (source / UNIFIED_LOGIN_MARKER).is_file():
                marker.unlink(missing_ok=True)
            elif not os.path.lexists(marker):
                gemini.mkdir(parents=True, exist_ok=True)
                marker.touch()
        except OSError as exc:
            report["warnings"].append(f"could not update {marker}, so agy may ask for a login: {exc}")

    def prepare(self, config: RuntimeConfig, account: Account, spec: JobSpec) -> dict[str, Any]:
        """Sync the persistent account folder for account commands and interactive launches."""
        return self._prepare(config, account, spec)

    @contextmanager
    def prepare_attempt(self, config: RuntimeConfig, account: Account, spec: JobSpec) -> Iterator[dict[str, Any]]:
        """Keep this launch's MCP config and hooks in a private home until it exits."""
        if self.worker_home(config, account) is None:
            yield self._prepare(config, account, spec)
            return
        job = job_dir(spec.job_id)
        make_private_dir(job)
        with TemporaryDirectory(prefix="agy-", dir=job, ignore_cleanup_errors=True) as worker:
            yield self._prepare(config, account, spec, worker=Path(worker))

    def _prepare(
        self, config: RuntimeConfig, account: Account, spec: JobSpec, *, worker: Path | None = None
    ) -> dict[str, Any]:
        report = sync.new_report()
        home = self.worker_home(config, account)
        if home is None:
            report["warnings"].append(
                "your primary Antigravity login is a token file in your home folder, so its jobs run there "
                "without the review gate and without the parent channel"
            )
            return report
        home = home.resolve()
        root = gemini_root(config)
        if same_path(home, root.parent) or same_path(home, Path.home()):
            raise RuntimeError(f"{home} is your own home folder; an extra Antigravity account needs its own folder")
        physical_home = os.path.normcase(str(home))
        lock_id = hashlib.sha256(os.fsencode(physical_home)).hexdigest()
        gemini = home / ".gemini"
        shared_plans = self._plans(root, report, primary=account.is_primary)
        with ExitStack() as locks:
            try:
                locks.enter_context(file_lock(state_dir() / "sync" / f"antigravity-home-{lock_id}.lock", timeout=30))
            except TimeoutError as exc:
                raise AccountSetupBusy(str(exc)) from exc
            make_private_dir(home)  # holds the account's login file (extra accounts)
            for check_dir in (gemini, gemini / "config", gemini / "antigravity-cli"):
                if not _inside_account_root(check_dir, home):
                    raise RuntimeError(
                        f"Antigravity account folder {home} contains a linked .gemini path redirecting outside it"
                    )
            for folder, plan in shared_plans:
                if worker is None or folder == "antigravity-cli":
                    self._sync_folder(root, gemini, folder, plan, report)
            # Per-job folders go into the generated settings only for a real job attempt (a worker
            # folder), rebuilt from the user's own settings each time: an account sync or interactive
            # launch keeps the plain gated settings, and no earlier job's folders linger here.
            read_folders = [spec.cwd, *spec.add_dirs] if worker is not None else ()
            self._write_settings(root, gemini, account, report, read_folders)
            self._mirror_login_marker(config, account, gemini, report)
            if worker is not None:
                self._link_worker_state(gemini, worker / ".gemini")
                if self._uses_own_agy_reviewer(config):
                    reviewer_home = self._prepare_reviewer_home(account, home, report)
                    if reviewer_home is not None:
                        self._mirror_login_marker(config, account, reviewer_home / ".gemini", report)
                        report["reviewer_home"] = str(reviewer_home)
            else:
                # Interactive sessions and account sync share this folder. It carries no job identity.
                self._sync_identity_files(root, gemini, account, report)
                report["review_gate"] = self._write_hooks(root, gemini, report)
                report["parent_channel"] = self._write_mcp_config(config, root, gemini, None, report)
        if worker is not None:
            private_gemini = worker / ".gemini"
            generated = None
            if config.worker_context or spec.read_first:
                from cli_subagents import context, hosts

                cwd = Path(spec.cwd)
                native = {folder / "AGENTS.md" for folder in hosts._project_folders(cwd, "antigravity")}
                source = root / "GEMINI.md"
                body = context.worker_context(cwd, source, source, native, report["warnings"]) if config.worker_context else ""
                required = context.required_context(spec.cwd, spec.read_first)
                if body or required:
                    data = source.read_bytes() if source.exists() else b""
                    if required:
                        data += b"\n\n" + required.encode("utf-8")
                        if len(data) > 24000:
                            raise ValueError("read_first exceeds Antigravity's 24000-byte rule limit")
                    if body:
                        extra = b"\n\n" + body.encode("utf-8")
                        if len(data) + len(extra) <= 24000:
                            data += extra
                        else:
                            report["warnings"].append("Worker context exceeds Antigravity's 24000-byte rule limit; "
                                                      "using the original shared-context pointers.")
                    generated = {"GEMINI.md": data}
            for folder, plan in shared_plans:
                if folder != "antigravity-cli":
                    self._sync_folder(root, private_gemini, folder, plan, report,
                                      generated=generated if not folder else None)
            if spec.read_first:
                if not generated or (private_gemini / "GEMINI.md").read_bytes() != generated["GEMINI.md"]:
                    raise ValueError("Could not supply read_first documents in the private Antigravity home")
            if report.get("shared_skills_root") and (root.parent / ".agents/skills").is_dir():
                self._sync_user_skills(root.parent, worker, report)
            self._sync_identity_files(root, private_gemini, account, report)
            self._mirror_login_marker(config, account, private_gemini, report)
            report["review_gate"] = self._write_hooks(root, private_gemini, report)
            if not self._write_mcp_config(config, root, private_gemini, spec, report):
                raise RuntimeError("could not write the Antigravity worker's MCP configuration")
            report["parent_channel"] = True
            report["can_delegate"] = bool(spec.can_delegate)
            _write_git_config(worker)
            report["worker_home"] = str(worker)
            report["account_home"] = str(home)
        return report

    @staticmethod
    def _sync_folder(root: Path, gemini: Path, folder: str, plan: sync.SyncPlan, report: dict[str, Any], *,
                     generated: dict[str, bytes | None] | None = None) -> None:
        part = sync.new_report()
        entry = _shared_skill_entry(root) if folder == "config" else None
        if folder == "config":
            data = json.dumps({"entries": [entry]}, indent=2).encode("utf-8") if entry else None
            generated = {**(generated or {}), "skills.json": data}
        sync.sync(root / folder, gemini / folder, plan, part, generated=generated)
        if entry:
            report["shared_skills_root"] = entry["path"]
        if entry and "skills.json" in part["copied"]:
            excluded = set(entry.get("exclude", []))
            report["skill_read_paths"] = [
                str(skill) for skill in Path(entry["path"]).iterdir()
                if skill.name not in excluded and not is_link(skill) and (skill / "SKILL.md").is_file()
            ]
        prefix = f"{folder}/" if folder else ""
        for key, values in part.items():
            report[key] += [value if key in ("conflicts", "warnings") else prefix + value for value in values]

    @staticmethod
    def _sync_user_skills(source: Path, worker: Path, report: dict[str, Any]) -> None:
        from cli_subagents import context

        skills = source / ".agents/skills"
        if is_link(skills) or is_link(skills.parent):
            report["warnings"].append("User .agents/skills is linked; leaving it out of the private worker home.")
            return
        skip = frozenset(("skills", item.name) for item in skills.iterdir()
                         if item.name.startswith(".") or is_link(item) or not context.discoverable_skill(item))
        plan = sync.SyncPlan(folders=("skills",), skip=skip)
        sync.sync(source / ".agents", worker / ".agents", plan, report)
        report.setdefault("skill_read_paths", []).append(str(worker / ".agents/skills"))

    @staticmethod
    def _link_worker_state(gemini: Path, private_gemini: Path) -> None:
        """Keep the account's login, conversations and project state at their existing paths."""
        for relative in ("antigravity-cli", "config/projects", "antigravity"):
            source = gemini / relative
            if not _inside_account_root(source, gemini.parent):
                raise RuntimeError(f"Antigravity account path {source} redirects outside its folder")
            make_private_dir(source)
            if not _link_folder(source, private_gemini / relative):
                raise RuntimeError(f"could not link {source} into the Antigravity worker's folder")
        for name in ("oauth_creds.json", "google_accounts.json", "mcp-oauth-tokens.json"):
            source = gemini / name
            if source.is_file() and _inside_account_root(source, gemini.parent):
                # Modern agy stores its login in antigravity-cli. Retain references to legacy files.
                target = private_gemini / name
                try:
                    target.symlink_to(source)
                except OSError:
                    target.hardlink_to(source)

    def _write_generated(
        self, path: Path, content: str, report: dict[str, Any], same: Any = None, *, root: Path | None = None
    ) -> bool:
        """Write a file this adapter owns in a worker folder; keep one copy of what was there first.

        `same(current_text)` may say that a different text means the same (agy rewrites settings.json).
        """

        relative = "/".join(path.parts[-2:])
        if is_link(path) or is_link(path.parent) or (root is not None and not _inside_account_root(path, root)):
            report["conflicts"].append(f"{relative}: is a link in the account folder, left in place")
            return False
        current = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
        if current == content or (current is not None and same is not None and same(current)):
            return True
        if current is not None:
            backup = path.with_name(path.name + ".before-cli-subagents")
            if not os.path.lexists(backup):
                copy_exclusive(path, backup)
                report["warnings"].append(f"kept the folder's previous {relative} as {backup.name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text(path, content)
        return True

    def _write_hooks(self, root: Path, gemini: Path, report: dict[str, Any]) -> bool:
        """config/hooks.json: the user's hooks plus the review gate. Returns True when the gate is in place."""

        source = root / "config" / "hooks.json"
        user: Any = read_json(source, None) if source.is_file() else {}
        if not isinstance(user, dict):
            report["warnings"].append("config/hooks.json in your setup is not a JSON object; workers don't get your hooks")
            user = {}
        try:
            command = agy_review.hook_command(python_executable())
        except ValueError as exc:
            report["warnings"].append(f"the review gate is off for Antigravity workers: {exc}")
            content, gate = user, False
        else:
            steer = agy_review.hook_command(python_executable(), Path(agy_steer.__file__).resolve())
            content, gate = agy_review.merged_hooks(user, command, steer=steer), True
        written = self._write_generated(
            gemini / "config" / "hooks.json", json.dumps(content, indent=2) + "\n", report, root=gemini.parent
        )
        return gate and written

    def _write_settings(
        self, root: Path, gemini: Path, account: Account, report: dict[str, Any],
        read_folders: Iterable[str] = (),
    ) -> None:
        """antigravity-cli/settings.json: the user's settings with the permission mode the gate relies on.

        `read_folders` (the job's cwd and added folders) also become read_file permissions.allow
        rules there, so agy's builtin .git protection can't abort a headless job whose model reads
        its own worktree's .git file.
        """

        source = root / "antigravity-cli" / "settings.json"
        user: Any = {}
        if source.is_file():
            data = read_json(source, None)
            if not isinstance(data, dict):
                report["warnings"].append("antigravity-cli/settings.json could not be read as JSON; workers don't get your settings")
            elif not account.is_primary and SETTINGS_IDENTITY_KEY in data:
                report["warnings"].append(
                    f"antigravity-cli/settings.json sets {SETTINGS_IDENTITY_KEY}, which can select a login of its own; "
                    "not shared with extra Antigravity accounts"
                )
            else:
                user = data
        wanted = agy_review.gated_settings(user, read_folders)
        content = json.dumps(wanted, indent=2) + "\n"
        self._write_generated(
            gemini / "antigravity-cli" / "settings.json",
            content,
            report,
            same=lambda text: _same_settings(text, wanted),
            root=gemini.parent,
        )

    def _prepare_reviewer_home(self, account: Account, worker: Path, report: dict[str, Any]) -> Path | None:
        """A bare folder the agy reviewer runs from: no MCP servers, no user hooks, only the gate (which
        denies the reviewer every tool). The primary finds its keyring login from any folder; an extra
        account's login file lives in .gemini/antigravity-cli, so that one folder is linked from the
        account folder. Returns None when the reviewer folder cannot be prepared."""

        folder = homes_dir() / "antigravity" / REVIEWER_FOLDER / account.name
        gemini = folder / ".gemini"
        make_private_dir(gemini / "config")
        cli = gemini / "antigravity-cli"
        if account.is_primary:
            make_private_dir(cli)
            if not self._write_generated(
                cli / "settings.json", "{}\n", report, same=lambda text: _same_settings(text, {}), root=folder
            ):
                report["warnings"].append(
                    f"could not write reviewer settings for {account.name}; not using reviewer folder"
                )
                return None
        else:
            target = worker / ".gemini" / "antigravity-cli"
            make_private_dir(target)
            if is_link(cli) and not same_path(link_target(cli) or "", target):
                remove_link(cli)
            if not is_link(cli):
                if os.path.lexists(cli) or not _link_folder(target, cli):
                    report["warnings"].append(
                        f"could not link the login into the reviewer folder for {account.name}"
                    )
                    return None
        try:
            command = agy_review.hook_command(python_executable())
        except ValueError:
            return None
        hooks_ok = self._write_generated(
            gemini / "config" / "hooks.json",
            json.dumps(agy_review.merged_hooks({}, command), indent=2) + "\n",
            report,
            root=folder,
        )
        mcp_ok = self._write_generated(
            gemini / "config" / "mcp_config.json",
            json.dumps({"mcpServers": {}}) + "\n",
            report,
            root=folder,
        )
        if not (hooks_ok and mcp_ok):
            report["warnings"].append(
                f"could not write reviewer hooks/MCP config for {account.name}; not using reviewer folder"
            )
            return None
        return folder

    def _parent_mcp_servers(self, config: RuntimeConfig, spec: JobSpec, report: dict[str, Any]) -> dict[str, Any]:
        """The Claude session's MCP servers in agy's shape, for jobs started from Claude Code."""

        if spec.job_id == PROBE_JOB or not config.share_parent_mcp or not spec.parent or spec.parent.get("host") != "claude":
            return {}
        try:
            from cli_subagents.config import default_primary, load_config

            try:
                primary = load_config().runtime("claude").primary
            except (OSError, ValueError):
                primary = default_primary("claude")
            collected = mcp_translate.collect_servers(primary, spec.cwd)
            servers, warnings = mcp_translate.to_agy(collected.servers)
        except Exception as exc:  # sharing is a convenience: never fail the job over it
            report["warnings"].append(f"could not read the Claude session's MCP servers: {type(exc).__name__}")
            return {}
        report["warnings"] += [*collected.warnings, *warnings]
        return servers

    def _write_mcp_config(
        self, config: RuntimeConfig, root: Path, gemini: Path, spec: JobSpec | None, report: dict[str, Any],
    ) -> bool:
        """Write the folder's config/mcp_config.json: the user's servers, the parent session's, and csa-parent.

        The account folder has only the user's servers. A worker also gets the parent session's
        servers and its own csa-parent channel, and a worker that may start helpers (spec.can_delegate)
        gets the job tools as DELEGATE_SERVER, with its job id and depth. Both entries are written into
        this job's own temporary home only. Returns True when the channel is installed.
        """

        source = root / "config" / "mcp_config.json"
        data: Any = read_json(source, {}) if source.is_file() else {}
        if not isinstance(data, dict):
            report["warnings"].append(
                "config/mcp_config.json in your setup is not a JSON object; workers get no MCP servers from it"
            )
            data = {}
        servers = data.get("mcpServers")
        servers = servers if isinstance(servers, dict) else {}
        shared = {
            name: server
            for name, server in servers.items()
            if name != PARENT_SERVER and not _is_self_server(name, server)
        }
        if spec is not None:
            for name, server in self._parent_mcp_servers(config, spec, report).items():
                if name not in shared and not _is_self_server(name, server) and name != PARENT_SERVER:
                    shared[name] = server  # your own Gemini servers win on a name clash
            shared[PARENT_SERVER] = parent_server(spec.job_id)
            if spec.can_delegate:
                if DELEGATE_SERVER in shared:
                    report["warnings"].append(
                        f"your MCP server '{DELEGATE_SERVER}' is left out of this job: the worker's helper tools use that name"
                    )
                entry = delegate_server(spec.job_id, spec.depth, "antigravity")
                entry["env"].update(_restored_env())
                shared[DELEGATE_SERVER] = entry
        channel = spec is not None
        content = json.dumps({**data, "mcpServers": shared}, indent=2) + "\n"

        destination = gemini / "config" / "mcp_config.json"
        if is_link(destination) or is_link(destination.parent) or not _inside_account_root(destination, gemini.parent):
            report["conflicts"].append("config/mcp_config.json: is a link in the account folder, left in place")
            return False
        current = destination.read_text(encoding="utf-8") if destination.is_file() else None
        if current == content:
            return channel
        marker = gemini / MCP_MARKER
        if current is not None and not marker.exists():
            # First run on a folder that already had its own MCP config: keep a copy.
            backup = destination.with_name("mcp_config.json.before-cli-subagents")
            if not os.path.lexists(backup):
                copy_exclusive(destination, backup)
                report["warnings"].append(f"kept the account's previous config/mcp_config.json as {backup.name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_text(destination, content)
        write_text(marker, "config/mcp_config.json is generated from the primary setup for every job\n")
        return channel

    def fallback_copies(self, account: Account) -> list[str]:
        """Shared entries that fell back to copies, across the account's three synced folders."""

        if account.is_primary:
            return []
        gemini = Path(account.home).expanduser() / ".gemini"
        found: list[str] = []
        for folder in SYNCED_FOLDERS:
            prefix = f"{folder}/" if folder else ""
            found += [prefix + item for item in sync.fallback_copies(gemini / folder if folder else gemini)]
        return found

    # Review gate ----------------------------------------------------------

    def _reviewer_chain(self, config: RuntimeConfig, job: Path, warnings: list[str],
                        reviewer_home: str | None = None) -> list[dict[str, Any]]:
        # An agy reviewer without `account` uses the job's own account and its reviewer folder.
        # The worker runs with a managed HOME and SSH/XDG folders; the other reviewers get the real ones.
        return build_chain(config, job, warnings, own_agy=(self.find_binary(config) or [], reviewer_home),
                           home=str(gemini_root(config).parent), unset_env=[*SSH_ENV, *XDG_ENV])

    @staticmethod
    def _uses_own_agy_reviewer(config: RuntimeConfig) -> bool:
        entries, _defaults = config.review_chain()
        return any(entry.kind == "agy" and entry.account is None for entry in entries)

    def standalone_reviewer_home(self, config: RuntimeConfig, account: Account, warnings: list[str]) -> Path | None:
        """An account's bare reviewer folder, for an agy reviewer outside that account's own jobs
        (another runtime's job, or an `account` named in the reviewer chain).

        None (with a warning) when the account is the primary and its login is a token file in
        the real home: the reviewer can't run from a bare folder then, and the real home has no
        gate to stop it from using tools.
        """

        worker = self.worker_home(config, account)
        if worker is None:
            warnings.append("your primary Antigravity login is a token file in your home folder, so the agy reviewer "
                            "can't run from its own folder")
            return None
        report = sync.new_report()
        with file_lock(state_dir() / "sync" / f"antigravity-{account.name}.lock", timeout=30):
            folder = self._prepare_reviewer_home(account, worker, report)
            if folder is not None:
                self._mirror_login_marker(config, account, folder / ".gemini", report)
        warnings.extend(report["warnings"])
        return folder

    def _review_context(
        self, config: RuntimeConfig, spec: JobSpec, home: Path, sandbox: bool, warnings: list[str], setup: dict[str, Any]
    ) -> Path:
        job = jobs_dir() / spec.job_id
        root = gemini_root(config)
        parent = spec.parent or {}
        read_paths = [str(item) for item in [*(parent.get("instructions") or []), *(parent.get("skills") or []),
                                               *([parent["memory"]] if parent.get("memory") else [])]]
        shared = setup.get("shared_skills_root")
        if shared:
            read_paths = [p for p in read_paths if not same_path(Path(p), Path(shared))]
        read_paths.extend(setup.get("skill_read_paths", []))
        for base in (home / ".gemini", root):
            read_paths += [str(base / relative) for relative in SETUP_READ_PATHS]
        data = {
            "version": 1,
            "job": spec.job_id,
            "task": spec.prompt,
            "access": spec.access,
            "sandbox": sandbox,
            "workspaces": [spec.cwd, *spec.add_dirs],
            "read_paths": read_paths,
            "protected_paths": [str(csa_home())],
            "write_protected_paths": [str(Path(HOST_IMPORT_ROOT).resolve())],
            "agent_home": str(home),
            "user_home": str(root.parent),
            "trusted_mcp_servers": [
                *([PARENT_SERVER] if setup.get("parent_channel") else []),
                *([DELEGATE_SERVER] if setup.get("parent_channel") and setup.get("can_delegate") else []),
            ],
            "reviewers": self._reviewer_chain(config, job, warnings, setup.get("reviewer_home")),
            "review_budget": AGY_REVIEW_BUDGET,
            **messages.review_context(spec.job_id, spec.depth),
            "log": str(job / "review.jsonl"),
            "cache": str(job / "review-cache.json"),
        }
        if setup.get("account_home"):
            data["agent_homes"] = [setup["account_home"]]
        return agy_review.write_context(job / "review-context.json", data)

    # Launch ---------------------------------------------------------------

    def launch(
        self, config: RuntimeConfig, account: Account, spec: JobSpec, prompt: str, setup: dict[str, Any]
    ) -> Launch:
        command = self.find_binary(config)
        if not command:
            raise RuntimeError("agy binary not found; install Antigravity CLI or set [antigravity] binary")
        home = Path(setup["worker_home"]) if setup.get("worker_home") else None
        warnings: list[str] = []
        if spec.read_first and home is None:
            raise ValueError("read_first requires a managed Antigravity home")
        gated_access = spec.access in GATED_ACCESS
        gate = gated_access and setup.get("review_gate") and home is not None
        if gated_access and self.worker_home(config, account) is not None and not gate:
            raise RuntimeError("could not install the Antigravity review gate for this managed account")
        sandbox = config.sandbox and spec.access == "edit"
        if gated_access and not gate:
            warnings.append(
                "this job runs without the review gate, so agy refuses commands, MCP calls and reads outside the "
                "workspace (headless mode can't ask)"
            )
        extra = ""
        if setup.get("parent_channel"):
            extra += WORKER_TOOLS_NOTE
            if setup.get("can_delegate"):
                extra += NEUTRAL_DELEGATE_NOTE.format(server=DELEGATE_SERVER)
        if gate:
            extra += GATE_NOTE
        if sandbox:
            extra += SANDBOX_NOTE
        note = WORKER_NOTE.rstrip("]\n") + extra + "]\n\n" if extra else WORKER_NOTE
        instructions = (home / ".gemini" if home else gemini_root(config)) / "GEMINI.md"
        text = note + parent_note(spec.parent, "antigravity", instructions) + prompt
        if len(text) > MAX_PROMPT_CHARS:
            raise RuntimeError(
                f"prompt is {len(text)} characters; Antigravity takes at most {MAX_PROMPT_CHARS}. "
                "Point to files instead of pasting them."
            )
        mode = MODES.get(spec.access) or (config.edit_permission_mode if config.edit_permission_mode in VALID_MODES else "accept-edits")
        argv = [*command, "--mode", mode, "--output-format", "stream-json"]
        if spec.access == "full":
            argv.append("--dangerously-skip-permissions")
        if sandbox:
            argv.append("--sandbox")
        model = spec.model or config.default_model
        if model:
            argv += ["--model", model]
        if spec.effort and takes_effort(model):
            argv += ["--effort", spec.effort]
        elif spec.effort:
            warnings.append(f"effort '{spec.effort}' left out: agy takes no --effort for model '{model}'")
        for directory in spec.add_dirs:
            argv.append(f"--add-dir={directory}")
        if spec.resume_session:
            argv += ["--conversation", str(spec.resume_session)]
        argv.append(f"--print-timeout={spec.timeout_seconds}s")
        argv.append(f"--print={text}")
        if windows_cmdline_too_long(argv):
            raise RuntimeError(
                f"command line exceeds {MAX_WINDOWS_CMDLINE_UTF16} UTF-16 units (the Windows command line limit); "
                "shorten the prompt or point to files instead of pasting them."
            )
        env = self.worker_env(config, account, home)
        env["CLI_SUBAGENTS_DEPTH"] = str(spec.depth)
        env["CLI_SUBAGENTS_JOB_ID"] = spec.job_id
        env[agy_steer.INBOX_ENV] = str(jobs_dir() / spec.job_id / messages.CHANNEL)
        self._review_log = None
        if gate and home is not None:
            context = self._review_context(config, spec, home, sandbox, warnings, setup)
            env[agy_review.CONTEXT_ENV] = str(context)
            self._review_log = jobs_dir() / spec.job_id / "review.jsonl"
        return Launch(argv=argv, env=env, stdin="", session_id=spec.resume_session, warnings=warnings)

    def interactive(self, config: RuntimeConfig, account: Account, setup: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
        return self.login_command(config, account)

    def new_parser(self) -> AntigravityParser:
        return AntigravityParser(self._review_log)
