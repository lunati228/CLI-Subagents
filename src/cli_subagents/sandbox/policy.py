"""Backend-neutral filesystem policy construction and path validation.

The policy grants workspaces, protects code-running settings and denies secrets.
Backend-specific schema and enforcement details live in backends/.
"""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Iterable

from cli_subagents.fsutil import find_program
from cli_subagents.sandbox.model import Policy, PolicyError

# Inside writable workspaces these stay read-only when they exist and can't be
# created when they don't: git internals, agent and editor settings, hooks.
# All of them run code later, outside the sandbox (the next git command, agent
# session or editor start). Mirrors the review gate's write-protected names.
PROTECTED_NAMES = (
    ".git", ".agents", ".agent", ".claude", ".codex", ".cursor", ".gemini", ".opencode", ".windsurf",
    ".devcontainer", ".husky", ".vscode", "opencode.json", "opencode.jsonc",
    # Claude Code remembers approved project MCP servers by name, so a changed
    # command would run in the owner's next session.
    ".mcp.json",
)
# Public CA bundles that HTTP clients read at run time (certifi and pip's copy of
# it, botocore, conda's OpenSSL). Their .pem suffix would otherwise deny them as
# keys, and HTTPS in an approved command would fail without them.
PUBLIC_CA_BUNDLES = {"cacert.pem"}
# Credential folders in the home folder: denied, so their file names stay
# hidden even with enumerate-only access to the drive.
HIDDEN_HOME_DIRS = (".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".password-store")
# Tool and SDK variables whose folders a worker's commands need to read; the
# list follows MXC's own available_tools_policy (src/mxc-sdk/src/policy.rs, MIT).
TOOL_VARIABLES = (
    ("PYTHONPATH", True), ("PYTHONHOME", False), ("VCINSTALLDIR", False), ("VSINSTALLDIR", False),
    ("PSModulePath", True), ("VCPKG_ROOT", False), ("GOPATH", False), ("GOROOT", False), ("CARGO_HOME", False),
    ("RUSTUP_HOME", False), ("JAVA_HOME", False), ("NVM_HOME", False), ("NVM_SYMLINK", False),
    ("NODE_PATH", True), ("DOTNET_ROOT", False), ("CONDA_PREFIX", False), ("VIRTUAL_ENV", False),
    ("PYENV_ROOT", False), ("NUGET_PACKAGES", False),
)
# Default per-user tool folders that hold no credentials.
HOME_TOOL_DIRS = (".rustup", "go", ".nuget/packages")
def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _inside(path: str, root: str) -> bool:
    path, root = _key(path), _key(root)
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def _real(path: str | Path) -> str:
    """Absolute final path: MXC applies grants to the resolved path, not to links."""

    try:
        return str(Path(path).expanduser().resolve())
    except (OSError, RuntimeError):
        return os.path.abspath(os.path.expanduser(str(path)))


def _unique(paths: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for path in paths:
        key = _key(path)
        if key not in seen:
            seen.add(key)
            result.append(path)
    return result


def _is_root(path: str) -> bool:
    candidate = Path(path)
    return candidate == Path(candidate.anchor) or candidate.parent == candidate


def _configured_account_roots(containers: set[str]) -> list[Path]:
    """Effective private folders for configured primary and additional accounts (including disabled)."""

    from cli_subagents.config import config_path, load_config

    path = config_path()
    if not path.is_file():
        return []
    try:
        config = load_config(path)
    except Exception:
        return []
    roots: list[Path] = []
    for name, runtime in config.runtimes.items():
        candidates = [runtime.primary, *(account.home for account in runtime.accounts)]
        for folder in candidates:
            real = _real(folder)
            if _is_root(real) or _key(real) in containers:
                continue
            if name == "antigravity":
                roots.append(Path(real))
                roots.append(Path(real) / ".gemini")
            elif name == "opencode":
                roots.append(Path(real))
            else:
                roots.append(Path(real))
    return roots


def private_roots() -> list[str]:
    """Folders a worker may never write in: csa's home, agent homes and credential folders."""

    from cli_subagents.config import home as csa_home

    user = Path.home()
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or user / ".config")
    xdg_data = Path(os.environ.get("XDG_DATA_HOME") or user / ".local" / "share")
    roots = [csa_home(), user / ".claude", user / ".codex", user / ".gemini", xdg_config / "opencode",
             xdg_data / "opencode", *(user / name for name in HIDDEN_HOME_DIRS)]
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        value = os.environ.get(name)
        if value:
            roots.append(Path(value))
    containers = {_key(root) for root in container_roots()}
    roots.extend(_configured_account_roots(containers))
    return _unique(_real(root) for root in roots)


def container_roots() -> list[str]:
    """Folders that hold many apps' settings: never writable as a whole (their subfolders may be projects)."""

    user = Path.home()
    roots = [user, user / ".config", user / ".local", user / ".local" / "share", user / ".cache"]
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA"):
        value = os.environ.get(name)
        if value:
            roots.append(Path(value))
    if os.name == "nt":
        roots += [user / "AppData", user / "AppData" / "Local", user / "AppData" / "Roaming"]
    return _unique(_real(root) for root in roots)


def directory_identity(path: str) -> str:
    """Stable volume+index identity of a plain directory, rejecting links and reparse points."""

    try:
        st = os.lstat(path)
    except OSError as exc:
        raise PolicyError(f"approved workspace {path} is no longer accessible: {exc}") from exc
    if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or Path(path).is_symlink():
        raise PolicyError(f"approved workspace {path} became a link or junction")
    if not stat.S_ISDIR(st.st_mode):
        raise PolicyError(f"approved workspace {path} is no longer a directory")
    return f"{st.st_dev}:{st.st_ino}" if st.st_ino else ""


def workspace_identities(roots: Iterable[str]) -> dict[str, str]:
    """Capture canonical directory identities for existing approved workspace roots."""

    result: dict[str, str] = {}
    for root in _unique(roots):
        if os.path.lexists(root):
            identity = directory_identity(root)
            if identity:
                result[root] = identity
    return result


def verify_workspaces(workspaces: list[str], workspace_ids: dict[str, str] | None = None) -> list[str]:
    """Confirm stored workspace roots still point to the same canonical directories."""

    expected_by_key = {_key(k): v for k, v in (workspace_ids or {}).items() if v}
    verified: list[str] = []
    for root in _unique(workspaces):
        if os.path.lexists(root):
            current_id = directory_identity(root)
            real = _real(root)
            if _key(real) != _key(root):
                raise PolicyError(f"approved workspace {root} changed canonical path to {real}")
            expected = expected_by_key.get(_key(root))
            if expected and current_id and current_id != expected:
                raise PolicyError(f"approved workspace {root} changed directory identity")
        elif _key(root) in expected_by_key:
            raise PolicyError(f"approved workspace {root} no longer exists")
        verified.append(check_workspace(root))
    return verified


def check_workspace(path: str) -> str:
    """The resolved workspace, or PolicyError when making it writable would expose settings or the profile."""

    supplied = os.path.abspath(os.path.expanduser(path))
    real = _real(path)
    if _is_root(real):
        raise PolicyError(f"the sandbox won't make a drive root writable ({real}); use a project folder")
    protected = {_key(name) for name in PROTECTED_NAMES}
    for candidate in (supplied, real):
        for part in Path(candidate).parts:
            if _key(part) in protected:
                raise PolicyError(f"the sandbox won't make {real} writable: it is equal to or inside "
                                  f"protected metadata directory {part}")
    for root in [*container_roots(), *private_roots()]:
        if _inside(root, real):
            raise PolicyError(f"the sandbox won't make {real} writable: it contains {root} (your profile, "
                              "app or agent settings, or csa's own files); use a project folder")
    for root in private_roots():
        if _inside(real, root):
            raise PolicyError(f"the sandbox won't make {real} writable: it is inside {root}, which holds agent "
                              "settings, credentials or csa's own files")
    return real


def protections(workspace: str) -> tuple[list[str], list[str]]:
    """(read-only, denied) paths that keep a workspace's code-running config out of the worker's reach."""

    readonly, denied = [], []
    for name in PROTECTED_NAMES:
        target = Path(workspace) / name
        if os.path.lexists(target):
            readonly.append(str(target))
        else:
            denied.append(str(target))
    git = Path(workspace) / ".git"
    if git.is_file():
        readonly += git_dirs_of_worktree(git, workspace=workspace)
    return readonly, denied


def _safe_git_dir_candidate(raw: str, base: Path) -> str | None:
    """Resolve a local git metadata target, refusing network paths, drive roots and private roots."""

    from cli_subagents.agy_review.paths import network_path

    if not raw or "\0" in raw or network_path(raw):
        return None
    candidate = Path(raw) if Path(raw).is_absolute() else base / raw
    if network_path(str(candidate)):
        return None
    real = _real(candidate)
    if _is_root(real):
        return None
    for root in [*container_roots(), *private_roots()]:
        if _inside(root, real):
            return None
    for root in private_roots():
        if _inside(real, root):
            return None
    try:
        if not Path(real).is_dir():
            return None
    except OSError:
        return None
    return real


def _verified_external_gitdir(marker: Path, gitdir: Path) -> bool:
    """True when `gitdir` proves it belongs to `marker` as a Git worktree or submodule."""

    from cli_subagents.agy_review.paths import network_path

    marker_real = _real(marker)
    back = gitdir / "gitdir"
    try:
        if back.is_file() and not back.is_symlink():
            pointer = back.read_text(encoding="utf-8", errors="replace").strip()
            if pointer and "\0" not in pointer and not network_path(pointer):
                resolved = Path(pointer) if Path(pointer).is_absolute() else gitdir / pointer
                if not network_path(str(resolved)) and _key(_real(resolved)) == _key(marker_real):
                    return True
    except OSError:
        pass
    # Submodule gitdir under `<super>/.git/modules/...`: require HEAD and a worktree
    # entry (or enclosing superproject) pointing back to `marker.parent`.
    parts = [_key(part) for part in gitdir.parts]
    try:
        dotgit_index = len(parts) - 1 - parts[::-1].index(".git")
    except ValueError:
        dotgit_index = -1
    if (dotgit_index >= 0 and dotgit_index + 1 < len(parts) and parts[dotgit_index + 1] == "modules"
            and (gitdir / "HEAD").is_file()):
        super_root = _real(Path(*gitdir.parts[:dotgit_index]))
        if _inside(marker_real, super_root):
            return True
    return False


def git_dirs_of_worktree(marker: Path, *, workspace: str | None = None) -> list[str]:
    """For a `.git` file (worktree or submodule): its verified git dir and shared common dir, read-only."""

    from cli_subagents.agy_review.paths import network_path

    try:
        if marker.is_symlink() or not marker.is_file():
            return []
        text = marker.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    line = next((item for item in text.splitlines() if item.lower().startswith("gitdir:")), "")
    target = line.split(":", 1)[1].strip() if line else ""
    gitdir_real = _safe_git_dir_candidate(target, marker.parent)
    if gitdir_real is None:
        return []
    workspace_real = _real(workspace) if workspace else None
    gitdir_path = Path(gitdir_real)
    in_workspace = workspace_real is not None and _inside(gitdir_real, workspace_real)
    if not in_workspace and not _verified_external_gitdir(marker, gitdir_path):
        return []
    found = [gitdir_real]
    common_file = gitdir_path / "commondir"
    try:
        if common_file.is_file() and not common_file.is_symlink():
            common = common_file.read_text(encoding="utf-8", errors="replace").strip()
            if common and "\0" not in common and not network_path(common):
                common_real = _safe_git_dir_candidate(common, gitdir_path)
                if common_real is not None:
                    common_in_workspace = workspace_real is not None and _inside(common_real, workspace_real)
                    if common_in_workspace or (
                        _inside(gitdir_real, common_real) and _key(common_real) != _key(gitdir_real)
                        and (Path(common_real) / "HEAD").is_file()
                    ):
                        found.append(common_real)
    except OSError:
        pass
    return _unique(found)


def enclosing_git_dir(cwd: str) -> list[str]:
    """When the job runs in a subfolder of a repository, that repository's git dir (read-only)."""

    start = Path(cwd)
    # SBX-20: the root itself is the nearest candidate (its own checkout);
    # stop at the first .git found, so a nested independent checkout never
    # falls back to an outer repository's git dir.
    for folder in (start, *start.parents):
        marker = folder / ".git"
        if marker.is_dir():
            return [_real(marker)]
        if marker.is_file():
            return [_real(marker), *git_dirs_of_worktree(marker)]
    return []


def toolchain_dirs(env: dict[str, str]) -> list[str]:
    """Read-only folders for the tools a worker runs: PATH, tool variables and per-user tool folders.

    Never a drive root, the home folder or one of its ancestors, the Windows
    folder (readable anyway), or a folder that holds credentials or agent settings.
    """

    def lookup(name: str) -> str | None:
        for key, value in env.items():
            if key.upper() == name.upper():
                return value
        return None

    candidates: list[str] = []
    for item in (lookup("PATH") or "").split(os.pathsep):
        if item.strip():
            candidates.append(item.strip().strip('"'))
    for name, is_list in TOOL_VARIABLES:
        value = lookup(name)
        if value:
            candidates += [part for part in value.split(os.pathsep) if part.strip()] if is_list else [value.strip()]
    user = Path.home()
    candidates += [str(user / relative) for relative in HOME_TOOL_DIRS]
    if os.name == "nt":
        appdata = lookup("APPDATA")
        if appdata:
            candidates.append(str(Path(appdata) / "Python"))
        local = lookup("LOCALAPPDATA")
        if local:
            programs = Path(local) / "Programs"
            try:
                candidates += [str(entry) for entry in programs.iterdir() if entry.is_dir()]
            except OSError:
                pass
    windows = os.environ.get("SystemRoot") or os.environ.get("windir")
    private, containers = private_roots(), container_roots()
    result = []
    for candidate in candidates:
        real = _real(os.path.expandvars(candidate))
        try:
            is_directory = Path(real).is_dir()
        except OSError:
            continue  # inherited tool paths can belong to another user or OS
        if not is_directory or _is_root(real):
            continue
        if windows and _inside(real, _real(windows)):
            continue
        if any(_inside(root, real) for root in [*containers, *private]):
            continue  # the home folder, AppData or an agent home itself, or one of their ancestors
        if any(_inside(real, root) for root in private):
            continue  # inside an agent home, a credentials folder or csa's home
        result.append(real)
    return _unique(result)


def python_dirs() -> list[str]:
    """The interpreter and standard library commands may use inside the sandbox."""

    import sys

    folders = [sys.prefix, sys.base_prefix, sys.exec_prefix, str(Path(sys.executable).parent)]
    return _unique(_real(folder) for folder in folders if folder)


def package_dir() -> str:
    """The folder that holds the cli_subagents package (site-packages, or src/ of a checkout)."""

    import cli_subagents

    return _real(Path(cli_subagents.__file__).resolve().parents[1])


def canonical_executable(executable: list[str]) -> list[str]:
    """Require an absolute host executable and resolve links on the program and script."""

    if not executable or not isinstance(executable[0], str) or not executable[0]:
        raise PolicyError("host executable command must be non-empty")
    if not os.path.isabs(executable[0]):
        raise PolicyError(f"host executable path must be absolute: {executable[0]}")
    result = list(executable)
    for index in range(min(2, len(result))):
        item = result[index]
        if os.path.isabs(item) and Path(item).is_file():
            result[index] = _real(item)
    return result


def host_paths(executable: list[str]) -> list[str]:
    """Code used outside containment must stay trusted across command launches."""

    if executable and not os.path.isabs(executable[0]):
        raise PolicyError(f"host executable path must be absolute: {executable[0]}")
    programs = [str(Path(item).resolve().parent) for item in executable[:2]
                if os.path.isabs(item) and Path(item).is_file()]
    return _unique([package_dir(), *python_dirs(), *programs])


def _env_lookup(env: dict[str, str], name: str) -> str | None:
    for key, value in env.items():
        if key.upper() == name.upper():
            return value
    return None


def git_config_paths(env: dict[str, str] | None = None) -> list[str]:
    """The user's git config files (never git/credentials), so git behaves as outside (read-only)."""

    user = Path.home()
    xdg_candidates = [user / ".config"]
    for value in (os.environ.get("XDG_CONFIG_HOME"), _env_lookup(env, "XDG_CONFIG_HOME") if env else None):
        if value and value.strip():
            xdg_candidates.append(Path(os.path.expandvars(value.strip())).expanduser())
    found: list[Path] = [user / ".gitconfig"]
    for xdg in xdg_candidates:
        for name in ("config", "ignore", "attributes"):
            found.append(xdg / "git" / name)
    return _unique(_real(path) for path in found if path.is_file())


def _toolchain_credential_denials(env: dict[str, str]) -> list[str]:
    """Credential stores inside effective Git and Cargo folders."""

    user = Path.home()
    denials: list[Path] = [
        user / ".git-credentials",
        user / ".config" / "git" / "credentials",
        user / ".cargo" / "credentials",
        user / ".cargo" / "credentials.toml",
    ]
    for source in (os.environ, env):
        xdg = _env_lookup(dict(source), "XDG_CONFIG_HOME")
        if xdg and xdg.strip():
            denials.append(Path(os.path.expandvars(xdg.strip())).expanduser() / "git" / "credentials")
        cargo = _env_lookup(dict(source), "CARGO_HOME")
        if cargo and cargo.strip():
            cargo_root = Path(os.path.expandvars(cargo.strip())).expanduser()
            denials.append(cargo_root / "credentials")
            denials.append(cargo_root / "credentials.toml")
    return _unique(_real(path) for path in denials)


def opencode_db_paths(env: dict[str, str] | None = None, cwd: str | None = None) -> list[str]:
    """Effective OpenCode v2 SQLite database paths and their journal/WAL sidecars."""

    user = Path.home()
    sources: list[dict[str, str]] = [dict(os.environ)]
    if env is not None:
        sources.append(dict(env))
    db_files: list[Path] = [user / ".local" / "share" / "opencode" / "opencode.db"]
    base = Path(cwd) if cwd else None
    for source in sources:
        xdg = _env_lookup(source, "XDG_DATA_HOME")
        if xdg and xdg.strip():
            db_files.append(Path(os.path.expandvars(xdg.strip())).expanduser() / "opencode" / "opencode.db")
        override = _env_lookup(source, "OPENCODE_DB")
        if override and override.strip() and override.strip() != ":memory:":
            candidate = Path(os.path.expandvars(override.strip())).expanduser()
            if not candidate.is_absolute() and base is not None:
                candidate = base / candidate
            db_files.append(candidate)
    result: list[str] = []
    for db in db_files:
        real = _real(db)
        for suffix in ("", "-wal", "-shm", "-journal"):
            result.append(f"{real}{suffix}")
    return _unique(result)


def resolve_program(argv: list[str], env: dict[str, str], cwd: str | Path | None = None) -> list[str]:
    """argv with an absolute program path: the container is started by path, not by PATH search.

    A program with a folder part ("bin/tool") resolves against `cwd` (the
    command's working directory), never this process's (SBX-28).
    """

    if not argv:
        raise PolicyError("no command to run")
    program = argv[0]
    if not os.path.isabs(program):
        path = next((value for key, value in env.items() if key.upper() == "PATH"), None)
        found = find_program(program, path, cwd)
        if not found:
            raise PolicyError(f"could not find {program} for the sandbox")
        program = found
    return [str(Path(program)), *argv[1:]]




def command_policy(workspaces: list[str], env: dict[str, str], *,
                   expected_ids: dict[str, str] | None = None) -> Policy:
    """Least-privilege base policy; command containers never get agent state."""

    from cli_subagents.agy_review.paths import HOME_SECRETS, secret_reason

    roots = verify_workspaces(workspaces, expected_ids) if expected_ids is not None else [check_workspace(root) for root in workspaces]
    identities = workspace_identities(roots)
    denied = [*private_roots(), *(str(Path.home() / name) for name in HOME_SECRETS),
              *_toolchain_credential_denials(env), *opencode_db_paths(env, roots[0] if roots else None)]
    git_paths = []
    seen = 0
    protected = {_key(name) for name in PROTECTED_NAMES}

    def scan_error(error: OSError) -> None:
        raise PolicyError(f"cannot scan workspace protections: {error}") from error

    for root in roots:
        for folder, dirs, files in os.walk(root, followlinks=False, onerror=scan_error):
            # Don't follow junctions or read agent/git settings to discover secrets.
            for name in list(dirs):
                path = Path(folder) / name
                # Python 3.11's walk(followlinks=False) still follows junctions.
                # Test the entry itself before resolving it, including internal loops.
                attributes = getattr(os.lstat(path), "st_file_attributes", 0)
                reparse = bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT) or path.is_symlink()
                git_marker = _key(name) == ".git"
                if git_marker:
                    git_paths.append(str(path))
                if _key(name) in protected or reparse or not _inside(_real(path), root):
                    dirs.remove(name)
                    if _key(name) in protected and not git_marker:
                        denied.append(str(path))
            for name in files:
                seen += 1
                if seen > 250_000:
                    raise PolicyError("workspace has too many files to check for secrets; use a narrower workspace")
                marker = Path(folder) / name
                path = str(marker)
                if _key(name) == ".git":
                    git_paths += [path, *git_dirs_of_worktree(marker, workspace=root)]
                elif _key(name) in protected:
                    git_paths.append(path)
                if secret_reason(path, [str(Path.home())], trusted=root) and (
                        name.lower() not in PUBLIC_CA_BUNDLES
                        or secret_reason(folder, [str(Path.home())], trusted=root)):
                    denied.append(path)
    return Policy(roots, readonly=_unique([*toolchain_dirs(env), *python_dirs(), *git_config_paths(env),
                                          *(git_dir for root in roots for git_dir in enclosing_git_dir(root))]),
                  denied=_unique(denied), pinned=_unique([*host_paths([]), *git_paths]),
                  protected_names=list(PROTECTED_NAMES), workspace_ids=identities)


def host_environment(env: dict[str, str], workspaces: list[str]) -> dict[str, str]:
    """Host tools must never resolve executables from command-writable folders."""

    roots = _unique(path for root in workspaces
                    for path in (_real(root), os.path.abspath(os.path.expanduser(root))))
    result = dict(env)
    for key, value in env.items():
        if key.upper() == "PATH":
            entries = []
            for entry in value.split(os.pathsep):
                path = entry.strip().strip('"')
                # Relative entries (including the empty current-directory entry)
                # depend on cwd and can silently search the writable workspace.
                forms = (_real(path), os.path.abspath(path)) if os.path.isabs(path) else ()
                # Keep neither spelling of a workspace junction: its link can
                # be replaced even when its current target is a trusted folder.
                if not forms or any(_inside(form, root) for form in forms for root in roots):
                    continue
                entries.append(entry)
            result[key] = os.pathsep.join(entries)
    if os.name == "nt":
        # CreateProcess and many tools' own lookups otherwise try the current
        # folder (the workspace) before PATH for a bare program name.
        result = {key: value for key, value in result.items() if key.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
        result["NoDefaultCurrentDirectoryInExePath"] = "1"
    return result
