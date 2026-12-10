"""`csa setup`: install the plugin into the host CLIs and register existing account folders.

Claude Code and Codex use their own plugin commands. Codex native agents are
installed in its personal agents folder. Antigravity uses a packaged plugin
and its global MCP config, which the app and CLI read. When the `claude`
binary can't be found, the Claude Code
plugin is declared in the primary `settings.json` instead; Claude Code installs
it on its next start. Logins are never run and credential files are never read.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
import hashlib
from importlib.metadata import PackageNotFoundError, distribution
from importlib.resources import files
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import sysconfig
import time
from typing import Any, Callable

from cli_subagents import context as shared_context
from cli_subagents.config import NAME_RE, Account, Config, config_lock, load_config, save_config, state_dir
from cli_subagents.fsutil import (copy_exclusive, file_lock, find_program, is_link, no_window_kwargs, same_path,
                                  write_json, write_private)
from cli_subagents.runtimes import get_runtime
from cli_subagents.runtimes.antigravity import gemini_root
from cli_subagents.runtimes.base import JobSpec

REPO = "lunati228/CLI-Subagents"
REPO_URL = f"https://github.com/{REPO}"
MARKETPLACE = "cli-subagents"
PLUGIN = "cli-subagents"
PLUGIN_ID = f"{PLUGIN}@{MARKETPLACE}"
ANTIGRAVITY_RELAYS = "cli-subagents-relays"
HOSTS = ("claude", "codex", "antigravity")
WORKER_RUNTIMES = (*HOSTS, "opencode")
LABELS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}
SHORT = {"claude": "claude", "codex": "codex", "antigravity": "agy"}
RELOAD = {
    "claude": "Restart Claude Code (or type /reload-plugins in an open session) so the cli-subagents plugin loads.",
    "codex": "Start a new Codex session so the cli-subagents plugin loads.",
    "antigravity": "Start a new Antigravity session so the cli-subagents plugin loads.",
}
FALLBACK = {
    "claude": "claude mcp add --scope user cli-subagents -- csa mcp",
    "codex": "codex mcp add cli-subagents -- csa mcp",
}
# Files that mark a folder as one CLI's config folder. Only their existence is checked.
MARKERS = {
    "claude": (".claude.json", "projects", "settings.json", "statsig"),
    "codex": ("config.toml", "sessions", "auth.json", "version.json"),
}


@dataclass
class Report:
    dry_run: bool = False
    done: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    todo: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add_todo(self, text: str) -> None:
        if text not in self.todo:
            self.todo.append(text)


def run_command(argv: list[str], env: dict[str, str] | None, timeout: int = 300) -> tuple[int, str, str]:
    """Run one host command without a terminal. Returns exit code, stdout and stderr."""

    try:
        completed = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env, stdin=subprocess.DEVNULL, **no_window_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"
    return completed.returncode, completed.stdout or "", completed.stderr or ""


def _json(text: str) -> Any:
    """The JSON value in a command's stdout, ignoring any warning lines before it."""

    for start, char in enumerate(text):
        if char in "[{":
            try:
                return json.loads(text[start:])
            except ValueError:
                continue
    return None


def _last_line(stdout: str, stderr: str) -> str:
    lines = [line.strip() for line in (stderr + "\n" + stdout).splitlines() if line.strip() and not line.startswith("WARNING")]
    return lines[-1][:300] if lines else ""


def _items(data: Any) -> list[dict[str, Any]]:
    """Every dict in a JSON value (list outputs and {"installed": [...]} wrappers alike)."""

    found: list[dict[str, Any]] = []
    if isinstance(data, dict):
        found.append(data)
        for value in data.values():
            found += _items(value)
    elif isinstance(data, list):
        for value in data:
            found += _items(value)
    return found


def _find_plugin(data: Any) -> dict[str, Any] | None:
    for item in _items(data):
        if item.get("id") == PLUGIN_ID or item.get("pluginId") == PLUGIN_ID:
            return item
    return None


def _has_marketplace(data: Any) -> bool:
    return any(item.get("name") == MARKETPLACE for item in _items(data))


# Hosts -----------------------------------------------------------------------


def _antigravity_installed(config: Config) -> bool:
    runtime = config.runtime("antigravity")
    root = gemini_root(runtime)
    if get_runtime("antigravity").find_binary(runtime):
        return True
    settings = root / "config"
    if any((settings / name).is_file() for name in ("config.json", "mcp_config.json")):
        return True
    if (root / "antigravity-cli").is_dir() or find_program("antigravity"):
        return True
    if sys.platform == "darwin":
        return any((base / "Antigravity.app").is_dir() for base in (Path("/Applications"), Path.home() / "Applications"))
    if os.name == "nt":
        locations = (
            ("LOCALAPPDATA", "Programs/antigravity/Antigravity.exe"),
            ("ProgramFiles", "Antigravity/Antigravity.exe"),
        )
        return any((Path(value) / name).is_file() for key, name in locations if (value := os.environ.get(key)))
    return False


def detect_hosts(config: Config) -> list[str]:
    """Find installed CLIs and desktop-only Claude Code or Antigravity setups."""

    found = []
    for host in HOSTS:
        if host == "antigravity":
            if _antigravity_installed(config):
                found.append(host)
        elif get_runtime(host).find_binary(config.runtime(host)):
            found.append(host)
        elif host == "claude" and config.runtime("claude").primary.is_dir():
            found.append(host)
    return found


def _host_env(config: Config, host: str) -> dict[str, str]:
    runtime_config = config.runtime(host)
    return get_runtime(host).account_env(runtime_config, runtime_config.primary_account())


def _plugin_state(command: list[str], env: dict[str, str]) -> dict[str, Any]:
    """What the host already has: installed (True/False/None if unknown), enabled, marketplace."""

    code, stdout, _ = run_command([*command, "plugin", "list", "--json"], env, timeout=120)
    data = _json(stdout) if code == 0 else None
    state: dict[str, Any] = {"installed": None, "enabled": None, "marketplace": None}
    if data is not None:
        item = _find_plugin(data)
        state["installed"] = bool(item and item.get("installed", True))
        state["enabled"] = bool(item and item.get("enabled", True))
    if not state["installed"]:
        code, stdout, _ = run_command([*command, "plugin", "marketplace", "list", "--json"], env, timeout=120)
        data = _json(stdout) if code == 0 else None
        state["marketplace"] = _has_marketplace(data) if data is not None else None
    return state


def _plugin_steps(host: str, state: dict[str, Any]) -> list[list[str]]:
    if state["installed"] and state["enabled"]:
        return []
    if host == "claude":
        if state["installed"]:
            return [["plugin", "enable", PLUGIN_ID]]
        steps = [] if state["marketplace"] else [["plugin", "marketplace", "add", REPO]]
        return steps + [["plugin", "install", PLUGIN_ID]]
    # `codex plugin add` also re-enables a disabled plugin.
    steps = [] if state["marketplace"] or state["installed"] else [["plugin", "marketplace", "add", REPO]]
    return steps + [["plugin", "add", PLUGIN_ID]]


# Earlier versions installed viewer agents (relays) into each host. The live feed
# (`csa peek --since`) and the Agents pane replaced them; setup and update remove the copies.
VIEWER_MARKER = b"# Installed by csa setup/update"


def _remove_viewers(label: str, folder: Path, suffix: str, report: Report) -> None:
    """Remove earlier csa viewer agents from `folder`; anything else under their names is backed up first."""

    for runtime in WORKER_RUNTIMES:
        target = folder / f"cli-subagents-{runtime}{suffix}"
        try:
            if is_link(target):
                report.unchanged.append(f"{label}: left the retired viewer agent link at {target}.")
                report.add_todo(f"{label}: remove the link {target}; csa no longer uses viewer agents.")
                continue
            if not target.is_file():
                continue
            ours = VIEWER_MARKER in b"".join(target.read_bytes().splitlines()[:3])
            if report.dry_run:
                note = "" if ours else " (after a backup: it isn't csa's copy)"
                report.done.append(f"{label}: would remove the retired viewer agent {target.stem} at {target}{note}")
                continue
            backup = None
            if not ours:
                # The backup must not keep the agent's extension: the host would still discover it.
                backup = target.with_name(f"{target.name}.csa-backup-{time.time_ns()}")
                copy_exclusive(target, backup, private=True)
            target.unlink()
            note = f"; backup at {backup}" if backup else ""
            report.done.append(f"{label}: removed the retired viewer agent {target.stem} at {target}{note}")
            report.add_todo(RELOAD["codex" if suffix == ".toml" else "antigravity"])
        except OSError as exc:
            report.failed.append(f"{label}: couldn't remove the retired viewer agent {target.stem}: {exc}")


def _remove_codex_viewers(primary: Path, report: Report) -> None:
    """Codex: remove the viewer roles earlier versions installed in CODEX_HOME/agents."""

    _remove_viewers("Codex", primary / "agents", ".toml", report)


def _antigravity_skill() -> Path:
    """Find the shared skill in the checkout or the installed wheel's data files."""

    root = Path(__file__).resolve().parents[2]
    checkout = root / "skills" / PLUGIN
    if (root / "pyproject.toml").is_file() and (checkout / "SKILL.md").is_file():
        return checkout
    dist = distribution("cli-subagents")
    suffix = ("share", "cli-subagents", "skills", PLUGIN, "SKILL.md")
    for path in dist.files or []:
        if path.parts[-len(suffix):] == suffix:
            return Path(dist.locate_file(path)).parent
    raise OSError("the installed csa package is missing the CLI Subagents skill")


def _install_antigravity_plugin(config: Config, report: Report) -> None:
    """Install the shared skill via global plugin discovery; remove the retired viewer agents."""

    root = gemini_root(config.runtime("antigravity"))
    plugin = root / "config" / "plugins" / ANTIGRAVITY_RELAYS
    templates = files("cli_subagents").joinpath("templates", "antigravity-plugin")
    # Publish the manifest last so a new plugin never registers an incomplete set.
    try:
        skill = _antigravity_skill()
        skill_target = plugin / "skills" / PLUGIN
        for folder in (root / "config", plugin.parent, plugin, plugin / "agents",
                       skill_target.parent, skill_target, skill_target / "hosts"):
            if is_link(folder):
                report.failed.append(f"Antigravity: won't install plugin files through the folder link at {folder}.")
                return
        _remove_viewers("Antigravity", plugin / "agents", ".md", report)
        assets = [
            (skill_target / path.relative_to(skill), path, f"skill file {path.name}")
            for path in (skill / "SKILL.md", *sorted((skill / "hosts").iterdir()))
            if path.suffix == ".md"
        ]
        assets.append((plugin / "plugin.json", templates.joinpath("plugin.json"), "plugin manifest"))
        for target, source, label in assets:
            if is_link(target):
                report.failed.append(f"Antigravity: won't replace the plugin file link at {target}.")
                return
            content = source.read_bytes()
            previous = target.read_bytes() if target.exists() else None
            if previous == content:
                report.unchanged.append(f"Antigravity: {label} is already up to date.")
                continue
            if report.dry_run:
                report.done.append(f"Antigravity: would install {label} at {target}")
            else:
                backup = None
                ours = (target == plugin / "plugin.json" and previous is not None
                        and previous.splitlines()[:1] == content.splitlines()[:1])
                if previous is not None and not ours:
                    # Backups must not be Markdown files: the plugin scans those for agents.
                    backup = target.with_name(f"{target.name}.csa-backup-{time.time_ns()}")
                    copy_exclusive(target, backup, private=True)
                write_private(target, content)
                note = f"; backup at {backup}" if backup else ""
                report.done.append(f"Antigravity: installed {label} at {target}{note}")
            report.add_todo(RELOAD["antigravity"])
    except (OSError, PackageNotFoundError) as exc:
        report.failed.append(f"Antigravity: couldn't install the local plugin at {plugin}: {exc}")


def install_plugin(config: Config, host: str, report: Report, claude_route: str = "auto") -> None:
    if host == "antigravity":
        _install_antigravity_plugin(config, report)
        _register_antigravity_mcp(config, report)
        return
    label = LABELS[host]
    runtime_config = config.runtime(host)
    command = get_runtime(host).find_binary(runtime_config)
    if host == "claude" and (claude_route == "settings" or (command is None and claude_route == "auto")):
        _declare_in_settings(runtime_config.primary, report, why=None if command else "the claude command wasn't found")
        return
    if command is None:
        report.failed.append(f"{label}: the {SHORT[host]} command wasn't found, so the plugin wasn't installed.")
        return
    env = _host_env(config, host)
    state = _plugin_state(command, env)
    steps = _plugin_steps(host, state)
    if not steps:
        report.unchanged.append(f"{label}: plugin {PLUGIN_ID} is already installed and enabled.")
        if host == "codex":
            _remove_codex_viewers(runtime_config.primary, report)
        return
    for args in steps:
        shown = " ".join([SHORT[host], *args])
        if report.dry_run:
            report.done.append(f"{label}: would run `{shown}`")
            continue
        print(f"$ {shown}", flush=True)
        code, stdout, stderr = run_command([*command, *args], env)
        if code != 0:
            detail = _last_line(stdout, stderr)
            if host == "claude" and claude_route == "auto":
                print(f"  failed (exit {code}): {detail}. Falling back to settings.json.", flush=True)
                _declare_in_settings(runtime_config.primary, report, why=f"`{shown}` failed: {detail}")
                return
            report.failed.append(f"{label}: `{shown}` failed (exit {code}): {detail}")
            report.add_todo(f"{label}: install the plugin by hand, or register only the MCP server with `{FALLBACK[host]}`.")
            return
        report.done.append(f"{label}: ran `{shown}`")
    if report.dry_run:
        if host == "codex":
            _remove_codex_viewers(runtime_config.primary, report)
        report.add_todo(RELOAD[host])
        return
    after = _plugin_state(command, env)
    if after["installed"] is False:
        report.failed.append(f"{label}: the commands succeeded but `{SHORT[host]} plugin list` doesn't show {PLUGIN}.")
        return
    if host == "codex":
        _remove_codex_viewers(runtime_config.primary, report)
    report.add_todo(RELOAD[host])


def _read_json_object(target: Path) -> tuple[bytes | None, dict[str, Any]]:
    if not target.exists():
        return None, {}
    raw = target.read_bytes()
    text = raw.decode("utf-8-sig").strip()
    data = json.loads(text or "{}")
    if not isinstance(data, dict):
        raise ValueError(f"{target} isn't a JSON object")
    return raw, data


def _read_claude_settings(primary: Path) -> dict[str, Any]:
    path = primary / "settings.json"
    target = path.resolve() if path.is_symlink() else path
    _, data = _read_json_object(target)
    return data


def _reserve_backup(target: Path) -> Path:
    """Create a fresh private backup next to `target` using O_EXCL."""

    base = f"{target.name}.csa-backup-{time.strftime('%Y%m%d-%H%M%S')}"
    suffix = 0
    while True:
        name = base if suffix == 0 else f"{base}-{suffix}"
        candidate = target.with_name(name)
        try:
            copy_exclusive(target, candidate, private=True)
            return candidate
        except FileExistsError:
            suffix += 1


def _write_claude_settings(primary: Path, data: dict[str, Any]) -> Path | None:
    """Shared settings merge writer; preserve symlinks and every previous backup."""

    path = primary / "settings.json"
    target = path.resolve() if path.is_symlink() else path
    backup = _reserve_backup(target) if target.exists() else None
    write_json(target, data)
    return backup


def _merge_claude_settings(
    primary: Path,
    merge: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    dry_run: bool = False,
) -> tuple[bool, Path | None]:
    return _merge_json_file(primary / "settings.json", merge, dry_run=dry_run)


def _merge_json_file(
    path: Path,
    merge: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    dry_run: bool,
) -> tuple[bool, Path | None]:
    """Serialize CSA writers, detect external writes and reapply the merge."""

    target = path.resolve()
    lock_key = hashlib.sha256(os.path.normcase(str(target)).encode("utf-8")).hexdigest()[:16]
    lock = nullcontext() if dry_run else file_lock(state_dir() / f"settings-{lock_key}.lock", timeout=30)
    with lock:
        for _ in range(5):
            before_raw, data = _read_json_object(target)
            merged = merge(data)
            if merged is None:
                return False, None
            if dry_run:
                return True, None
            current_raw = target.read_bytes() if target.exists() else None
            if current_raw != before_raw:
                continue
            backup = _reserve_backup(target) if before_raw is not None else None
            after_backup = target.read_bytes() if target.exists() else None
            if after_backup != before_raw:
                if backup is not None:
                    backup.unlink(missing_ok=True)
                continue
            write_json(target, merged)
            return True, backup
    raise OSError(f"{path} changed repeatedly during update; try again")


def _csa_launcher() -> Path | None:
    invoked = Path(sys.argv[0])
    if invoked.name.lower() in ("csa", "csa.exe"):
        # Windows console entry points can pass argv[0] with the .exe suffix stripped.
        candidate = invoked.with_suffix(".exe") if os.name == "nt" else invoked
        if candidate.is_file():
            return candidate.resolve()
    found = find_program("csa")
    return Path(found).resolve() if found else None


def _register_antigravity_mcp(config: Config, report: Report) -> None:
    path = gemini_root(config.runtime("antigravity")) / "config" / "mcp_config.json"
    launcher = _csa_launcher()
    if launcher is None:
        report.failed.append(f"Antigravity: couldn't find the installed csa launcher for {path}.")
        return
    entry = {"command": str(launcher), "args": ["mcp", "--host", "antigravity", "--neutral"]}

    def merge(data: dict[str, Any]) -> dict[str, Any] | None:
        servers = data.get("mcpServers", {})
        if not isinstance(servers, dict):
            raise ValueError("mcpServers must be a JSON object")
        if servers.get(PLUGIN) == entry:
            return None
        return {**data, "mcpServers": {**servers, PLUGIN: entry}}

    try:
        if is_link(path.parent) or is_link(path):
            raise OSError("the config folder or file is a link")
        changed, backup = _merge_json_file(path, merge, dry_run=report.dry_run)
    except (OSError, ValueError) as exc:
        report.failed.append(f"Antigravity: couldn't register the MCP server in {path}: {exc}")
        return
    if not changed:
        report.unchanged.append(f"Antigravity: MCP server is already registered in {path}.")
        return
    action = "would register" if report.dry_run else "registered"
    note = f". Backup: {backup}" if backup else ""
    report.done.append(f"Antigravity: {action} the MCP server in {path}{note}.")
    report.add_todo(RELOAD["antigravity"])


def _normalized_repo_slug(value: str) -> str:
    slug = value.strip().strip('"').strip()
    slug = slug.rstrip("/")
    lowered = slug.lower()
    for prefix in ("https://github.com/", "http://github.com/", "git@github.com:",
                   "ssh://git@github.com/", "github.com/"):
        if lowered.startswith(prefix):
            slug = slug[len(prefix):]
            break
    slug = slug.rstrip("/")
    if slug.lower().endswith(".git"):
        slug = slug[:-4]
    return slug.rstrip("/").lower()


def _is_this_repo(value: Any) -> bool:
    return isinstance(value, str) and _normalized_repo_slug(value) == REPO.lower()


def _git_config_origin_urls(config: Path) -> list[str]:
    """URLs of the `origin` remote only; any other remote proves nothing about this checkout."""

    try:
        text = config.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return []
    urls: list[str] = []
    is_origin = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            header = line[1:].split("]", 1)[0].strip()
            lowered = header.lower()
            is_origin = lowered.startswith("remote") and '"origin"' in lowered
            continue
        if is_origin and "=" in line:
            key, _, val = line.partition("=")
            if key.strip().lower() == "url":
                urls.append(val.strip().strip('"'))
    return urls


def _repo_config_for(directory: Path) -> Path | None:
    marker = directory / ".git"
    try:
        if marker.is_dir():
            return marker / "config"
        if marker.is_file():
            text = marker.read_text(encoding="utf-8", errors="replace").strip()
            if text.lower().startswith("gitdir:"):
                git_dir = Path(text[7:].strip()).expanduser()
                if not git_dir.is_absolute():
                    git_dir = directory / git_dir
                common = git_dir / "commondir"
                if common.is_file():
                    common_dir = Path(common.read_text(encoding="utf-8", errors="replace").strip()).expanduser()
                    if not common_dir.is_absolute():
                        common_dir = git_dir / common_dir
                    return common_dir / "config"
                return git_dir / "config"
    except (OSError, ValueError):
        return None
    return None


def _checkout_root_for_file(file_path: str | Path) -> Path | None:
    """Repo root for a `src/cli_subagents/setup.py` file, or None outside a checkout.

    An installed copy also sits two levels below some folder (site-packages, then
    the Python dir), so parents[2] alone proves nothing: only a folder holding
    both pyproject.toml and .git is treated as this repo's checkout root.
    """

    try:
        candidate = Path(file_path).resolve(strict=False).parents[2]
        if (candidate / "pyproject.toml").is_file() and (candidate / ".git").exists():
            return candidate
    except (IndexError, OSError, RuntimeError, ValueError):
        return None
    return None


def _directory_is_this_repo(value: str) -> bool:
    try:
        resolved = Path(os.path.expandvars(value)).expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return False
    repo_root = _checkout_root_for_file(__file__)
    if repo_root is not None and same_path(resolved, repo_root):
        return True
    config = _repo_config_for(resolved)
    return config is not None and any(_is_this_repo(url) for url in _git_config_origin_urls(config))


def _marketplace_entry_matches(entry: Any) -> bool:
    """True when an existing extraKnownMarketplaces entry is the requested GitHub repo.

    The marketplace name alone proves nothing: a fork registered under the same name
    must not satisfy setup or receive the enabled plugin. Local-checkout forms that
    worked before this check (a directory pointing at this repo, or a git URL for
    it) still match only when they provably name this repo; fail closed otherwise.
    """

    if not isinstance(entry, dict):
        return False
    source = entry.get("source")
    if isinstance(source, str):  # flat form: {"source": "directory", "path": ...}
        source = entry
    if not isinstance(source, dict):
        return False
    kind = source.get("source")
    if not isinstance(kind, str):
        return False
    kind = kind.strip().lower()
    if kind == "github":
        return _is_this_repo(source.get("repo")) or _is_this_repo(source.get("url"))
    if kind == "git":
        return _is_this_repo(source.get("url")) or _is_this_repo(source.get("repo"))
    if kind == "directory":
        path = source.get("path")
        return isinstance(path, str) and bool(path.strip()) and _directory_is_this_repo(path)
    return False


def _declare_in_settings(primary: Path, report: Report, why: str | None) -> None:
    """Declare the marketplace and enable the plugin in Claude Code's user settings.

    Claude Code installs a plugin that is enabled in settings from a known marketplace
    on its next start. Every other key is kept; the old file is backed up first.
    """

    path = primary / "settings.json"
    label = LABELS["claude"]
    reason = f" ({why})" if why else ""
    invalid_shape: list[str] = []
    conflicting: list[Any] = []

    def merge(data: dict[str, Any]) -> dict[str, Any] | None:
        markets = data.get("extraKnownMarketplaces")
        plugins = data.get("enabledPlugins")
        if (markets is not None and not isinstance(markets, dict)) or (plugins is not None and not isinstance(plugins, dict)):
            invalid_shape.append("bad")
            return None
        existing = markets.get(MARKETPLACE) if isinstance(markets, dict) else None
        if existing is not None and not _marketplace_entry_matches(existing):
            conflicting.append(existing)
            return None
        has_market = existing is not None
        enabled = isinstance(plugins, dict) and plugins.get(PLUGIN_ID) is True
        if has_market and enabled:
            return None
        merged = dict(data)
        merged["extraKnownMarketplaces"] = dict(markets or {})
        merged["extraKnownMarketplaces"].setdefault(MARKETPLACE, {"source": {"source": "github", "repo": REPO}})
        merged["enabledPlugins"] = dict(plugins or {})
        merged["enabledPlugins"][PLUGIN_ID] = True
        return merged

    try:
        changed, backup = _merge_claude_settings(primary, merge, dry_run=report.dry_run)
    except (OSError, ValueError) as exc:
        report.failed.append(f"{label}: can't read {path} as JSON ({exc}); it was left unchanged.")
        report.add_todo(f"{label}: install the plugin with `claude plugin install {PLUGIN} --marketplace {REPO}` or `/plugin install {PLUGIN_ID}`.")
        return
    if invalid_shape:
        report.failed.append(f"{label}: unexpected extraKnownMarketplaces or enabledPlugins in {path}; it was left unchanged.")
        return
    if conflicting:
        shown = json.dumps(conflicting[0], ensure_ascii=False)[:200]
        report.failed.append(
            f"{label}: {path} already has a marketplace named {MARKETPLACE} from a different source ({shown}), "
            f"not {REPO}; nothing was enabled there and the file was left unchanged.")
        report.add_todo(
            f"{label}: point the {MARKETPLACE} entry in {path} at {REPO} (or remove it), then run `csa setup` again; "
            f"or install the plugin by hand with `claude plugin install {PLUGIN} --marketplace {REPO}`.")
        return
    if not changed:
        report.unchanged.append(f"{label}: {path} already declares the marketplace and enables {PLUGIN_ID}.")
        if why:
            report.add_todo(f"Restart Claude Code if it is running, so it installs the {PLUGIN} plugin declared in its settings.")
        return
    if report.dry_run:
        report.done.append(f"{label}: would add the {MARKETPLACE} marketplace and enable {PLUGIN_ID} in {path}{reason}")
        report.add_todo("Restart Claude Code so it installs the cli-subagents plugin from its settings.")
        return
    note = f"; backup at {backup}" if backup else ""
    report.done.append(f"{label}: added the {MARKETPLACE} marketplace and enabled {PLUGIN_ID} in {path}{reason}{note}")
    report.add_todo("Restart Claude Code so it installs the cli-subagents plugin from its settings (a restart, not /reload-plugins).")


_CLAUDE_SANDBOX_ACTIONS = ("claude-sandbox", "claude-sandbox-start", "claude-sandbox-end")


def claude_sandbox_hooks() -> dict[str, list[dict[str, Any]]]:
    """Opt-in user hooks. The command/args pair identifies csa's own hooks and pins csa's home."""

    from cli_subagents.config import home as csa_home

    pinned_home = str(csa_home().expanduser().resolve())
    definitions = {}
    for event, action in (("PreToolUse", "claude-sandbox"), ("SessionStart", "claude-sandbox-start"),
                          ("SessionEnd", "claude-sandbox-end")):
        hook: dict[str, Any] = {
            "type": "command", "command": "csa",
            "args": ["--home", pinned_home, "hook", action], "timeout": 60,
        }
        if event != "SessionEnd":
            hook["onFailure"] = "block"
        group: dict[str, Any] = {"hooks": [hook]}
        if event == "PreToolUse":
            # Monitor runs a shell command too (in Bash's shell), so block-bash must see it.
            group["matcher"] = "Bash|PowerShell|Monitor"
        definitions[event] = [group]
    return definitions


def _is_claude_sandbox_hook(hook: Any) -> bool:
    if not isinstance(hook, dict) or hook.get("command") != "csa":
        return False
    args = hook.get("args")
    if not isinstance(args, list):
        return False
    if len(args) == 2 and args[0] == "hook" and args[1] in _CLAUDE_SANDBOX_ACTIONS:
        return True
    return (len(args) == 4 and args[0] == "--home" and isinstance(args[1], str) and bool(args[1])
            and args[2] == "hook" and args[3] in _CLAUDE_SANDBOX_ACTIONS)


def _split_claude_sandbox_hooks(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Remove only managed commands, retaining other commands even in a shared group."""

    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hooks isn't a JSON object")
    remaining = dict(hooks)
    owned: dict[str, list[dict[str, Any]]] = {}
    for event in claude_sandbox_hooks():
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise ValueError(f"hooks.{event} isn't a list")
        kept = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError(f"unexpected hook group in hooks.{event}")
            managed = [hook for hook in group["hooks"] if _is_claude_sandbox_hook(hook)]
            if not managed:
                kept.append(group)
                continue
            owned.setdefault(event, []).append({**group, "hooks": managed})
            others = [hook for hook in group["hooks"] if not _is_claude_sandbox_hook(hook)]
            if others:
                kept.append({**group, "hooks": others})
        if event in owned:
            if kept:
                remaining[event] = kept
            else:
                remaining.pop(event, None)
    return remaining, owned


def sync_claude_sandbox_hooks(config: Config, report: Report) -> None:
    primary = config.runtime("claude").primary
    path = primary / "settings.json"
    enabled = config.sandbox.claude.mode != "off"
    disabled_conflict: list[str] = []

    def merge(data: dict[str, Any]) -> dict[str, Any] | None:
        if enabled and data.get("disableAllHooks") is True:
            disabled_conflict.append("disableAllHooks")
            return None
        remaining, owned = _split_claude_sandbox_hooks(data)
        expected = claude_sandbox_hooks() if enabled else {}
        if owned == expected:
            return None
        merged = dict(data)
        for event, groups in expected.items():
            remaining[event] = [*remaining.get(event, []), *groups]
        if remaining:
            merged["hooks"] = remaining
        else:
            merged.pop("hooks", None)
        return merged

    try:
        changed, backup = _merge_claude_settings(primary, merge, dry_run=report.dry_run)
        if disabled_conflict:
            report.failed.append(
                f"Claude Code: {path} has disableAllHooks enabled, so sandbox hooks for mode "
                f"{config.sandbox.claude.mode} would never run; set disableAllHooks to false or turn off [sandbox.claude]."
            )
            return
        if not changed:
            report.unchanged.append(f"Claude Code sandbox hooks: {'installed' if enabled else 'not installed'}; matches mode {config.sandbox.claude.mode}.")
            return
        verb = "install" if enabled else "remove"
        if report.dry_run:
            report.done.append(f"Claude Code: would {verb} csa's sandbox hooks in {path} (mode {config.sandbox.claude.mode}).")
        else:
            note = f"; backup at {backup}" if backup else ""
            report.done.append(f"Claude Code: {'installed' if enabled else 'removed'} csa's sandbox hooks in {path}{note}")
        report.add_todo("Restart Claude Code so the sandbox hook settings take effect (a restart, not /reload-plugins).")
    except (OSError, ValueError) as exc:
        report.failed.append(f"Claude Code: couldn't sync sandbox hooks in {path} ({exc}); settings were left unchanged.")


def claude_sandbox_hook_status(config: Config) -> tuple[str, bool]:
    """Read-only doctor check, including modified, duplicate or stale managed hooks."""

    path = config.runtime("claude").primary / "settings.json"
    mode = config.sandbox.claude.mode
    try:
        data = _read_claude_settings(path.parent)
        _, owned = _split_claude_sandbox_hooks(data)
    except (OSError, ValueError) as exc:
        return f"Claude Code sandbox hooks: can't inspect {path} ({exc}).", False
    if mode != "off" and data.get("disableAllHooks") is True:
        return f"Claude Code sandbox hooks: disableAllHooks is true in {path}, so mode {mode} hooks will not run.", False
    installed = owned == claude_sandbox_hooks()
    state = "installed" if installed else "partially installed or modified" if owned else "not installed"
    matches = installed if mode != "off" else not owned
    return (f"Claude Code sandbox hooks: {state} in {path}; "
            f"{'matches' if matches else 'does not match'} mode {mode}."), matches


def relay_inbox_rule() -> str | None:
    """The allow rule for relay payload writes, or None when the inbox is outside the home folder.

    In auto mode Claude Code settles allow rules before its classifier but runs the
    classifier after hooks, so the plugin's relay-write hook alone can't keep it from
    judging (and sometimes refusing) a worker prompt. File writes match Edit rules only.
    """

    from cli_subagents.relay_input import inbox

    try:
        relative = inbox().relative_to(Path.home().resolve())
    except ValueError:
        return None
    return f"Edit(~/{relative.as_posix()}/**)"


def _allow_rules(data: dict[str, Any]) -> list[Any]:
    permissions = data.get("permissions", {})
    if not isinstance(permissions, dict) or not isinstance(permissions.get("allow", []), list):
        raise ValueError("permissions.allow isn't a list")
    return permissions.get("allow", [])


def sync_relay_inbox_rule(config: Config, report: Report) -> None:
    primary = config.runtime("claude").primary
    path = primary / "settings.json"
    rule = relay_inbox_rule()
    if rule is None:
        report.add_todo(f"Claude Code: CLI_SUBAGENTS_HOME is outside your home folder, so add an Edit allow rule for "
                        f"its relay-inbox folder to {path} yourself; auto mode may otherwise refuse relay starts.")
        return

    def merge(data: dict[str, Any]) -> dict[str, Any] | None:
        allow = _allow_rules(data)
        if rule in allow:
            return None
        merged = dict(data)
        merged["permissions"] = {**data.get("permissions", {}), "allow": [*allow, rule]}
        return merged

    try:
        changed, backup = _merge_claude_settings(primary, merge, dry_run=report.dry_run)
        if not changed:
            report.unchanged.append(f"Claude Code: {path} already allows relay inbox writes ({rule}).")
            return
        if report.dry_run:
            report.done.append(f"Claude Code: would add the allow rule {rule} to {path}, so auto mode doesn't refuse relay starts.")
            return
        note = f"; backup at {backup}" if backup else ""
        report.done.append(f"Claude Code: added the allow rule {rule} to {path}, so auto mode doesn't refuse relay starts{note}")
        report.add_todo(f"Claude Code: your permissions now allow writes to csa's relay inbox ({rule}); remove the rule from {path} to undo.")
    except (OSError, ValueError) as exc:
        report.failed.append(f"Claude Code: couldn't add the relay inbox allow rule to {path} ({exc}); settings were left unchanged.")


def relay_inbox_rule_status(config: Config) -> tuple[str, bool]:
    """Read-only doctor check for the relay inbox allow rule."""

    path = config.runtime("claude").primary / "settings.json"
    rule = relay_inbox_rule()
    if rule is None:
        return "Claude Code relay inbox rule: CLI_SUBAGENTS_HOME is outside your home folder; add an Edit allow rule for its relay-inbox yourself.", False
    try:
        present = rule in _allow_rules(_read_claude_settings(path.parent))
    except (OSError, ValueError) as exc:
        return f"Claude Code relay inbox rule: can't inspect {path} ({exc}).", False
    return f"Claude Code relay inbox rule: {rule} {'is' if present else 'is not'} in {path}.", present


# Accounts --------------------------------------------------------------------


def register_account(config: Config, runtime: str, name: str, home: Path) -> tuple[str, Account]:
    """Add an account with its own folder to the config (not saved). Returns ("added" | "exists", account).

    Raises ValueError when it can't be added.
    """

    if not NAME_RE.match(name) or name == "primary":
        raise ValueError("Give the account a short name: letters, digits, dot, dash or underscore ('primary' is reserved).")
    runtime_config = config.runtime(runtime)
    # Compare resolved folders, so a junction/symlink alias of a folder can't slip past.
    resolved_home = home.expanduser().resolve()
    if same_path(resolved_home, runtime_config.primary.expanduser().resolve()):
        raise ValueError(f"{home} is the primary {runtime} setup. Extra accounts need their own folder.")
    # CLI-17: another runtime's primary folder is that runtime's own setup, not an extra account's.
    for other_runtime, other_config in config.runtimes.items():
        if other_runtime != runtime and same_path(resolved_home, other_config.primary.expanduser().resolve()):
            raise ValueError(f"{home} is the primary {other_runtime} setup. Extra accounts need their own folder.")
    if runtime == "antigravity":
        # An Antigravity account folder stands in for a home folder (it gets its own .gemini).
        primary_root = runtime_config.primary.expanduser().resolve()
        if any(same_path(home, folder) for folder in (Path.home(), primary_root.parent, primary_root.parent.parent)):
            raise ValueError(f"{home} is your own home or .gemini folder. An extra Antigravity account needs its own folder.")
    existing = runtime_config.find(name)
    if existing is not None:
        if same_path(existing.home, home):
            return "exists", existing
        raise ValueError(f"{runtime} account '{name}' already exists with folder {existing.home}.")
    for account in runtime_config.accounts:
        if same_path(account.home, home):
            return "exists", account
    # CLI-17: the same folder under another runtime would share the synced settings manifest
    # and files while the runtimes take separate locks.
    for other_runtime, other_config in config.runtimes.items():
        if other_runtime == runtime:
            continue
        for other_account in other_config.accounts:
            if same_path(resolved_home, other_account.home.expanduser().resolve()):
                raise ValueError(f"{home} is already used by {other_runtime} account '{other_account.name}'. "
                                 "One folder can't hold accounts for two runtimes.")
    account = Account(name=name, home=home)
    runtime_config.accounts.append(account)
    return "added", account


def guess_runtime(folder: Path) -> str:
    """claude, codex or antigravity, from marker files in the folder, then from its name."""

    if (folder / ".gemini" / "antigravity-cli").is_dir():
        return "antigravity"
    scores = {runtime: sum((folder / marker).exists() for marker in markers) for runtime, markers in MARKERS.items()}
    if scores["codex"] > scores["claude"]:
        return "codex"
    if scores["claude"] > scores["codex"]:
        return "claude"
    return "codex" if "codex" in folder.name.lower() else "claude"


def parse_account(value: str) -> tuple[str | None, str, Path]:
    """`[runtime:]name=folder` -> (runtime or None, name, folder)."""

    left, sep, folder = value.partition("=")
    if not sep or not left or not folder:
        raise ValueError(f"--account takes NAME=FOLDER (or codex:NAME=FOLDER), got '{value}'")
    runtime, colon, name = left.rpartition(":")
    if colon and runtime not in HOSTS:
        raise ValueError(f"unknown runtime '{runtime}' in --account '{value}' (use claude, codex or antigravity)")
    return (runtime or None), name, Path(os.path.expandvars(folder)).expanduser().resolve()


def _probe_spec(runtime: str) -> JobSpec:
    return JobSpec(job_id="probe", runtime=runtime, prompt="", cwd=str(Path.cwd().resolve()))


def setup_accounts(config: Config, values: list[str], report: Report) -> None:
    if not values:
        return
    to_check: list[tuple[str, Account]] = []

    def _apply(target_config: Config) -> bool:
        changed = False
        for value in values:
            try:
                runtime, name, folder = parse_account(value)
            except ValueError as exc:
                report.failed.append(str(exc))
                continue
            runtime = runtime or guess_runtime(folder)
            if not folder.is_dir():
                report.failed.append(
                    f"Account '{name}': folder {folder} doesn't exist. To make a new account, run `csa accounts add {name}`"
                    + ("" if runtime == "claude" else f" --runtime {runtime}") + " and log in."
                )
                continue
            try:
                status, account = register_account(target_config, runtime, name, folder)
            except ValueError as exc:
                report.failed.append(f"Account '{name}': {exc}")
                continue
            alias = f" (already registered as '{account.name}')" if account.name != name else ""
            if report.dry_run:
                verb = "would register and sync" if status == "added" else "already registered; would sync"
                report.done.append(f"{runtime} account '{name}' ({folder}): {verb}{alias}")
                continue
            changed = changed or status == "added"
            to_check.append((runtime, account))
            if status == "added":
                report.done.append(f"{runtime} account '{account.name}' ({folder}): registered")
            else:
                report.unchanged.append(f"{runtime} account '{account.name}' ({folder}): already registered{alias}")
        return changed

    if report.dry_run:
        _apply(config)
    else:
        with config_lock():
            fresh = load_config()
            if _apply(fresh):
                save_config(fresh)
            config.runtimes = fresh.runtimes
    for runtime, account in to_check:
        runtime_config = config.runtime(runtime)
        adapter = get_runtime(runtime)
        try:
            setup = adapter.prepare(runtime_config, account, _probe_spec(runtime))
        except Exception as exc:  # a sync problem shouldn't hide the rest of the summary
            report.failed.append(f"{runtime} account '{account.name}': syncing the shared setup failed: {exc}")
            continue
        report.done.append(f"{runtime} account '{account.name}': shared setup synced")
        if getattr(adapter, "add_note", None):
            report.notes.append(f"{runtime} account '{account.name}': {adapter.add_note}")
        for message in (setup.get("conflicts") or []) + (setup.get("warnings") or []):
            report.notes.append(f"{runtime} account '{account.name}': {message}")
        if adapter.find_binary(runtime_config) is None:
            continue
        if not (adapter.auth_status(runtime_config, account) or {}).get("loggedIn"):
            flag = "" if runtime == "claude" else f" --runtime {runtime}"
            report.add_todo(f"Log in {runtime} account '{account.name}' in a browser: `csa accounts login {account.name}{flag}`.")


# Main ------------------------------------------------------------------------


def primary_login_hint(host: str) -> str:
    """How to sign in to a host's primary account.

    The reserved name `primary` can't go through `csa accounts login`, so setup and
    doctor both point at the host CLI's own login instead.
    """

    if host == "claude":
        return "run `claude` and use /login"
    if host == "antigravity":
        return "run agy in a terminal and sign in"
    if host == "codex":
        return "run `codex login`"
    return "run `opencode auth login`"


def _check_primary_login(config: Config, host: str, report: Report) -> None:
    if host == "antigravity":
        return
    runtime_config = config.runtime(host)
    adapter = get_runtime(host)
    if adapter.find_binary(runtime_config) is None:
        return
    status = adapter.auth_status(runtime_config, runtime_config.primary_account()) or {}
    if not status.get("loggedIn"):
        report.add_todo(f"{LABELS[host]} reports no login for {runtime_config.primary}. If you use it there, {primary_login_hint(host)}.")


def _check_csa_on_path(report: Report) -> None:
    if find_program("csa"):
        return
    scripts = sysconfig.get_path("scripts")
    report.add_todo(
        "The plugin starts `csa`, but it isn't on PATH. Run `pipx ensurepath`, or add "
        f"{scripts} to PATH, then restart your terminal and agent."
    )


def ensure_sandbox(config: Config, report: Report, sandbox: bool = True) -> None:
    """Install or check csa's MXC sandbox (Windows); an unexpected error never hides the rest of the report."""

    if not sandbox:
        report.notes.append("Sandbox: skipped (--no-sandbox); csa's MXC sandbox wasn't installed or checked.")
        return
    from cli_subagents.sandbox import install

    try:
        install.ensure(config.sandbox, report, dry_run=report.dry_run)
    except Exception as exc:
        report.failed.append(f"Sandbox: the install stopped with an unexpected error: {type(exc).__name__}: {exc}")


def setup_shared_context(config: Config, hosts: list[str], report: Report) -> None:
    """Point Codex's and Antigravity's own instruction files at the Claude Code setup (`csa context`)."""

    targets = tuple(host for host in shared_context.TARGETS if host in hosts)
    if not targets:
        return
    claude = shared_context.claude_dir(config)
    if not claude.is_dir():
        report.notes.append(f"Shared context skipped: no Claude Code folder at {claude}.")
        return
    try:
        lines = shared_context.install(config, targets, report.dry_run)
    except (OSError, ValueError) as exc:
        report.failed.append(f"Shared context: {exc}")
        return
    for line in lines:
        if line.startswith(("Installed", "Replaced", "Added", "Refreshed", "Would")):
            report.done.append(line)
        elif " unchanged" in line or line.startswith("Antigravity already"):
            report.unchanged.append(line)
        else:
            report.notes.append(line)


def run_setup(config: Config, hosts: list[str], accounts: list[str], dry_run: bool = False,
              claude_route: str = "auto", sandbox: bool = True, context: bool = True) -> tuple[int, Report]:
    report = Report(dry_run=dry_run)
    if not hosts or "auto" in hosts:
        detected = detect_hosts(config)
        hosts = [host for host in HOSTS if host in detected or host in hosts]
        if not hosts:
            report.failed.append(
                "No Claude Code, Codex or Antigravity install was found. Install one, or register the MCP server "
                "in your client by hand: command `csa`, argument `mcp`."
            )
    for host in hosts:
        install_plugin(config, host, report, claude_route)
        if host == "claude":
            sync_claude_sandbox_hooks(config, report)
            sync_relay_inbox_rule(config, report)
        _check_primary_login(config, host, report)
    if context:
        setup_shared_context(config, hosts, report)
    setup_accounts(config, accounts, report)
    ensure_sandbox(config, report, sandbox)
    _check_csa_on_path(report)
    if "antigravity" in hosts:
        report.add_todo("If you haven't signed in to Antigravity yet, open the app or run `agy` and sign in.")
    return (1 if report.failed else 0), report


def format_report(report: Report, name: str = "setup") -> str:
    title = f"CLI Subagents {name}" + (" (dry run: nothing was changed)" if report.dry_run else "")
    lines = [title, ""]
    sections = (
        ("Planned" if report.dry_run else "Done", report.done),
        ("Already in place", report.unchanged),
        ("Failed", report.failed),
        ("Notes", report.notes),
    )
    for heading, items in sections:
        if items:
            lines.append(f"{heading}:")
            lines += [f"  - {item}" for item in items]
            lines.append("")
    if report.todo:
        lines.append("Still needed from you:")
        lines += [f"  {index}. {item}" for index, item in enumerate(report.todo, 1)]
    else:
        lines.append("Nothing left for you to do.")
    lines += ["", "Check everything with `csa doctor` (add --runtime codex for Codex accounts)."]
    if name == "setup":
        lines.append("Optional: delegation rules for your agent. See `csa rules`; install with `csa rules --install`.")
    return "\n".join(lines)


# Update ----------------------------------------------------------------------

PACKAGE_SOURCE = f"git+{REPO_URL}"
MANUAL_PACKAGE = (
    f"`pipx install --force {PACKAGE_SOURCE}`, `uv tool install --force {PACKAGE_SOURCE}` "
    f"or `python -m pip install --user --force-reinstall {PACKAGE_SOURCE}`, whichever installed it"
)


def detect_install(prefix: str, location: str | None, direct_url: str | None, user_site: str | None,
                   executable: str) -> tuple[str, list[str] | None]:
    """How this package was installed, and the command that reinstalls it from GitHub.

    `prefix` is sys.prefix, `location` the folder that holds the installed package
    (None when it isn't installed, e.g. run from a checkout via PYTHONPATH).
    """

    if location is None:
        return "unknown", None
    try:
        info = json.loads(direct_url) if direct_url else {}
    except ValueError:
        info = {}
    if isinstance(info, dict) and (info.get("dir_info") or {}).get("editable"):
        return "editable", None
    parts = [part.lower() for part in Path(prefix).parts]
    if "venvs" in parts and any("pipx" in part for part in parts):
        return "pipx", [find_program("pipx") or "pipx", "install", "--force", PACKAGE_SOURCE]
    if "uv" in parts and "tools" in parts:
        return "uv", [find_program("uv") or "uv", "tool", "install", "--force", PACKAGE_SOURCE]
    if user_site and Path(location).resolve().is_relative_to(Path(user_site).resolve()):
        return "pip-user", [executable, "-m", "pip", "install", "--user", "--force-reinstall", "--no-deps", PACKAGE_SOURCE]
    return "pip", [executable, "-m", "pip", "install", "--force-reinstall", "--no-deps", PACKAGE_SOURCE]


def _install_info() -> tuple[str, list[str] | None]:
    import importlib.metadata
    import site
    import sys

    running = Path(__file__).resolve().parent
    if (running.parent.parent / "pyproject.toml").is_file() and (running.parent.parent / ".claude-plugin").is_dir():
        return "checkout", None  # src/cli_subagents in a clone of the repository
    try:
        dist = importlib.metadata.distribution("cli-subagents")
        location = str(dist.locate_file(""))
        direct_url = dist.read_text("direct_url.json")
        if not same_path(Path(dist.locate_file("cli_subagents")).resolve(), running):
            return "unknown", None  # the installed copy isn't the one running
    except importlib.metadata.PackageNotFoundError:
        location = direct_url = None
    try:
        user_site = site.getusersitepackages()
    except Exception:
        user_site = None
    return detect_install(sys.prefix, location, direct_url, user_site, sys.executable)


def _replaces_running_program(method: str) -> bool:
    """Windows can't replace a running .exe, so csa can't reinstall itself from csa.exe or a tool venv."""

    import sys

    if os.name != "nt":
        return False
    return method in ("pipx", "uv") or Path(sys.argv[0]).stem.lower() == "csa"


def _shown_command(argv: list[str]) -> str:
    """A command as the user should type it: the full detected executable, not its stem.

    On Windows the executable is always quoted (venv paths hold spaces) and the rest
    is rendered the way cmd.exe/PowerShell receive it; elsewhere, POSIX quoting.
    """

    if os.name == "nt":
        executable = str(argv[0]).replace('"', '\\"')
        rest = subprocess.list2cmdline([str(item) for item in argv[1:]])
        return f'"{executable}"' + (f" {rest}" if rest else "")
    return shlex.join(str(item) for item in argv)


def update_package(report: Report) -> bool:
    """Reinstall the package, or defer it on Windows. Returns True when deferred to the user."""

    method, argv = _install_info()
    if method in ("editable", "checkout"):
        report.unchanged.append("csa: runs from a checkout of the repository; update it with `git pull` there.")
        return False
    if argv is None:
        report.failed.append(f"csa: couldn't tell how the package was installed. Reinstall it with {MANUAL_PACKAGE}.")
        return False
    shown = _shown_command(argv)
    deferred = _replaces_running_program(method)
    if report.dry_run:
        report.done.append(f"csa ({method} install): would run `{shown}`")
        return deferred
    if deferred:
        report.add_todo(f"Update the csa package now with `{shown}` (Windows can't replace csa while it's running).")
        return True
    print(f"$ {shown}", flush=True)
    code, stdout, stderr = run_command(argv, None, timeout=600)
    if code != 0:
        report.failed.append(f"csa: `{shown}` failed (exit {code}): {_last_line(stdout, stderr)}")
        return False
    report.done.append(f"csa: reinstalled from GitHub with `{shown}`")
    return False


def _update_steps(host: str) -> list[list[str]]:
    if host == "claude":
        return [["plugin", "marketplace", "update", MARKETPLACE], ["plugin", "update", PLUGIN_ID]]
    return [["plugin", "marketplace", "upgrade", MARKETPLACE], ["plugin", "add", PLUGIN_ID]]


def _settings_declare_plugin(primary: Path) -> bool:
    try:
        data = json.loads((primary / "settings.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and isinstance(data.get("enabledPlugins"), dict) and PLUGIN_ID in data["enabledPlugins"]


def update_plugin(config: Config, host: str, report: Report) -> bool:
    """Update the plugin in one host. Returns True when the host has it."""

    if host == "antigravity":
        if not _antigravity_installed(config):
            return False
        install_plugin(config, host, report)
        return True
    label = LABELS[host]
    runtime_config = config.runtime(host)
    command = get_runtime(host).find_binary(runtime_config)
    if command is None:
        if host == "claude" and _settings_declare_plugin(runtime_config.primary):
            report.unchanged.append(f"{label}: the plugin is declared in {runtime_config.primary / 'settings.json'}; a restart refreshes it.")
            report.add_todo("Restart Claude Code so it refreshes the cli-subagents plugin.")
            return True
        return False
    env = _host_env(config, host)
    state = _plugin_state(command, env)
    if state["installed"] is None:
        # Unknown is not absent: the list command timed out or gave no usable JSON, so
        # this host couldn't be inspected. Report that instead of skipping it silently.
        if host == "claude" and _settings_declare_plugin(runtime_config.primary):
            report.unchanged.append(f"{label}: the plugin is declared in {runtime_config.primary / 'settings.json'}; a restart refreshes it.")
            report.add_todo("Restart Claude Code so it refreshes the cli-subagents plugin.")
            return True
        report.failed.append(
            f"{label}: couldn't check whether {PLUGIN} is installed (`{SHORT[host]} plugin list` gave no usable answer), so it wasn't updated.")
        return False
    if not state["installed"]:
        if host == "claude" and _settings_declare_plugin(runtime_config.primary):
            report.unchanged.append(f"{label}: the plugin is declared in settings.json but not installed yet; a restart installs it.")
            report.add_todo("Restart Claude Code so it installs the cli-subagents plugin.")
            return True
        return False
    for args in _update_steps(host):
        shown = " ".join([SHORT[host], *args])
        if report.dry_run:
            report.done.append(f"{label}: would run `{shown}`")
            continue
        print(f"$ {shown}", flush=True)
        code, stdout, stderr = run_command([*command, *args], env)
        if code != 0:
            report.failed.append(f"{label}: `{shown}` failed (exit {code}): {_last_line(stdout, stderr)}")
            return True
        report.done.append(f"{label}: ran `{shown}`")
    if host == "codex":
        _remove_codex_viewers(runtime_config.primary, report)
    report.add_todo(RELOAD[host])
    return True


def _claude_settings_need_cleanup(config: Config) -> bool:
    """Managed Claude settings exist that a sync should repair or remove, even with no Claude found.

    A sandbox-hook block csa installed earlier is the managed part: with the mode off
    it needs removal, with a mode on it needs repair. A settings file without it is
    not evidence of a Claude installation this update should write to.
    """

    primary = config.runtime("claude").primary
    if not (primary / "settings.json").is_file():
        return False
    try:
        _, owned = _split_claude_sandbox_hooks(_read_claude_settings(primary))
    except (OSError, ValueError):
        return False
    return bool(owned)


def run_update(config: Config, hosts: list[str], dry_run: bool = False, package: bool = True,
               sandbox: bool = True) -> tuple[int, Report]:
    report = Report(dry_run=dry_run)
    deferred = update_package(report) if package else False
    candidates = HOSTS if not hosts or "auto" in hosts else [host for host in HOSTS if host in hosts]
    found = []
    for host in candidates:
        if host == "antigravity" and deferred:
            # The Antigravity plugin is copied from the running package, which the
            # deferred Windows reinstall is about to replace; installing it now would
            # pair the new executable with the old plugin files. Defer the whole step
            # to the post-reinstall `--no-package` run instead.
            if _antigravity_installed(config):
                found.append(host)
                report.add_todo(
                    "Antigravity: after reinstalling the csa package above, run `csa update --no-package --host antigravity` "
                    "so its plugin is installed from the new package, not this running one.")
            continue
        if update_plugin(config, host, report):
            found.append(host)
    if "claude" in candidates and ("claude" in found or _claude_settings_need_cleanup(config)):
        sync_claude_sandbox_hooks(config, report)
        sync_relay_inbox_rule(config, report)
    if not dry_run:
        try:
            report.done += shared_context.refresh(config)
        except (OSError, ValueError) as exc:
            report.failed.append(f"Shared context: {exc}")
    if not found and not any("couldn't check whether" in line for line in report.failed):
        # With an unknown-check failure the plugin may well be installed; saying no
        # host has it (beside that failure) would contradict the failure line.
        report.unchanged.append("No host has the cli-subagents plugin installed. Run `csa setup` to install it.")
    ensure_sandbox(config, report, sandbox)
    return (1 if report.failed else 0), report
