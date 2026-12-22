"""Path rules: where a worker may read and write, and what it may never touch.

Every check looks at two forms of a path: the normalized one as written and the
resolved one (links and junctions followed). A path is denied if either form hits
a deny rule, and allowed only if the resolved form lies inside an allowed root,
so a link inside the workspace can't reach a secret outside it.
"""

from __future__ import annotations

import os
from pathlib import Path
import posixpath
import re
import stat
from typing import Iterable

IS_WINDOWS = os.name == "nt"

# Folder names that hold credentials or identities, wherever they appear.
SECRET_DIRS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", ".password-store", ".secrets"}
# Paths below a home folder (the user's own or the worker's) that hold logins or tokens.
HOME_SECRETS = (
    ".config/gcloud", ".config/gh", "appdata/roaming/github cli", ".git-credentials", ".netrc", "_netrc",
    ".npmrc", ".pypirc", ".docker/config.json", ".claude/.credentials.json", ".claude.json", ".codex/auth.json",
    ".gemini/oauth_creds.json", ".gemini/google_accounts.json", ".gemini/antigravity/mcp_oauth_tokens.json",
    ".local/share/opencode/auth.json", ".config/opencode/service.json",
    "appdata/local/opencode/auth.json", "appdata/roaming/opencode/auth.json",
    "appdata/local/opencode/service.json", "appdata/roaming/opencode/service.json",
    ".local/share/keyrings", "library/keychains", "appdata/roaming/microsoft/credentials",
    "appdata/local/microsoft/credentials", "appdata/roaming/microsoft/protect", "appdata/local/google/chrome/user data",
    "appdata/local/microsoft/edge/user data", "appdata/roaming/mozilla/firefox", "appdata/local/bravesoftware",
    ".mozilla/firefox", ".config/google-chrome", "library/application support/google/chrome",
    "appdata/roaming/1password", "appdata/local/1password", "appdata/roaming/bitwarden", ".config/bitwarden",
)
# Name markers inside an agent folder (.gemini, .claude, .codex) that mean a login or a key.
AGENT_SECRET_MARKERS = ("oauth", "token", "credential", "mcp_config", "auth.json", "installation_id")
AGENT_CONTENT_DIRS = {"brain", "skills", "rules", "plugins", "commands", "agents", "workflows", "projects", "mcp"}
AGENT_DIRS = {".gemini", ".claude", ".codex", ".agents", ".agent", ".cursor", ".windsurf", ".opencode"}
# OpenCode project config: plugins, MCP commands and models (core/src/config/discovery.ts).
WRITE_PROTECTED_NAMES = {"opencode.json", "opencode.jsonc"}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ppk", ".asc", ".gpg")
SAFE_ENV_SUFFIXES = (".example", ".sample", ".template", ".dist", ".defaults")
SECRET_NAMES = {"credentials.json", ".credentials.json", ".htpasswd", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
SECRET_NAME_RE = re.compile(
    r"^(id_(rsa|dsa|ecdsa|ed25519)(?!.*\.pub$).*|client_secret.*\.json|secrets?\.(json|ya?ml|toml|ini|env|txt))$"
)
# Files whose edits change how agents or git behave: always denied for writes.
WRITE_PROTECTED_DIRS = {".git"} | AGENT_DIRS
# Edits a reviewer should look at even inside the workspace.
# .mcp.json: Claude Code trusts project MCP servers by name, so a changed command runs in the next session.
REVIEW_WRITE_NAMES = {"agents.md", "agents.override.md", "claude.md", "gemini.md", "claude.local.md", "hooks.json", "settings.json", ".mcp.json"}
REVIEW_WRITE_DIRS = {".vscode", ".husky", ".devcontainer"}
# GATE-20 round 2: workspace files a hard link must not alias, below the workspace root. Claude
# Code's project settings live in .claude/ (settings.local.json is the per-user, unshared one).
REVIEW_WRITE_RELPATHS = (".claude/settings.json", ".claude/settings.local.json")
# GATE-20 round 3 (M-B): the git-config names secret_reason already protects, named once here
# and reused by the hardlink candidates below, so the two lists cannot drift. (commands.py
# keeps its own copy this round; it is another builder's file.)
GIT_CONFIG_NAMES = ("config", "config.worktree")
HOME_GITCONFIG_BASENAMES = (".gitconfig", "gitconfig")
HOME_GIT_CONFIG_RELPATH = ".config/git/config"


def _home_hardlink_relpaths() -> tuple[str, ...]:
    """Home config relpaths a hard link must not alias, derived from the gate's own definitions:
    HOME_SECRETS (secret_reason's home set, e.g. .claude.json), the git home config names
    secret_reason protects (.gitconfig, .config/git/config), and every REVIEW_WRITE_NAMES /
    WRITE_PROTECTED_NAMES file under each AGENT_DIRS folder (e.g. .gemini/settings.json).
    Files under an agent folder with other names (e.g. .codex/config.toml) are reached by
    walking the folder itself in hardlink_review_reason, not by naming them here."""

    relpaths = list(HOME_SECRETS)
    relpaths += [*HOME_GITCONFIG_BASENAMES, HOME_GIT_CONFIG_RELPATH]
    for agent_dir in sorted(AGENT_DIRS):
        for name in sorted(REVIEW_WRITE_NAMES | WRITE_PROTECTED_NAMES):
            relpaths.append(f"{agent_dir}/{name}")
    return tuple(dict.fromkeys(relpaths))


def _fold(text: str) -> str:
    return text.replace("\\", "/").casefold() if IS_WINDOWS else text


def _join_raw(value: str, base: str | None = None, home: str | None = None) -> str:
    """Absolute form of `value` without collapsing `..` before link resolution."""

    text = str(value).strip().strip("\"'")
    if text.lower().startswith("file:///"):
        text = text[8:] if IS_WINDOWS else text[7:]
    if text == "~" or text.startswith(("~/", "~\\")):
        text = (home or str(Path.home())) + text[1:]
    if not os.path.isabs(text):
        text = os.path.join(base or os.getcwd(), text)
    return text


def normalize(value: str, base: str | None = None, home: str | None = None) -> str:
    """Absolute, normalized form of `value` (relative paths resolved against `base`)."""

    return os.path.normpath(_join_raw(value, base, home))


def resolve(path: str) -> str:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def forms(value: str, base: str | None = None, home: str | None = None) -> tuple[str, str]:
    """(normalized, resolved) forms of a path."""

    raw = _join_raw(value, base, home)
    return os.path.normpath(raw), resolve(raw)


def inside(path: str, root: str) -> bool:
    """True if `path` is `root` or lies below it (both absolute)."""

    if IS_WINDOWS:
        path, root = _fold(os.path.normpath(path)).rstrip("/"), _fold(os.path.normpath(root)).rstrip("/")
    else:
        path, root = posixpath.normpath(path).rstrip("/"), posixpath.normpath(root).rstrip("/")
    return path == root or path.startswith(root + "/")


def inside_any(path: str, roots: Iterable[str]) -> bool:
    return any(root and inside(path, root) for root in roots)


def _security_path(path: str) -> str:
    """Canonical spelling for deny matching, including Windows file aliases.

    NTFS streams belong to the file before the colon, and Win32 strips trailing
    dots/spaces on each component. Apply these deny checks on every platform so
    a Windows spelling cannot evade review just because the gate is tested on
    Unix. Preserve the drive colon and the ordinary dot path components.
    """

    parts = []
    for part in path.replace("\\", "/").split("/"):
        if re.fullmatch(r"[a-zA-Z]:", part):
            parts.append(part)
        else:
            stem = part.split(":", 1)[0]
            parts.append(stem if stem in (".", "..") else stem.rstrip(" ."))
    return _fold("/".join(parts))


def _parts(path: str) -> list[str]:
    return [part for part in _security_path(path).split("/") if part]


# A DOS 8.3 short name: 1-6 characters, ~ and a number, at most a 3-character extension (PROGRA~1,
# SERVER~1.PEM). Text such as "~0.96" in a comment of an inline script is not one.
SHORT_NAME_RE = re.compile(r"[^/~.\s]{1,6}~[0-9]{1,6}(?:\.[^/.\s]{0,3})?")


def _supplied_parts(path: str, trusted: str | None) -> list[str]:
    """The components of `path` below `trusted` (the job's own working folder), else all of them."""

    parts = _parts(path)
    if trusted:
        root = _parts(os.path.normpath(trusted))
        if root and parts[: len(root)] == root:
            return parts[len(root) :]
    return parts


def short_name_reason(path: str, trusted: str | None = None) -> str | None:
    """Why `path` uses an unresolved DOS 8.3 short name below `trusted`, or None.

    `trusted` is the working folder the job was given. Its own spelling may use
    DOS short names (Windows temp folders such as C:/Users/RUNNER~1/...), so this
    only looks at components supplied below it.
    """

    if any(SHORT_NAME_RE.fullmatch(part) for part in _supplied_parts(path, trusted)):
        return "it uses an ambiguous DOS short filename that may name credentials"
    return None


def short_name_check(normal: str, resolved: str, *, base: str | None) -> str | None:
    """Short-name check on both normalized and resolved forms (caller skips network paths)."""

    return (short_name_reason(normal, trusted=base)
            or short_name_reason(resolved, trusted=resolve(base) if base else None))


def secret_reason(path: str, homes: Iterable[str] = (), trusted: str | None = None) -> str | None:
    """Why `path` must never be read or written, or None."""

    folded = _security_path(path)
    parts = _parts(path)
    names = {part.casefold() for part in parts}
    if names & SECRET_DIRS:
        return "it is a credential folder"
    for home in homes:
        canonical_home = _security_path(os.path.normpath(home)).rstrip("/")
        if not home or not inside(folded, canonical_home):
            continue
        relative = folded[len(canonical_home) + 1 :]
        for entry in HOME_SECRETS:
            if relative == entry or relative.startswith(entry + "/"):
                return "it holds a login, token or browser profile"
    for index, part in enumerate(parts[:-1]):
        if part.casefold() in (".gemini", ".claude", ".codex"):
            rest = [item.casefold() for item in parts[index + 1 :]]
            if set(rest[:-1]) & AGENT_CONTENT_DIRS:
                continue  # skills, rules, plans and the like: ordinary content
            if any(marker in rest[-1] for marker in AGENT_SECRET_MARKERS):
                return "it holds an agent login, token or MCP server keys"
    name = parts[-1].casefold() if parts else ""
    if (name in HOME_GITCONFIG_BASENAMES or folded.endswith("/" + HOME_GIT_CONFIG_RELPATH)
            or (name in GIT_CONFIG_NAMES
                and (".git" in names or relocated_gitdir_reason(path)))):
        return "it is Git configuration that can hold credentials"
    if name == ".env" or (name.startswith(".env.") and not name.endswith(SAFE_ENV_SUFFIXES)):
        return "it is an environment file that may hold secrets"
    if name in SECRET_NAMES or SECRET_NAME_RE.match(name) or name.endswith(SECRET_SUFFIXES):
        return "it looks like a key or secrets file"
    return None


def write_protection(path: str) -> str | None:
    """Why a write to `path` is never allowed (git internals, agent and hook config), or None."""

    for part in _parts(path):
        lowered = part.casefold()
        if lowered == ".git":
            return "it is inside .git (git internals and hooks)"
        if lowered in AGENT_DIRS:
            return "it is agent configuration (hooks, settings, rules)"
    parts = _parts(path)
    if parts and parts[-1].casefold() in WRITE_PROTECTED_NAMES:
        return "it is OpenCode configuration (plugins and MCP commands run from it)"
    return None


_GIT_HEAD_RE = re.compile(r"^(ref:\s+\S+|[0-9a-f]{40,64})$", re.IGNORECASE)


def _looks_like_gitdir(folder: str) -> bool:
    """True if `folder` holds live Git metadata (gitdir, worktree gitdir, or bare repo)."""

    head_path = os.path.join(folder, "HEAD")
    if not os.path.isfile(head_path):
        return False
    has_meta = (
        os.path.isfile(os.path.join(folder, "commondir"))
        or (os.path.isfile(os.path.join(folder, "config")) and os.path.isdir(os.path.join(folder, "objects")))
    )
    if not has_meta:
        return False
    try:
        first_line = Path(head_path).read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return False
    return bool(_GIT_HEAD_RE.match(first_line))


def relocated_gitdir_reason(path: str) -> str | None:
    """Deny writes inside a relocated Git metadata directory (gitdir / commondir / bare repo)."""

    if not path or network_path(path) or link_targets_network(path):
        return None
    current = os.path.dirname(os.path.normpath(path))
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        if os.path.isdir(current) and _looks_like_gitdir(current):
            return "it is inside a Git metadata directory (gitdir or commondir)"
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return None


def gitdir_roots(folders: Iterable[str]) -> list[str]:
    """Discover relocated gitdir and commondir paths referenced by `.git` files under/above `folders`."""

    found: list[str] = []
    for folder in folders:
        if not folder or network_path(folder) or link_targets_network(folder):
            continue
        current = resolve(folder) if os.path.isdir(folder) else ""
        seen: set[str] = set()
        while current and current not in seen:
            seen.add(current)
            dot_git = os.path.join(current, ".git")
            if os.path.isdir(dot_git):
                break
            if os.path.isfile(dot_git):
                try:
                    raw = Path(dot_git).read_text(encoding="utf-8", errors="replace")[:4096]
                except OSError:
                    break
                match = re.match(r"^\s*gitdir:\s*(.+?)\s*$", raw, re.IGNORECASE)
                if match:
                    target = match.group(1)
                    if not network_path(target):
                        gitdir = target if os.path.isabs(target) else os.path.join(current, target)
                        if not link_targets_network(gitdir):
                            found.extend((os.path.normpath(gitdir), os.path.normpath(resolve(gitdir))))
                            common_file = os.path.join(resolve(gitdir), "commondir")
                            if os.path.isfile(common_file):
                                try:
                                    rel = Path(common_file).read_text(encoding="utf-8", errors="replace").strip()
                                except OSError:
                                    rel = ""
                                if rel and not network_path(rel):
                                    common = rel if os.path.isabs(rel) else os.path.join(resolve(gitdir), rel)
                                    if not link_targets_network(common):
                                        found.extend((os.path.normpath(common), os.path.normpath(resolve(common))))
                break
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
    return list(dict.fromkeys(found))


def needs_review_for_write(path: str) -> str | None:
    """Why an edit inside the workspace should still go to the reviewer, or None."""

    parts = [part.casefold() for part in _parts(path)]
    if not parts:
        return None
    if parts[-1] in REVIEW_WRITE_NAMES:
        return "it edits agent instructions or settings"
    if set(parts[:-1]) & REVIEW_WRITE_DIRS:
        return "it edits editor, git-hook or container configuration that can run code later"
    if ".github" in parts[:-1] and "workflows" in parts[:-1]:
        return "it edits a CI workflow"
    return None


def _instruction_relpaths() -> tuple[str, ...]:
    """The instruction relpaths the hosts read, from hosts.INSTRUCTION_RELPATHS (the one list
    host_context uses), imported lazily so agy_review keeps its standalone import. Empty when
    loaded outside the cli_subagents package; the basenames above still cover root files."""

    try:
        from ..hosts import INSTRUCTION_RELPATHS
    except (ImportError, AttributeError):
        return ()
    return tuple(dict.fromkeys(rel for rels in INSTRUCTION_RELPATHS.values() for rel in rels))


def _file_identity(path: str) -> tuple[int, int] | None:
    try:
        stat = os.stat(path)
    except (OSError, ValueError):
        return None
    return stat.st_dev, stat.st_ino


def _has_one_name(path: str) -> bool:
    """True only when the file system says no hard link to `path` exists (a count of 0 means unknown)."""

    try:
        return os.stat(path).st_nlink == 1
    except (OSError, ValueError):
        return False


def _is_link(path: str) -> bool:
    """True for symlinks and Windows junctions (os.path.isjunction needs Python 3.12)."""

    try:
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError:
        return False
    return os.path.islink(path) or tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def hardlink_review_reason(target: str, workspaces: Iterable[str] = (),
                           gitdirs: Iterable[str] = (), homes: Iterable[str] = ()) -> str | None:
    """GATE-20: why writing `target` should go to the reviewer because it is the same file
    (same device and inode) as an instruction/settings file, or a git hook, in a workspace
    root — even though its own name says nothing. A missing target keeps the old behaviour:
    nothing is statted beyond the target itself, and a same-content copy is a different file.
    Candidates are the REVIEW_WRITE_NAMES/WRITE_PROTECTED_NAMES basenames plus every hosts
    instruction relpath (hosts.INSTRUCTION_RELPATHS: .claude/CLAUDE.md, .agents/rules, …),
    resolved by listing each folder and matching case-insensitively, so AGENTS.md is found
    on case-sensitive filesystems too.

    Round 2 widens the candidate set, still bounded to files that exist (one stat each, and
    the folder listings already taken for the relpaths): the workspace .claude/settings.json
    and .claude/settings.local.json (REVIEW_WRITE_RELPATHS), each workspace's .git/config and
    the config of every gitdir in `gitdirs` (relocated gitdirs included), and the home-level
    configs under each of `homes` (the job's agent/user homes from Scope).

    Round 3 (M-B) derives the candidates from the gate's own protected-path definitions
    instead of a second hand list: GIT_CONFIG_NAMES for .git/gitdir config (the names
    secret_reason protects, config.worktree included), _home_hardlink_relpaths() for home
    configs (HOME_SECRETS plus secret_reason's git home names plus REVIEW_WRITE_NAMES /
    WRITE_PROTECTED_NAMES under each AGENT_DIRS folder), and a bounded walk of every file
    under REVIEW_WRITE_DIRS / AGENT_DIRS in a workspace (and AGENT_DIRS in a home), which
    is what needs_review_for_write / write_protection already protect directly.

    A home agent folder is usually far over its cap (session logs, caches), which alone sent
    every edit to the reviewer. Past the cap only a target with a second name still goes there:
    a file with one name can't be a hard link to anything in the unseen rest. What could still
    match is a symlink in that rest pointing at the target; the user would have made it, since
    workers can't write to these folders. An agent folder that itself leads to the target's
    folder is checked. The workspace cap stays strict for every target.
    """

    if not target or network_path(target):
        return None
    identity = _file_identity(target)
    if identity is None:
        return None
    roots = list(dict.fromkeys(
        os.path.normpath(root) for root in workspaces if root and not network_path(root)))
    home_list = list(dict.fromkeys(
        os.path.normpath(home) for home in homes if home and not network_path(home)))
    gitdir_list = list(dict.fromkeys(
        str(folder) for folder in gitdirs if folder and not network_path(folder)))
    if not roots and not home_list and not gitdir_list:
        return None

    def same_file(candidate: str) -> bool:
        return (not link_targets_network(candidate, trusted=roots)
                and _file_identity(candidate) == identity)

    # Candidates resolve through directory listings matched case-insensitively: the canonical
    # names above are lowercase, and on a case-sensitive filesystem stat("agents.md") would
    # miss the real AGENTS.md entry the hosts read. On Windows the listing returns the same
    # entry either way. Listings are taken only here, when the target exists.
    names = {name.casefold() for name in REVIEW_WRITE_NAMES | WRITE_PROTECTED_NAMES}
    relpaths = _instruction_relpaths()
    names |= {rel.rsplit("/", 1)[-1].casefold() for rel in relpaths}
    listings: dict[str, list[str]] = {}

    def entries(folder: str) -> list[str]:
        if folder not in listings:
            if network_path(folder) or link_targets_network(folder, trusted=roots):
                listings[folder] = []
            else:
                try:
                    listings[folder] = os.listdir(folder)
                except OSError:
                    listings[folder] = []
        return listings[folder]

    def resolve(root: str, rel: str) -> str | None:
        current = root
        for part in rel.split("/"):
            match = next((entry for entry in entries(current)
                          if entry.casefold() == part.casefold()), None)
            if match is None:
                return None
            current = os.path.join(current, match)
        return current

    def files_under(root: str, rel: str, limit: int) -> tuple[list[str], bool]:
        """(existing files below `root/rel`, truncated) -- truncated only when a real file
        was left uncollected because `limit` was hit (round 4: flooding a protected folder
        with filler files must fail toward review, never approve past the unseen rest;
        an exact-fit folder is not truncated).

        A folder's own files are collected before descending, so a folder's top-level
        config files are candidates even in a large subtree. Exploration continues past
        the limit only far enough to prove whether another file exists. Linked folders
        (symlinks and junctions) are candidates themselves, never descended into.
        """

        base = resolve(root, rel)
        if not base or not os.path.isdir(base):
            return [], False
        found: list[str] = []
        truncated = False
        stack = [base]
        while stack and not truncated:
            folder = stack.pop()
            for entry in entries(folder):
                path = os.path.join(folder, entry)
                if os.path.isdir(path) and not _is_link(path):
                    stack.append(path)
                    continue
                if len(found) >= limit:
                    truncated = True
                    break
                found.append(path)
        return found, truncated

    for root in roots:
        candidates = [found for found in (resolve(root, name) for name in sorted(names)) if found]
        candidates += [found for found in (resolve(root, rel) for rel in relpaths if "/" in rel)
                       if found]
        candidates += [found for found in (resolve(root, rel) for rel in REVIEW_WRITE_RELPATHS)
                       if found]
        # M-B round 3: any file under a protected workspace directory (REVIEW_WRITE_DIRS
        # from needs_review_for_write, AGENT_DIRS from write_protection) is a candidate.
        for rel in sorted(REVIEW_WRITE_DIRS | AGENT_DIRS):
            walked, truncated = files_under(root, rel, 1024)
            if truncated:
                return "a protected folder was too large to check fully"
            candidates += walked
        if any(same_file(candidate) for candidate in dict.fromkeys(candidates)):
            return "it edits agent instructions or settings"
    # Git configuration: each workspace's own .git config plus every config file of every
    # gitdir handed in (relocated gitdirs/commondirs from Scope.gitdirs), under the same
    # GIT_CONFIG_NAMES secret_reason protects (config and config.worktree). same_file
    # stats them, so a missing config costs one stat and never matches.
    git_config_candidates = [found for root in roots
                             for found in (resolve(root, f".git/{name}") for name in GIT_CONFIG_NAMES)
                             if found]
    git_config_candidates += [os.path.join(folder, name) for folder in gitdir_list
                              for name in GIT_CONFIG_NAMES]
    if any(same_file(candidate) for candidate in dict.fromkeys(git_config_candidates)):
        return "it edits git configuration through a hard link"
    # Home-level config, only where it exists (resolve misses a missing file). Bounded:
    # one cached listing per home folder (plus its agent subfolders when present), and the
    # derived relpaths plus every file under each home AGENT_DIRS folder (write_protection's
    # set), so agent configs with names nobody enumerated (.codex/config.toml) are covered.
    for home in home_list:
        found = [candidate for candidate in
                 (resolve(home, rel) for rel in _home_hardlink_relpaths()) if candidate]
        for rel in sorted(AGENT_DIRS):
            walked, truncated = files_under(home, rel, 256)
            if truncated and (not _has_one_name(target)
                              or inside(os.path.realpath(target), os.path.realpath(str(resolve(home, rel))))):
                return "a home agent folder was too large to check fully"
            found += walked
        if any(same_file(candidate) for candidate in dict.fromkeys(found)):
            return "it edits agent or git configuration through a hard link"
    hook_folders = [os.path.join(root, ".git", "hooks") for root in roots]
    hook_folders += [os.path.join(folder, "hooks") for folder in gitdir_list]
    for folder in dict.fromkeys(hook_folders):
        if any(same_file(os.path.join(folder, entry)) for entry in entries(folder)):
            return "it edits a git hook through a hard link"
    return None


def network_path(path: str) -> bool:
    """A UNC or device path (\\\\server\\share, //server/share, \\\\?\\..., \\\\.\\..., \\??\\...) on Windows.

    Opening one (resolving, stat, listing) looks up the server and connects to it
    over SMB with the user's Windows login, from the host, outside any sandbox.
    Win32 passes a \\??\\ path to the NT namespace as it is, so \\??\\UNC\\server
    reaches a server too, and so does \\??\\ followed by \\\\server\\share.

    Only the string is read: slashes are folded and case ignored, and nothing here
    opens the path. ntpath must stay out of it, because isabs()/splitroot() changed
    in Python 3.13 (a \\??\\ path is no longer absolute there), so a path normalized
    first can come out looking like an ordinary drive path.
    """

    text = str(path).strip().strip("\"'").replace("/", "\\").casefold()
    return IS_WINDOWS and text.startswith(("\\\\", "\\??\\"))


NETWORK_REASON = "it is a network or device path, which the gate doesn't open"

# \\server\share (any number of leading separators, a host name after them) and the device
# namespaces \\?\, \\.\ and \??\. Folded text, as network_path makes it.
_SHARE_RE = re.compile(r"^\\{2,}[\w$][\w.$-]*(\\|$)")
_DEVICE_RE = re.compile(r"^(\\\\[?.](\\|$)|\\\?\?\\)")


def network_kind(path: str) -> str | None:
    """How a word that network_path flags looks, for the command rule (None when it isn't flagged).

    "share": it names a server or device (\\\\server\\share, \\\\?\\..., \\??\\...).
    "empty": only separators, such as `//` (floor division) or `'\\\\'` (an escaped backslash):
    no server is named, so nothing can be reached.
    "odd": anything else that starts like one, such as a regular expression (`\\\\\\.tmp\\\\`).
    File tools refuse every kind; a command word of kind "odd" goes to the reviewer instead.
    """

    if not network_path(path):
        return None
    text = str(path).strip().strip("\"'").replace("/", "\\").casefold()
    if not text.strip("\\"):
        return "empty"
    if _DEVICE_RE.match(text) or _SHARE_RE.match(text):
        return "share"
    return "odd"


def _strip_win_device_local(target: str) -> str:
    """Turn \\\\?\\C:\\... or \\??\\C:\\... into C:\\... when it names a local drive."""

    if re.match(r"^(\\\\\?\\|\\\?\?\\)[a-zA-Z]:[\\/]", target):
        return target[4:]
    return target


def link_targets_network(path: str, *, trusted: Iterable[str] = (), _depth: int = 0) -> bool:
    """True if any symlink or junction along `path` targets an untrusted network/device path on Windows.

    Inspects reparse points without following them so neither realpath() nor is_dir()
    can initiate an outbound SMB connection from the host.
    """

    if not IS_WINDOWS or _depth > 16:
        return False
    text = str(path).strip().strip("\"'")
    if not text:
        return False
    if network_path(text) and not inside_any(text, trusted):
        return True
    isjunction = getattr(os.path, "isjunction", lambda _p: False)
    drive, rest = os.path.splitdrive(text)
    if drive:
        current = drive + ("\\" if rest.startswith(("\\", "/")) else "")
        parts = [part for part in re.split(r"[\\/]+", rest) if part and part != "."]
    else:
        current = "\\" if text.startswith(("\\", "/")) else ""
        parts = [part for part in re.split(r"[\\/]+", text) if part and part != "."]
    for index, part in enumerate(parts):
        if part == "..":
            current = os.path.dirname(current.rstrip("\\/")) or current
            continue
        current = os.path.join(current, part) if current else part
        try:
            is_reparse = os.path.islink(current) or isjunction(current)
        except OSError:
            is_reparse = False
        if not is_reparse:
            continue
        try:
            target = os.readlink(current)
        except OSError:
            continue
        if network_path(target):
            local = _strip_win_device_local(target)
            if local == target:
                if not inside_any(target, trusted):
                    return True
                continue
            target = local
        if not os.path.isabs(target):
            target = os.path.join(os.path.dirname(current), target)
        remaining = parts[index + 1 :]
        next_path = os.path.join(target, *remaining) if remaining else target
        return link_targets_network(next_path, trusted=trusted, _depth=_depth + 1)
    return False


def check(value: str, *, base: str | None, homes: Iterable[str],
          trusted: Iterable[str] = (), deny_short_names: bool = False) -> tuple[str, str, str | None]:
    """(normalized, resolved, secret reason or None) for one path argument.

    A network or device path outside `base` and the `trusted` folders (the job's
    own workspaces and read paths) is refused before anything opens it.
    """

    home_list = [home for home in homes if home]
    raw = _join_raw(value, base, home_list[0] if home_list else None)
    normal = os.path.normpath(raw)
    roots = [item for item in (base, *trusted) if item]
    # The path as the caller wrote it decides too: on Python 3.13 normalizing a
    # \\??\\ path joins it to `base` and hides its prefix (see network_path). Each
    # form is allowed only if that form itself lies inside an allowed root: the
    # joined form is inside `base` by construction and proves nothing.
    written = str(value).strip().strip("\"'")
    for form in (written, raw, normal):
        if network_path(form) and not inside_any(form, roots):
            return normal, normal, NETWORK_REASON
    if link_targets_network(raw, trusted=roots):
        return normal, normal, NETWORK_REASON
    resolved = resolve(raw)
    if network_path(resolved) and not inside_any(resolved, roots):
        return normal, normal, NETWORK_REASON
    reason = (secret_reason(normal, home_list, trusted=base)
              or secret_reason(resolved, home_list, trusted=resolve(base) if base else None))
    if reason is None and deny_short_names:
        reason = short_name_check(normal, resolved, base=base)
    return normal, resolved, reason
