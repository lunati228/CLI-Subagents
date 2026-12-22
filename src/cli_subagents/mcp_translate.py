"""Share the MCP servers of a Claude Code session with workers of other CLIs.

Research (2026-10-16; read for the mapping only, no code copied)
-----------------------------------------------------------------
* Codex config reference, https://developers.openai.com/codex/config-reference
  (now https://learn.chatgpt.com/docs/config-file/config-reference): stdio servers take
  `command`, `args`, `env`, `env_vars`, `cwd`; streamable-HTTP servers take `url`,
  `bearer_token_env_var`, `http_headers`, `env_http_headers`; both take `enabled`,
  `startup_timeout_sec`, `tool_timeout_sec`. `env_vars` names variables Codex forwards
  from its own environment to the server. There is no SSE transport.
* Checked against codex-cli 0.162.1 with `codex mcp get <name> --json` and `-c` overrides:
  `env_vars`, `cwd`, `bearer_token_env_var`, `http_headers` and `env_http_headers` all load.
  `codex mcp add --help` offers only `--env`, `--url`, `--bearer-token-env-var`.
* rulesync (dyoshikawa/rulesync, MIT), src/features/mcp/codexcli-mcp.ts: maps `headers` to
  `http_headers` for URL servers only; moves `Authorization: Bearer ${VAR}` to
  `bearer_token_env_var` and `Header: ${VAR}` to `env_http_headers`; drops `env` on URL
  servers; renames `httpUrl` to `url`; converts ms timeouts to seconds. It converts files
  at rest (`${VAR}` stays a reference). We convert resolved values for one job, so values
  travel through the Codex process environment instead of the command line.
* caam and similar account switchers only swap login files; none translates MCP config.
* Claude Code MCP scopes, https://code.claude.com/docs/en/mcp: user and local servers live in
  `~/.claude.json`, project servers in `.mcp.json` (need approval), plugin servers in the
  plugin's `.mcp.json`; `${VAR}` and `${VAR:-default}` are expanded in command, args, env,
  url and headers.

Design
------
`collect_servers` gathers what the Claude session would use for a folder, expands `${VAR}`,
and drops our own server and servers it can't resolve. `to_codex` turns them into `-c`
overrides plus extra environment for the Codex process, and `to_agy` into Antigravity's
`mcpServers` JSON shape. Both return warnings for what they leave out. Values of `env` and
headers are never written into the overrides: Codex forwards them by variable name.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import tomllib
from typing import Any

from cli_subagents.config import _toml_string
from cli_subagents.fsutil import read_json, same_path

# Server names that are this tool's own; Codex and Claude runs already handle them.
SELF_NAMES = {"cli-subagents", "cli_subagents", "csa-parent", "csa_parent"}
SELF_COMMANDS = {"csa", "csa.exe", "cli-subagents-mcp", "cli-subagents-mcp.exe"}
BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
SECRET_FLAG_RE = re.compile(r"(?i)(token|secret|passw(or)?d|api[-_]?key|bearer|authorization|credential|header)")
SECRET_VALUE_RE = re.compile(r"(?i)(?:(?:^|\s)(?:bearer|basic)\s+\S|(?:authorization|x-api-key|api-key)\s*:)")
# A password, or for http also a lone token before the "@" (ssh://git@host names no secret).
URL_CREDENTIALS_RE = re.compile(r"(?i)://[^/\s:@]*:[^/\s@]+@|https?://[^/\s?#]+@")
URL_QUERY_RE = re.compile(r"://\S+\?")
ASSIGNMENT_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=[\s\S]")  # NAME=value, as in `docker run -e NAME=value`
SAFE_ARG_ENV_VARS = {"HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "TEMP", "TMP", "PWD"}
# Variables a server's `env` must not set on the Codex process.
PROTECTED_ENV_PREFIXES = ("CODEX_", "CLI_SUBAGENTS_", "OPENAI_")
# Windows environment variable names are case-insensitive; a plain dict copy of
# os.environ loses that, so lookups on Windows fall back to a case-insensitive scan.
_CASE_INSENSITIVE_ENV = os.name == "nt"


def _env_get(environ: dict[str, str], name: str) -> str | None:
    if name in environ:
        return environ[name]
    if _CASE_INSENSITIVE_ENV:
        lowered = name.lower()
        for key, value in environ.items():
            if key.lower() == lowered:
                return value
    return None


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path.replace("/", os.sep)))


# Collecting ---------------------------------------------------------------


@dataclass
class Collected:
    servers: dict[str, dict[str, Any]] = field(default_factory=dict)  # name -> Claude-shaped entry, `${VAR}` expanded
    warnings: list[str] = field(default_factory=list)
    expanded_arg_vars: dict[str, set[str]] = field(default_factory=dict)  # server -> env var names expanded into command/args, or secret ones into url/cwd


def _expand(
    value: Any, environ: dict[str, str], extra: dict[str, str], missing: set[str],
    used_env: set[str] | None = None,
) -> Any:
    if isinstance(value, str):
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            extra_found = _env_get(extra, name)
            if extra_found is not None:
                return extra_found
            found = _env_get(environ, name)
            if found is not None:
                if used_env is not None:
                    used_env.add(name)
                return found
            if match.group(2) is not None:
                return match.group(2)
            missing.add(name)
            return match.group(0)

        return ENV_REF_RE.sub(replace, value)
    if isinstance(value, list):
        return [_expand(item, environ, extra, missing, used_env) for item in value]
    if isinstance(value, dict):
        return {key: _expand(item, environ, extra, missing, used_env) for key, item in value.items()}
    return value


PYTHON_BIN_RE = re.compile(r"^py(?:thon(?:\d+(?:\.\d+)*)?w?)?(?:\.exe)?$", re.IGNORECASE)
PYTHON_OPT_WITH_ARG = {"-W", "-X", "--check-hash-based-pycs"}
CSA_MODULES = {"cli_subagents", "cli_subagents.cli", "cli_subagents.__main__", "cli_subagents.mcp_server"}


def is_csa_command(command: str, args: list[str]) -> bool:
    """True when `(command, args)` invokes CLI Subagents' own executable or Python MCP entry point."""

    cmd = Path(command).name.lower()
    if cmd in SELF_COMMANDS:
        return True
    if PYTHON_BIN_RE.fullmatch(cmd):
        index = 0
        while index < len(args):
            token = args[index]
            if token == "-m":
                if index + 1 >= len(args):
                    return False
                module = args[index + 1]
                rest = args[index + 2:]
                if module == "cli_subagents.mcp_server":
                    return True
                return module in CSA_MODULES and (not rest or rest[0] == "mcp")
            if token.startswith("-m") and len(token) > 2:
                module = token[2:]
                rest = args[index + 1:]
                if module == "cli_subagents.mcp_server":
                    return True
                return module in CSA_MODULES and (not rest or rest[0] == "mcp")
            if token in ("-c", "--"):
                return False
            if token in PYTHON_OPT_WITH_ARG:
                index += 2
                continue
            if token.startswith("-"):
                index += 1
                continue
            parts = [part.lower() for part in Path(token).parts]
            return len(parts) >= 2 and parts[-2] == "cli_subagents" and parts[-1] in ("__main__.py", "mcp_server.py")
    return False


def _is_self(name: str, server: dict[str, Any]) -> bool:
    command = str(server.get("command") or "")
    args = server.get("args")
    args = [str(item) for item in args] if isinstance(args, list) else []
    normalized = _safe_name(name).lower()
    lower = name.lower()
    return (
        lower in SELF_NAMES
        or normalized in SELF_NAMES
        or lower.endswith(":cli-subagents")
        or normalized.endswith("_cli_subagents")
        or is_csa_command(command, args)
    )


def _state_servers(primary: Path, cwd: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """(user servers, local servers for cwd, the cwd's project state) from the primary's `.claude.json`."""

    from cli_subagents.runtimes.claude import _state_files  # the files claude.py reads for its own workers

    user: dict[str, Any] = {}
    local: dict[str, Any] = {}
    project_state: dict[str, Any] = {}
    wanted = _norm(cwd)
    for path in _state_files(primary):
        state = read_json(path, {}) or {}
        if not isinstance(state, dict):
            continue
        if isinstance(state.get("mcpServers"), dict):
            user.update(state["mcpServers"])
        projects = state.get("projects")
        if isinstance(projects, dict):
            for key, project in projects.items():
                if isinstance(project, dict) and _norm(str(key)) == wanted:
                    project_state.update(project)
                    if isinstance(project.get("mcpServers"), dict):
                        local.update(project["mcpServers"])
    return user, local, project_state


def _project_folders(cwd: str) -> list[Path]:
    """The folder and its parents up to the repository root, nearest first."""

    found: list[Path] = []
    for current in (Path(cwd), *Path(cwd).parents):
        found.append(current)
        if (current / ".git").exists():
            break
    return found


def _project_mcp_files(cwd: str) -> list[Path]:
    """`.mcp.json` files from the folder up to the repository root, nearest first."""

    return [folder / ".mcp.json" for folder in _project_folders(cwd) if (folder / ".mcp.json").is_file()]


def _agy_workspace_mcp_files(cwd: str) -> list[Path]:
    """Workspace `.agents/mcp_config.json` files: the folder up to the repository root, nearest first.

    Mirrors the Codex project-config walk: with no repository root, only the
    folder itself applies.
    """

    folder = Path(cwd)
    found: list[Path] = []
    for current in (folder, *folder.parents):
        candidate = current / ".agents" / "mcp_config.json"
        if candidate.is_file():
            found.append(candidate)
        if (current / ".git").exists():
            return found
    own = folder / ".agents" / "mcp_config.json"
    return [own] if own.is_file() else []


def _normalized_workspace(path: str | Path) -> str:
    return os.path.normcase(str(Path(path).expanduser().resolve()))


def _agy_trusted_workspaces(root: Path) -> set[str]:
    """Normalized roots in agy's `trustedWorkspaces` setting; empty when absent or unreadable.

    The settings file is `<gemini root>/antigravity-cli/settings.json` — the
    same path the adapter writes (adapters/antigravity/scripts/bootstrap_local.py
    default `--agy-settings`; settings_guard.py reads/writes the
    `trustedWorkspaces` list there). Fail closed: any doubt means no trust.
    """

    data = read_json(root / "antigravity-cli" / "settings.json", {})
    if not isinstance(data, dict):
        return set()
    trusted = data.get("trustedWorkspaces")
    if not isinstance(trusted, list):
        return set()
    return {_normalized_workspace(item) for item in trusted if isinstance(item, str) and item.strip()}


def _agy_workspace_trusted(path: Path, trusted: set[str]) -> bool:
    """True when a `.agents/mcp_config.json` file's project root is trusted."""
    return _normalized_workspace(path.parent.parent) in trusted


def _servers_of(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    inner = data.get("mcpServers")
    if isinstance(inner, dict):
        return inner
    # A plugin's .mcp.json may list the servers at the top level.
    return {key: value for key, value in data.items() if isinstance(value, dict) and ("command" in value or "url" in value)}


def _plugin_servers(primary: Path, disabled: set[str]) -> dict[str, tuple[dict[str, Any], dict[str, str]]]:
    """Servers of enabled user-scope plugins, named `<plugin>_<server>`, with the variables to expand.

    Claude Code lists a plugin's server as `plugin:<plugin>:<server>` when the user turns it off.
    """

    settings = read_json(primary / "settings.json", {}) or {}
    enabled = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    installed = (read_json(primary / "plugins" / "installed_plugins.json", {}) or {}).get("plugins") or {}
    result: dict[str, tuple[dict[str, Any], dict[str, str]]] = {}
    if not isinstance(enabled, dict) or not isinstance(installed, dict):
        return result
    for plugin_id, on in enabled.items():
        if on is not True:
            continue
        entries = [entry for entry in installed.get(plugin_id) or [] if isinstance(entry, dict) and entry.get("scope", "user") == "user"]
        root = next((entry.get("installPath") for entry in entries if entry.get("installPath")), None)
        if not root or not Path(root).is_dir():
            continue  # claude.py already warns about a missing plugin folder for its own workers
        plugin = str(plugin_id).split("@")[0]
        manifest = read_json(Path(root) / ".claude-plugin" / "plugin.json", {}) or read_json(Path(root) / "plugin.json", {}) or {}
        servers: dict[str, Any] = {}
        inline = manifest.get("mcpServers") if isinstance(manifest, dict) else None
        if isinstance(inline, dict):
            servers.update(inline)
        elif isinstance(inline, str) and (Path(root) / inline).is_file():
            servers.update(_servers_of(read_json(Path(root) / inline, {})))
        if not servers:
            servers.update(_servers_of(read_json(Path(root) / ".mcp.json", {})))
        for name, server in servers.items():
            if isinstance(server, dict) and f"plugin:{plugin}:{name}" not in disabled:
                result[f"{plugin}_{name}"] = (server, {"CLAUDE_PLUGIN_ROOT": str(root)})
    return result


def collect_servers(primary: Path, cwd: str, environ: dict[str, str] | None = None) -> Collected:
    """The MCP servers a Claude Code session in `cwd` uses, as Claude-shaped entries.

    Order of precedence, like Claude Code: local, then project (`.mcp.json`, only the
    ones the user approved), then user, then plugins. claude.ai connectors are
    account-bound and never listed here. Our own server is dropped.
    """

    environ = dict(os.environ if environ is None else environ)
    result = Collected()
    user, local, project_state = _state_servers(primary, cwd)
    # A rejection counts wherever Claude Code keeps it, the project's own settings included. An approval
    # there doesn't: a repository must not approve its own servers.
    project_layers = [
        data for folder in _project_folders(cwd) for name in ("settings.json", "settings.local.json")
        if isinstance((data := read_json(folder / ".claude" / name, {})), dict)
    ]
    settings_layers = [
        data for path in (primary / "settings.json", primary / "settings.local.json")
        if isinstance((data := read_json(path, {})), dict)
    ]
    disabled = {str(item) for item in project_state.get("disabledMcpServers") or []}
    for layer in [*settings_layers, *project_layers]:
        disabled.update(str(item) for item in layer.get("disabledMcpServers") or [])

    candidates: dict[str, tuple[dict[str, Any], dict[str, str]]] = {}
    for name, server in _plugin_servers(primary, disabled).items():
        candidates[name] = server
    for name, server in user.items():
        if isinstance(server, dict):
            candidates[str(name)] = (server, {})
    approve_all = any(layer.get("enableAllProjectMcpServers") is True for layer in [project_state, *settings_layers])
    approved = {str(item) for item in project_state.get("enabledMcpjsonServers") or []}
    rejected = {str(item) for item in project_state.get("disabledMcpjsonServers") or []}
    for layer in settings_layers:
        approved.update(str(item) for item in layer.get("enabledMcpjsonServers") or [])
    for layer in [*settings_layers, *project_layers]:
        rejected.update(str(item) for item in layer.get("disabledMcpjsonServers") or [])
    for path in reversed(_project_mcp_files(cwd)):  # nearest file wins
        for name, server in _servers_of(read_json(path, {})).items():
            if not isinstance(server, dict) or str(name) in rejected or str(name) in disabled:
                continue
            if approve_all or str(name) in approved:
                candidates[str(name)] = (server, {})
            else:
                result.warnings.append(f"MCP server '{name}' from {path.name} is not approved in Claude Code; not shared")
    for name, server in local.items():
        if isinstance(server, dict):
            candidates[str(name)] = (server, {})

    for name, (server, extra) in candidates.items():
        if name in disabled or _is_self(name, server):
            continue
        missing: set[str] = set()
        arg_vars: set[str] = set()
        expanded = {}
        for field_name, field_value in server.items():
            used: set[str] = set()
            expanded[field_name] = _expand(field_value, environ, extra, missing, used)
            if field_name in ("command", "args"):
                arg_vars |= used
            elif field_name in ("url", "cwd"):  # often a plain host or folder, so only a secret's name counts
                arg_vars |= {variable for variable in used if SECRET_FLAG_RE.search(variable)}
        if missing:
            result.warnings.append(f"MCP server '{name}' skipped: it needs unset variable(s) {', '.join(sorted(missing))}")
            continue
        result.servers[name] = expanded
        if arg_vars:
            result.expanded_arg_vars[name] = arg_vars
    return result


def collect_native_servers(host: str, primary: Path, cwd: str, environ: dict[str, str] | None = None) -> Collected:
    """Parent settings in the common shape used by the runtime translators.

    Read only MCP configuration, never login files or provider credentials.
    Claude's scope/approval rules remain in collect_servers.
    """

    if host == "claude":
        return collect_servers(primary, cwd, environ)
    source_env = dict(os.environ if environ is None else environ)
    result = Collected()
    candidates: dict[str, Any] = {}
    if host == "codex":
        from cli_subagents.runtimes.codex import config_files

        for path in config_files(primary, cwd, trusted_only=True):
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8-sig")).get("mcp_servers") or {}
                if isinstance(data, dict):
                    for name, entry in data.items():
                        if isinstance(entry, dict):
                            # Config layers can override one field of a server.
                            candidates[name] = {**candidates.get(name, {}), **entry}
            except (OSError, UnicodeError, ValueError):
                result.warnings.append(f"could not read parent MCP settings from {path.name}")
    elif host == "antigravity":
        root = primary.parent if primary.name == "antigravity-cli" else primary
        # Fail closed on workspace files, like Codex trust levels and Claude
        # approvals: a workspace `.agents/mcp_config.json` is repo-controlled,
        # so only workspaces listed in agy's `trustedWorkspaces` setting are
        # shared. Each workspace file is gated by its own project root; the
        # global file (the user's own config) is always kept.
        # Global file first, then workspace files farthest to nearest; a nearer
        # file overrides one field of a server at a time, like the Codex layers.
        trusted = _agy_trusted_workspaces(root)
        layers = [root / "config" / "mcp_config.json"]
        for path in reversed(_agy_workspace_mcp_files(cwd)):
            if _agy_workspace_trusted(path, trusted):
                layers.append(path)
            else:
                result.warnings.append(
                    f"workspace MCP settings from {path.parent.parent} not shared: "
                    "the workspace is not in Antigravity trustedWorkspaces"
                )
        for path in layers:
            for name, entry in _servers_of(read_json(path, {})).items():
                if isinstance(entry, dict):
                    candidates[str(name)] = {**candidates.get(str(name), {}), **entry}
    else:
        return result
    for name, original in candidates.items():
        if not isinstance(original, dict) or original.get("enabled") is False or original.get("disabled") is True:
            continue
        server = dict(original)
        if host == "codex":
            missing = []
            env = {}
            for key in _string_list(server.get("env_vars")):
                found = _env_get(source_env, key)
                if found is not None:
                    env[key] = found
                else:
                    missing.append(key)
            env.update(_string_map(server.get("env")))
            if env:
                server["env"] = env
            headers = _string_map(server.get("http_headers"))
            for header, variable in _string_map(server.get("env_http_headers")).items():
                found = _env_get(source_env, variable)
                if found is not None:
                    headers[header] = found
                else:
                    missing.append(variable)
            token = server.get("bearer_token_env_var")
            if token:
                found = _env_get(source_env, str(token))
                if found is not None:
                    headers["Authorization"] = "Bearer " + found
                else:
                    missing.append(str(token))
            if missing:
                result.warnings.append(f"MCP server '{name}' skipped: it needs unset variable(s) {', '.join(sorted(set(missing)))}")
                continue
            if headers:
                server["headers"] = headers
        elif server.get("serverUrl"):
            server["url"] = server.pop("serverUrl")
        if _is_self(str(name), server):
            continue
        result.servers[str(name)] = server
    return result


# Shared helpers -----------------------------------------------------------


def _transport(server: dict[str, Any]) -> str | None:
    kind = str(server.get("type") or "").lower()
    if kind in ("", "stdio"):
        if server.get("command"):
            return "stdio"
        return "http" if server.get("url") and not kind else None
    if kind in ("http", "streamable-http", "streamable_http"):
        return "http"
    return kind  # sse, ws, ...


def _string_list(value: Any) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _string_map(value: Any) -> dict[str, str]:
    return {str(key): str(item) for key, item in value.items()} if isinstance(value, dict) else {}


def _private_variables(expanded_vars: set[str] | None) -> str | None:
    private_vars = sorted(var for var in (expanded_vars or set()) if var.upper() not in SAFE_ARG_ENV_VARS)
    return f"arguments expand environment variable(s) {', '.join(private_vars)}" if private_vars else None


def _secret_in_args(args: list[str], expanded_vars: set[str] | None = None) -> str | None:
    """A reason when an argument looks like it carries a credential (it would show on the command line)."""

    if reason := _private_variables(expanded_vars):
        return reason
    previous_flag = False
    for arg in args:
        if URL_CREDENTIALS_RE.search(arg):
            return "an argument contains a URL with a password"
        if URL_QUERY_RE.search(arg):
            return "an argument contains a URL with a query string"
        if SECRET_VALUE_RE.search(arg):
            return "an argument carries an authorization or bearer header"
        if arg.startswith("-") and "=" in arg:
            flag, _, value = arg.partition("=")
            if (SECRET_FLAG_RE.search(flag) or flag == "-H") and value:
                return f"argument {flag} carries a value"
        assignment = ASSIGNMENT_RE.match(arg)
        if assignment and SECRET_FLAG_RE.search(assignment[1]):
            return f"argument {assignment[1]} carries a value"
        if previous_flag and not arg.startswith("-"):
            return "a credential or header flag is followed by a value"
        previous_flag = (arg == "-H") or (arg.startswith("-") and "=" not in arg and bool(SECRET_FLAG_RE.search(arg)))
    return None


def _toml(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_toml_string(str(k))} = {_toml(v)}" for k, v in value.items()) + "}"
    return _toml_string(str(value))


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


# Codex --------------------------------------------------------------------


@dataclass
class CodexServers:
    overrides: list[str] = field(default_factory=list)  # `-c key=value` argv parts
    env: dict[str, str] = field(default_factory=dict)  # variables to add to the Codex process
    names: list[str] = field(default_factory=list)  # servers that were passed on
    warnings: list[str] = field(default_factory=list)


def to_codex(
    servers: dict[str, dict[str, Any]],
    taken: set[str],
    base_env: dict[str, str],
    *,
    expanded_arg_vars: dict[str, set[str]] | None = None,
) -> CodexServers:
    """`-c` overrides and process environment that give a Codex worker these servers.

    `taken` holds server names the user's Codex config already defines; those win.
    `base_env` is the worker's environment before our additions. Secrets (`env` values,
    header values, bearer tokens) go into `CodexServers.env`, never into the overrides;
    stdio servers receive them through `env_vars`, HTTP servers through
    `bearer_token_env_var` and `env_http_headers`.
    """

    out = CodexServers()
    claimed = {_safe_name(name).lower() for name in taken} | {name.lower() for name in taken} | {
        _safe_name(name).lower() for name in SELF_NAMES
    } | {name.lower() for name in SELF_NAMES}
    process_env = {key.upper(): value for key, value in base_env.items()}
    arg_vars_map = expanded_arg_vars or {}
    for index, (original, server) in enumerate(servers.items()):
        name = _safe_name(original)
        skip = _codex_one(out, index, original, name, server, claimed, process_env, arg_vars_map.get(original))
        if skip:
            out.warnings.append(f"MCP server '{original}' not shared with Codex: {skip}")
    return out


def _codex_one(
    out: CodexServers, index: int, original: str, name: str, server: dict[str, Any],
    claimed: set[str], process_env: dict[str, str], expanded_vars: set[str] | None = None,
) -> str | None:
    if name.lower() in claimed:
        return None  # already in the user's Codex config (or earlier in this list): theirs wins, nothing to report
    transport = _transport(server)
    prefix = f"mcp_servers.{name}"
    overrides: list[str] = []
    env: dict[str, str] = {}
    if transport == "stdio":
        command = str(server["command"])
        args = _string_list(server.get("args"))
        reason = _secret_in_args(args, expanded_vars)
        if reason:
            return f"{reason}; it would be visible on the command line"
        overrides += [f"{prefix}.command={_toml(command)}"]
        if args:
            overrides.append(f"{prefix}.args={_toml(args)}")
        if server.get("cwd"):
            overrides.append(f"{prefix}.cwd={_toml(server['cwd'])}")
        names: list[str] = []
        for key, value in _string_map(server.get("env")).items():
            upper = key.upper()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or upper.startswith(PROTECTED_ENV_PREFIXES):
                return f"its env variable {key} can't be passed to a Codex worker"
            current = {**process_env, **{k.upper(): v for k, v in out.env.items()}, **{k.upper(): v for k, v in env.items()}}
            if upper in current and current[upper] != value:
                return f"its env variable {key} clashes with another value in the worker's environment"
            env[key] = value
            names.append(key)
        if names:
            overrides.append(f"{prefix}.env_vars={_toml(names)}")
    elif transport == "http":
        url = str(server.get("url") or "")
        if not url:
            return "no url"
        if URL_CREDENTIALS_RE.search(url) or "?" in url or _private_variables(expanded_vars):
            return "its url carries credentials or a query string that would be visible on the command line"
        if server.get("headersHelper"):
            return "it uses headersHelper"
        overrides.append(f"{prefix}.url={_toml(url)}")
        safe = re.sub(r"[^A-Za-z0-9]", "_", name).upper()
        env_headers: dict[str, str] = {}
        for position, (header, value) in enumerate(_string_map(server.get("headers")).items()):
            variable = f"CSA_MCP_{index}_{safe}_{position}"
            bearer = re.fullmatch(r"(?i)bearer\s+(\S+)", value) if header.lower() == "authorization" else None
            if bearer:
                variable = f"CSA_MCP_{index}_{safe}_TOKEN"
                env[variable] = bearer.group(1)
                overrides.append(f"{prefix}.bearer_token_env_var={_toml(variable)}")
            else:
                env[variable] = value
                env_headers[header] = variable
        if env_headers:
            overrides.append(f"{prefix}.env_http_headers={_toml(env_headers)}")
    else:
        return f"transport '{transport or 'unknown'}' isn't supported by Codex (stdio and streamable HTTP only)"
    claimed.add(name.lower())
    out.names.append(name)
    out.env.update(env)
    out.overrides += [part for override in overrides for part in ("-c", override)]
    return None


# Antigravity --------------------------------------------------------------


def to_agy(servers: dict[str, dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """The `mcpServers` object for Antigravity's mcp_config.json: command/args/env/cwd, or serverUrl/headers.

    agy's MCP page documents one `serverUrl` key for both streamable HTTP and SSE servers.

    The file lives in the job's folder, so values are written as they are.
    """

    result: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    for name, server in servers.items():
        transport = _transport(server)
        if transport == "stdio":
            entry: dict[str, Any] = {"command": str(server["command"]), "args": _string_list(server.get("args"))}
            if server.get("env"):
                entry["env"] = _string_map(server["env"])
            if server.get("cwd"):
                entry["cwd"] = str(server["cwd"])  # agy's mcp_config.json takes cwd (antigravity.google/docs/mcp)
        elif transport in ("http", "sse") and server.get("url"):
            if server.get("headersHelper"):
                warnings.append(f"MCP server '{name}' not shared with Antigravity: it uses headersHelper")
                continue
            entry = {"serverUrl": str(server["url"])}
            if server.get("headers"):
                entry["headers"] = _string_map(server["headers"])
        else:
            warnings.append(f"MCP server '{name}' not shared with Antigravity: transport '{transport or 'unknown'}' not supported")
            continue
        result[name] = entry
    return result, warnings


# OpenCode -----------------------------------------------------------------


@dataclass
class OpenCodeServers:
    servers: dict[str, dict[str, Any]] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def to_opencode(servers: dict[str, dict[str, Any]]) -> OpenCodeServers:
    """Translate to v2's `mcp.servers`, keeping private values in the environment.

    OpenCode expands `{env:NAME}` in its inline config. Disable Code Mode so parent
    messaging and the other MCP tools remain directly callable by the worker.
    """

    out = OpenCodeServers()
    for index, (name, server) in enumerate(servers.items()):
        if server.get("enabled_tools") is not None or bool(server.get("disabled_tools")):
            out.warnings.append(
                f"MCP server '{name}' not shared with OpenCode: per-tool restrictions "
                "(enabled_tools/disabled_tools) cannot be enforced in OpenCode"
            )
            continue
        transport = _transport(server)
        entry: dict[str, Any] = {"codemode": False}
        values: dict[str, str] = {}

        def reference(value: str) -> str:
            variable = f"CSA_OPENCODE_MCP_{index}_{len(values)}"
            values[variable] = value
            return "{env:" + variable + "}"

        if transport == "stdio":
            entry.update(type="local", command=[str(server["command"]), *_string_list(server.get("args"))])
            # Arguments can themselves contain tokens. Config substitution avoids
            # writing them to a job config or placing them on csa's command line.
            entry["command"] = [reference(value) for value in entry["command"]]
            if server.get("env"):
                entry["environment"] = {key: reference(value) for key, value in _string_map(server["env"]).items()}
            if server.get("cwd"):
                entry["cwd"] = str(server["cwd"])
        elif transport in ("http", "sse") and server.get("url") and not server.get("headersHelper"):
            entry.update(type="remote", url=reference(str(server["url"])))
            if server.get("headers"):
                entry["headers"] = {key: reference(value) for key, value in _string_map(server["headers"]).items()}
        else:
            reason = "headersHelper is unsupported" if server.get("headersHelper") else f"transport '{transport or 'unknown'}' is unsupported"
            out.warnings.append(f"MCP server '{name}' not shared with OpenCode: {reason}")
            continue
        out.servers[name] = entry
        out.env.update(values)
    return out
