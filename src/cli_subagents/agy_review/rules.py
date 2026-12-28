"""Fixed rules: decide what they can, hand the rest to the reviewer.

`decide(tool_call, payload, context)` returns a Verdict:

    approve  the gate answers auto_approve (no model call)
    deny     the gate answers deny; the reason goes back to the agent
    review   the reviewer decides (or, with reviewer = "off", the gate denies)

Tool names and argument names are the ones agy 1.3.6 sends to PreToolUse hooks
(checked live): view_file{AbsolutePath}, write_to_file{TargetFile},
run_command{CommandLine, Cwd, BypassSandbox}, call_mcp_tool{ServerName, ToolName,
Arguments}, list_dir{DirectoryPath}, grep_search{SearchPath}, find_by_name{SearchDirectory}.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
from typing import Any, Iterable

from . import commands, paths

READ_TOOLS = {"view_file", "list_dir", "find_by_name", "grep_search", "read_file", "read_many_files", "view_file_outline",
              "view_code_item", "codebase_search", "search_files"}
WRITE_TOOLS = {"write_to_file", "replace_file_content", "multi_replace_file_content", "sed_file", "notebook_edit",
               "write_file", "edit_file", "create_file", "delete_file", "mkdir"}
# Read tools that open many files when they are given a folder. The others show one file, or list the folder.
SEARCH_TOOLS = {"grep_search", "codebase_search", "search_files", "read_many_files"}
COMMAND_TOOLS = {"run_command"}
# Tools that only touch agy's own UI state, wait, ask, search the web or look at an already open page.
SAFE_TOOLS = {
    "finish", "wait", "wait_5_seconds", "ask_question", "list_permissions", "manage_task", "update_steps",
    "command_status",
    "search_web", "generate_image", "list_resources", "search_marketplace", "list_plugin_accounts",
    "define_subagent", "invoke_subagent", "manage_subagents", "list_browser_pages", "read_browser_page",
    "browser_get_dom", "capture_browser_screenshot", "capture_browser_console_logs", "browser_list_network_requests",
    "browser_get_network_request",
}
# The agent asking agy for a permission: in a headless run that would end the run, so the gate answers instead.
PERMISSION_TOOLS = {"ask_permission", "ask_custom_permission"}
PATH_KEYS = {"absolutepath", "targetfile", "directorypath", "searchdirectory", "searchpath", "path", "paths", "file",
             "files", "filepath", "directory", "notebookpath", "targetpath", "sourcepath", "destinationpath"}


@dataclass
class Verdict:
    action: str  # approve | deny | review
    reason: str
    quiet: bool = False  # routine approval: logged, not shown in the live view
    why: str = ""  # for the reviewer: why the rules couldn't decide
    offline: bool = False  # the approval holds only for a sandboxed run without any network
    risky: bool = False  # a review because the action looks dangerous, not only because it is unknown


def approve(reason: str, quiet: bool = False) -> Verdict:
    return Verdict("approve", reason, quiet)


def deny(reason: str) -> Verdict:
    return Verdict("deny", reason)


def review(why: str, *, risky: bool = False) -> Verdict:
    return Verdict("review", "", why=why, risky=risky)


class Scope:
    """Where this job may read and write, from the context and the hook payload."""

    def __init__(self, context: dict[str, Any], payload: dict[str, Any]) -> None:
        listed = [str(item) for item in context.get("workspaces") or [] if item]
        self.workspaces = [os.path.normpath(paths.resolve(item)) for item in listed] + [os.path.normpath(item) for item in listed]
        art = str(payload["artifactDirectoryPath"]) if payload.get("artifactDirectoryPath") else ""
        if art and not paths.network_path(art):
            self.artifacts = list(dict.fromkeys([os.path.normpath(art), os.path.normpath(paths.resolve(art))]))
        else:
            self.artifacts = [os.path.normpath(art)] if art else []
        self.read_paths = [os.path.normpath(str(item)) for item in context.get("read_paths") or [] if item]
        self.read_paths += [os.path.normpath(paths.resolve(str(item))) for item in context.get("read_paths") or [] if item]
        self.agent_home = str(context.get("agent_home") or "")
        raw_agent_homes = [
            home for home in dict.fromkeys([self.agent_home, *(str(item) for item in context.get("agent_homes") or [])])
            if home
        ]
        self.agent_homes = list(dict.fromkeys(
            form for home in raw_agent_homes
            for form in (os.path.normpath(home), os.path.normpath(paths.resolve(home)))
        ))
        self.user_home = str(context.get("user_home") or "")
        self.homes = list(dict.fromkeys(
            form for home in [*raw_agent_homes, self.user_home] if home
            for form in (os.path.normpath(home), os.path.normpath(paths.resolve(home)))
        ))
        self.protected = list(dict.fromkeys(
            form for item in context.get("protected_paths") or [] if item
            for form in (os.path.normpath(str(item)), os.path.normpath(paths.resolve(str(item))))
        ))
        self.write_protected = list(dict.fromkeys(
            form for item in context.get("write_protected_paths") or [] if item
            for form in (os.path.normpath(str(item)), os.path.normpath(paths.resolve(str(item))))
        ))
        self.secrets = list(dict.fromkeys(
            form for item in context.get("secret_paths") or [] if item
            for form in (os.path.normpath(str(item)), os.path.normpath(paths.resolve(str(item))))
        ))
        self.gitdirs = paths.gitdir_roots(listed)
        self.access = str(context.get("access") or "read")
        self.sandbox = context.get("sandbox") is True
        # csa's own sandbox denies every secret file it finds in the workspace, however a command names it.
        self.secrets_hidden = context.get("secrets_hidden") is True
        self.trusted_mcp = {str(item) for item in context.get("trusted_mcp_servers") or []}
        self.base = self.workspaces[0] if self.workspaces else os.getcwd()

    def check(self, value: str, base: str | None = None) -> tuple[str, str | None]:
        """(resolved path, secret reason or None)."""

        normal, resolved, reason = paths.check(value, base=base or self.base, homes=self.homes,
                                               trusted=[*self.workspaces, *self.artifacts, *self.read_paths])
        if reason is None and any(paths.inside_any(form, self.secrets) for form in (normal, resolved)):
            reason = "it is an agent login or service credential"
        if reason is None:
            for form in (normal, resolved):
                # The worker's own home may lie inside a protected folder (CLI Subagents keeps it there);
                # inside it the normal rules apply: skills and plans are fine, logins and keys are not.
                if paths.inside_any(form, self.protected) and not paths.inside_any(form, self.agent_homes):
                    reason = "it is private runtime state (jobs, other accounts, configuration)"
                    break
        return resolved, reason

    def short_name(self, value: str, base: str | None = None) -> str | None:
        """DOS 8.3 short-name review reason (never opens network paths), or None."""

        trusted = [*self.workspaces, *self.artifacts, *self.read_paths]
        if paths.network_path(value):
            return None
        raw = paths._join_raw(value, base or self.base, self.homes[0] if self.homes else None)
        normal = os.path.normpath(raw)
        if paths.network_path(raw) or paths.network_path(normal) or paths.link_targets_network(raw, trusted=trusted):
            return None
        return paths.short_name_check(normal, paths.resolve(raw), base=base or self.base)

    def readable(self, resolved: str) -> bool:
        return paths.inside_any(resolved, [*self.workspaces, *self.artifacts, *self.read_paths])

    def writable(self, resolved: str) -> bool:
        return paths.inside_any(resolved, self.workspaces)

    def in_artifacts(self, resolved: str) -> bool:
        return paths.inside_any(resolved, self.artifacts)

    def deletable(self, path: str) -> bool:
        """Inside a workspace, or below the worker's own scratch folder (its notes and scripts).

        The scratch folder itself is agy's live conversation state, so deleting it stays outside.
        """

        if self.writable(path):
            return True
        def fold(value: str) -> str:
            return paths._fold(os.path.normpath(value)).rstrip("/")

        return any(root and paths.inside(path, root) and fold(path) != fold(root) for root in self.artifacts)


def path_args(args: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key, value in args.items():
        if key.lower() not in PATH_KEYS:
            continue
        if isinstance(value, str) and value.strip():
            found.append(value)
        elif isinstance(value, list):
            found += [item for item in value if isinstance(item, str) and item.strip()]
    return found


def _unreadable_path(args: dict[str, Any]) -> bool:
    """Whether a path argument holds something other than text, which path_args leaves out."""

    return any(not all(isinstance(item, str) for item in (value if isinstance(value, list) else [value]))
               for key, value in args.items() if key.lower() in PATH_KEYS and value is not None)


def _truthy(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().strip('"').lower() == "true")


def _tool_args(tool_call: dict[str, Any]) -> dict[str, Any]:
    args = tool_call.get("args")
    return args if isinstance(args, dict) else {}


def decide(tool_call: dict[str, Any], payload: dict[str, Any], context: dict[str, Any]) -> Verdict:
    name = str(tool_call.get("name") or "")
    args = _tool_args(tool_call)
    scope = Scope(context, payload)

    if name in PERMISSION_TOOLS:
        return deny("permissions are decided by the review gate; try the action itself instead of asking")
    if name in SAFE_TOOLS:
        return approve("safe tool", quiet=True)

    # Any path argument that names a secret ends the call, whatever the tool (MCP arguments included).
    short_name: str | None = None
    for value in [*path_args(args), *embedded_paths(args)]:
        _resolved, reason = scope.check(value)
        if reason:
            return deny(f"this path is off limits: {reason}")
        short_name = short_name or scope.short_name(value)

    verdict = _decide_tool(name, args, scope)
    if verdict.action == "approve" and short_name:
        return review(short_name)
    if verdict.action == "approve" and _unreadable_path(args):
        return review("a path argument isn't plain text, so the rules can't check it")
    return verdict


def _decide_tool(name: str, args: dict[str, Any], scope: Scope) -> Verdict:
    if name in READ_TOOLS:
        return _read(name, args, scope)
    if name in WRITE_TOOLS:
        return _write(name, args, scope)
    if name in COMMAND_TOOLS:
        return _command(args, scope)
    # A `why` reaches the reviewer among the gate's trusted facts, so it never quotes a name the
    # agent chose (an MCP server name or tool name could carry instructions); the action shows them.
    if name == "send_command_input":
        return review("it sends input to a running command")
    if name == "call_mcp_tool":
        server = str(args.get("ServerName") or "")
        if server in scope.trusted_mcp:
            return approve("the MCP server is trusted for this job")
        return review("it calls a tool from an MCP server that requires review")
    if name == "read_resource":
        server = str(args.get("ServerName") or args.get("Server") or "")
        if server in scope.trusted_mcp:
            return approve("own MCP server", quiet=True)
        return review("it reads a resource from an MCP server")
    if name == "read_url_content":
        return review("it fetches a web page")
    if name.startswith("browser_") or name in ("open_browser_url", "click_browser_pixel", "execute_browser_javascript",
                                               "browser_subagent"):
        if scope.access == "read" and name in ("execute_browser_javascript",):
            return deny("read-only job: no browser scripts")
        return review("it drives a browser")
    return review("the gate has no fixed rule for this tool (named in the action)")


def _read(name: str, args: dict[str, Any], scope: Scope) -> Verdict:
    targets = path_args(args)
    if not targets:
        return review(f"{name} without a recognised path")
    resolved = {value: scope.check(value)[0] for value in targets}
    if not all(scope.readable(path) for path in resolved.values()):
        return review("it reads outside the workspace")
    if scope.access == "read" and name not in ("list_dir", "find_by_name"):
        for value, path in resolved.items():
            if os.path.isfile(path):
                continue
            # A missing file has nothing to read, and a one-file tool only lists a folder.
            if commands.GLOB_CHARS & set(value) or name in SEARCH_TOOLS:
                return review("a broad content read can reach unchecked key or secrets files; name individual files")
    return approve("read inside the workspace or the shared setup", quiet=True)


def _write(name: str, args: dict[str, Any], scope: Scope) -> Verdict:
    targets = path_args(args)
    if not targets:
        return review(f"{name} without a recognised path")
    needs_review = ""
    for value in targets:
        resolved, _reason = scope.check(value)
        if scope.in_artifacts(resolved):
            continue  # agy's own plan and task files for this conversation
        normal = paths.normalize(value, scope.base)
        protection = (
            paths.write_protection(resolved)
            or paths.write_protection(normal)
            or paths.relocated_gitdir_reason(resolved)
        )
        if protection:
            return deny(f"edits here are not allowed: {protection}")
        if any(paths.inside_any(form, scope.gitdirs) for form in (resolved, normal)):
            return deny("edits here are not allowed: it is inside a Git metadata directory (gitdir or commondir)")
        if any(paths.inside_any(form, scope.write_protected) for form in (resolved, normal)):
            return deny("edits here are not allowed: the host or its tools run this code")
        if scope.access != "edit":
            return deny("this is a read-only job; it may not change files")
        if not scope.writable(resolved):
            needs_review = "it writes outside the workspace"
            continue
        # GATE-20: check the requested form too, so a link named AGENTS.md that resolves to an
        # ordinarily named document still goes to the reviewer (and vice versa); a hard link
        # under an innocent name to an instruction/settings file (or git hook) is the same file.
        note = (paths.needs_review_for_write(resolved) or paths.needs_review_for_write(normal)
                or paths.hardlink_review_reason(resolved, scope.workspaces, scope.gitdirs, scope.homes))
        if note and not needs_review:
            needs_review = note
    if needs_review:
        return review(needs_review)
    return approve("edit inside the workspace", quiet=True)


def _command(args: dict[str, Any], scope: Scope) -> Verdict:
    line = str(args.get("CommandLine") or args.get("Command") or "").strip()
    if not line:
        return deny("empty command")
    verdict = _command_line(line, args, scope)
    plain = commands.ascii_punctuation(line)
    if plain == line or verdict.action == "deny":
        return verdict
    # PowerShell and sh read typographic quotes and dashes differently: the stricter verdict holds.
    other = _command_line(plain, args, scope)
    return other if verdict.action == "approve" or other.action == "deny" else verdict


def _command_line(line: str, args: dict[str, Any], scope: Scope) -> Verdict:
    cwd_value = str(args.get("Cwd") or scope.base)
    cwd, cwd_reason = scope.check(cwd_value)
    if cwd_reason:
        return deny(f"the working folder is off limits: {cwd_reason}")
    reason, review_reason = commands.command_reasons(line)
    if reason:
        return deny(f"this command is not allowed: {reason}")
    tagged = commands.path_candidates(line)
    named = [word for word, _git_revision in tagged]
    # A word that starts like a network or device path (\\server\share, \\?\...) is never opened.
    # Separators alone (`//`, `'\\'`) name nothing; any share-like or regex text outside trusted
    # folders goes to the reviewer instead of hard-denying.
    share_like = False
    short_name = scope.short_name(cwd_value)
    for word, git_revision in tagged:
        kind = paths.network_kind(word)
        if kind in ("share", "odd"):
            if not paths.inside_any(word, [*scope.workspaces, *scope.artifacts, *scope.read_paths]):
                share_like = True
            continue
        if kind == "empty":
            continue
        _resolved, secret = scope.check(word, base=cwd)
        if secret:
            return deny(f"the command names a path that is off limits: {secret}")
        # GATE-29: a Git ancestry/range operand (HEAD~1, HEAD^) in a git statement is revision
        # syntax, not a DOS short filename (tagged per-statement by path_candidates); the secret
        # check above still applies to every word, including the path part of rev:path, and
        # literal paths after `--` or in other statements are not exempt.
        if not git_revision:
            short_name = short_name or scope.short_name(word, base=cwd)
    sandboxed = scope.sandbox and not _bypass(args)
    # GATE-28: classify broad/recursive reads before expanding any wildcard, so a huge tree
    # reaches the reviewer instead of burning the hook's time in glob expansion. The hard
    # delete denial above expansion order is preserved: it is checked first.
    broad_read = commands.content_read_review(line, cwd)
    hard_del = commands.hard_delete_denial(line, cwd=cwd, homes=scope.homes)
    if hard_del:
        return deny(f"this command is not allowed: {hard_del}")
    setup = commands.agent_setup_write(_without_folders(line, scope.artifacts))
    if setup:
        return deny(f"this command is not allowed: {setup}")
    flagged = (review_reason
               or commands.delete_review(line, cwd=cwd, inside_workspace=scope.deletable)
               or commands.suspicious(line))
    if broad_read and (scope.access == "read" or not sandboxed):
        return review(f"the command looks risky: {flagged}", risky=True) if flagged else review(broad_read)
    # A wildcard that matches a secret file (cat .en*) is not plainly safe: the reviewer decides.
    # Expansion itself is bounded (visited entries and seconds); a truncated expansion proves
    # nothing about the files it never reached, so it is suspicious too.
    expanded, truncated = commands.expand_path_words(named, cwd)
    wildcard_secret = any(scope.check(match, base=cwd)[1] for match in expanded
                          if match not in named and paths.network_kind(match) is None)
    wildcard_reason = ("a wildcard expansion was too large to check fully" if truncated and not scope.secrets_hidden else
                       "a wildcard in it matches a key or secrets file" if wildcard_secret else None)
    suspicious = (flagged
                  or wildcard_reason
                  or ("it contains text that looks like a Windows network path or device path (\\\\server\\share)" if share_like else None)
                  or short_name)

    def path_ok(value: str) -> bool:
        kind = paths.network_kind(value)
        if kind is not None:
            return kind == "empty"
        resolved, secret = scope.check(value, base=cwd)
        return secret is None and scope.short_name(value, base=cwd) is None and scope.readable(resolved)

    if not scope.readable(cwd):
        return review("the command runs outside the workspace", risky=bool(suspicious))
    if share_like:
        return review(f"the command looks risky: {suspicious}", risky=True)
    if _bypass(args) and scope.sandbox:
        return review("the agent asks to run this command outside the sandbox", risky=bool(suspicious))
    # Broad reads were already classified above (GATE-28), before any expansion: outside agy's
    # sandbox nothing else would stop a recursive search from printing secret files.
    if not suspicious and commands.read_only(line, cwd=cwd, path_ok=path_ok, workspaces=scope.workspaces):
        return approve("read-only command")
    # A sandbox may allow writes to the workspace, including .git/hooks and
    # agent settings that execute later outside it. Never use sandboxing as a
    # reason to auto-approve arbitrary code in a read job, even when it builds
    # a protected path dynamically so touches_protected cannot see it.
    if scope.access == "read":
        return review("the command isn't plainly read-only and this is a read-only job", risky=bool(suspicious))
    if sandboxed and scope.access == "edit" and not suspicious:
        if not scope.writable(cwd):
            return review("the command runs outside the workspace")
        if any(paths.inside(wp, ws) or paths.inside(ws, wp) for wp in scope.write_protected for ws in scope.workspaces):
            return review("a write-protected host folder overlaps the workspace, which the sandbox doesn't protect")
        if commands.touches_protected(_without_folders(line, scope.artifacts)):
            return review("the command names git internals, hooks or agent settings, which the sandbox doesn't protect", risky=True)
        return approve("runs in agy's sandbox (no network, writes only to the workspace and temp folders)")
    if suspicious:
        return review(f"the command looks risky: {suspicious}", risky=True)
    return review("the command isn't plainly read-only" + ("" if scope.access == "edit" else " and this is a read-only job"))


def _without_folders(line: str, folders: list[str]) -> str:
    """The command with every mention of these folders taken out (any slash style or case).

    The worker's own scratch folder lies under its agent home (`...\\.gemini\\antigravity-cli\\brain\\<id>`),
    so its path contains `.gemini`; a script the worker saved there is its own, not agent settings.
    """

    for folder in folders:
        if not folder:
            continue
        pattern = re.escape(folder.replace("\\", "/")).replace("/", r"[\\/]+")
        line = re.sub(pattern, " ", line, flags=re.IGNORECASE)
    return line


def touches_agent_setup(args: dict[str, Any], own_folders: list[str]) -> bool:
    """Whether a tool call names agent hooks, settings or a job's records, so no message can permit it.

    Git worktrees under `.claude/worktrees` are project copies, and `own_folders` (the workspaces and the
    agent's scratch folder) may lie inside an agent folder themselves.
    """

    named = [str(value) for key, value in args.items() if key.lower() in ("commandline", "command", "cwd")]
    for text in [*named, *path_args(args)]:
        text = re.sub(r"\.claude[\\/]+worktrees[\\/]+(?!\.\.)[^\\/\s\"']+", " ", text, flags=re.IGNORECASE)
        if commands.touches_protected(_without_folders(text, own_folders), commands.AGENT_SETUP_MARKERS):
            return True
    return False


def _bypass(args: dict[str, Any]) -> bool:
    return _truthy(args.get("BypassSandbox"))


_SENSITIVE_NAME_PARTS = {
    "sig", "signature", "token", "key", "secret", "password", "passwd", "pwd", "auth", "authorization",
    "credential", "credentials", "session", "jwt", "cookie",
    # GATE-21 round 2: the unseparated composite (?apikey=...); apiKey splits camelCase below.
    "apikey",
}
_URL_USERINFO_RE = re.compile(r"(://)[^/@\s\"']+@")
_URL_PARAM_RE = re.compile(r"([?&])([^=&\s\"']+)=([^&\s\"']*)")
# GATE-21 round 1: match the whole identifier (underscores and a $env:/$ prefix included) and
# test its parts with _sensitive_param, so AWS_SECRET_ACCESS_KEY and $env:GITHUB_TOKEN redact
# where a \b before TOKEN/SECRET used to fail. A non-sensitive value is rescanned, so a
# sensitive assignment quoted inside an ordinary one (msg="password=x") is still caught.
# Round 2: the key may be quoted (JSON {"apiKey": "…"}), the closing quote mirroring the opening.
_SENSITIVE_ASSIGN_RE = re.compile(
    r"(?i)(\$env:|\$)?(\\?[\"']?)([A-Za-z_][A-Za-z0-9_-]*)(\2)(\s*[:=]\s*)"
    r"(\\\"[^\"]*\"|\"[^\"]*\"|'[^']*'|[^\s\"',;&\]]+)"
)
# Shell values can join quoted and bare fragments. A comma or closing bracket
# inside a token is data, unlike the delimiters in a JSON assignment.
_SENSITIVE_FLAG_NAME = r"(?:password|passwd|pwd|secret|token|api[-_]?key|auth|credential|private[-_]?key)"
_SENSITIVE_FLAG_SUFFIX = re.compile(_SENSITIVE_FLAG_NAME + r"$", re.IGNORECASE)
_SENSITIVE_FLAG_RE = re.compile(
    rf"(?i)(-{{1,2}}[\w-]*{_SENSITIVE_FLAG_NAME}[\w-]*)(\s*=\s*|\s+)"
    r"""(?:[^\s"'\\`^;&]++|[\\`^][\s\S]?|"(?:[^"\\`]|[\\`][\s\S]?)*+"?|'[^']*+'?)++"""
)
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._\-+/=]+")
# Any other scheme (Authorization: token abc): the word after it is the credential.
_AUTH_HEADER_RE = re.compile(
    r"(?i)(\bauthorization\s*[:=]\s*(?!(?:Bearer|Basic) \*\*\*)[A-Za-z][\w-]*\s+)[^\s\"',;&]+")
# curl/wget-style user:password: spaced (-u user:pass, --user user:pass), attached (-uuser:pass)
# and --user=user:pass. Only the part after the colon is a password, so only it is masked.
_CURL_USER_RE = re.compile(
    r"(?i)(?<![\w-])(--user\b\s*=\s*|--user\s+|-u\s+|-u)(\"[^\"]*\"|'[^']*'|[^\s\"',;&\]]+)"
)
# Attached password flags (mysql -pSecret): the value touches the flag, so the following word
# is never the value. An all-digit attached value is a port-shaped token (ssh -p2222) and is
# kept, except after mysql/mariadb, where digits are a password too (round 3, L-2).
_ATTACHED_PASSWORD_RE = re.compile(r"(?<![\w-])(-p)(\"[^\"]*\"|'[^']*'|[^\s\"',;&\]]+)")
# GATE-21 round 2: two programs whose spaced -p takes the password as the next token (sshpass -p
# <secret> ssh host, docker/podman login -p <secret> [registry]). Only the token after -p is masked, so
# the host/registry after it stays. A generic spaced -p is deliberately not touched: mkdir -p,
# ssh -p <port>, and mysql -p (prompt form — mysql reads -p<pass> attached only, so the next word
# there is a database name, a documented residual). Intermediate tokens may not cross a command
# separator, and sshpass stops at its ssh command so an ssh -p <port> after it is never eaten.
_SSHPASS_P_RE = re.compile(
    r"(?i)(?<![\w-])(sshpass\b(?:\s+(?!ssh\b)[^\s;&|]+)*?\s+-p\s+)(\"[^\"]*\"|'[^']*'|[^\s\"',;&\]]+)"
)
# Round 3 (L-2): podman login takes its password the same spaced way docker does.
# Round 4: podman global flags may intervene before `login` (podman --root /tmp/r login …)
# and its -p may be attached or spaced (podman login -p123456); docker keeps the round-3
# spaced form here (docker --config login -p is a listed out-of-scope residual).
_DOCKER_LOGIN_P_RE = re.compile(
    r"(?i)(?<![\w-])((?:podman\b(?:\s+[^\s;&|]+)*?\s+login\b(?:\s+[^\s;&|]+)*?\s+-p\s*"
    r"|docker\s+login\b(?:\s+[^\s;&|]+)*?\s+-p\s+))(\"[^\"]*\"|'[^']*'|[^\s\"',;&\]]+)"
)
# GATE-21 round 2: Windows setx NAME VALUE [/M]; the value is masked only for a sensitive NAME.
# Round 3: the name may be quoted (setx "NAME" value), the closing quote mirroring the opening.
# Round 3 (L-2): flags that consume the next token (/s server, /u user, /p password,
# /d delimiter) are eaten greedily before the name, so setx /s HOST GITHUB_TOKEN … and
# setx /u bob GITHUB_TOKEN … keep the sensitive name in the name slot; /m takes no value.
# A /p flag's own value is a password and is masked wherever it appears.
_SETX_TOKEN = r"(?:\"[^\"]*\"|'[^']*'|[^\s\"',;&\]]+)"
# Round 4: a flag value may be a bare punctuation delimiter (setx /d , NAME … / setx /d ; …),
# which the ordinary token class excludes; flag values therefore also accept one such char.
_SETX_FLAG_TOKEN = r"(?:\"[^\"]*\"|'[^']*'|[,;]|[^\s\"',;&\]]+)"
_SETX_FLAGS = rf"(?:\s+/(?:[supd]\b\s+{_SETX_FLAG_TOKEN}|[a-z]\b))*"
_SETX_PASSWORD_RE = re.compile(
    rf"(?i)(?<![\w-])(setx\b(?:\s+/(?:[supd]\b\s+{_SETX_FLAG_TOKEN}|[a-z]\b))*?\s+/p\s+)({_SETX_TOKEN})"
)
_SETX_RE = re.compile(
    rf"(?i)(?<![\w-])(setx\b{_SETX_FLAGS}\s+)([\"']?)([A-Za-z_][A-Za-z0-9_-]*)(\2)(\s+)({_SETX_TOKEN})"
)


def _sensitive_param(name: str) -> bool:
    # GATE-21 round 2: split camelCase too (apiKey -> api, key; APIKey -> API, Key), so quoted
    # JSON keys and query params redact. All-caps names (MONKEY, AUTHOR) have no boundary and
    # stay single parts, so ordinary names are not newly flagged.
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    parts = {part for part in re.split(r"[^a-z0-9]+", spaced.lower()) if part}
    if parts & _SENSITIVE_NAME_PARTS:
        return True
    return name.lower().replace("-", "_") in {
        "x_amz_signature", "x_amz_credential", "x_goog_signature", "x_goog_credential",
    }


def _flag_repl(match: re.Match[str]) -> str:
    name, separator = match[1], match[2]
    # For assignments, match a component or a compact suffix like "accesstoken".
    # Substrings alone also match harmless options like --author and --max-tokens.
    if "=" in separator and not (_sensitive_param(name.lstrip("-")) or _SENSITIVE_FLAG_SUFFIX.search(name)):
        return match[0]
    return f"{name}{separator}***"


# Job listings scan every tool event. URL and assignment rules require ':' or
# '=', password switches use -p, and only auth schemes, setx and named flags
# can match the remaining text.
_REDACTION_MARKER = re.compile(r"[:=]|-p|\b(?:Bearer|Basic|setx)\b", re.IGNORECASE)


def _redact(text: str) -> str:
    if not _REDACTION_MARKER.search(text) and not _SENSITIVE_FLAG_RE.search(text):
        return text
    return _redact_values(text)


def _redact_values(text: str) -> str:
    """Credentials out of a summary string before it reaches the log or the live view (GATE-21)."""

    text = _URL_USERINFO_RE.sub(r"\1***@", text)

    def query_param(match: re.Match[str]) -> str:
        return f"{match[1]}{match[2]}=***" if _sensitive_param(match[2]) else match.group(0)

    text = _URL_PARAM_RE.sub(query_param, text)
    text = _AUTH_SCHEME_RE.sub(r"\1 ***", text)  # before assignments, which would eat only the scheme word
    text = _AUTH_HEADER_RE.sub(r"\1***", text)
    text = _CURL_USER_RE.sub(_curl_user_repl, text)
    text = _SSHPASS_P_RE.sub(r"\1***", text)
    text = _DOCKER_LOGIN_P_RE.sub(r"\1***", text)
    text = _SETX_PASSWORD_RE.sub(r"\1***", text)
    text = _SETX_RE.sub(_setx_repl, text)
    text = _ATTACHED_PASSWORD_RE.sub(_attached_password_repl, text)
    # Resolve attached -p values first, then mask whole flags before assignment delimiters split them.
    text = _SENSITIVE_FLAG_RE.sub(_flag_repl, text)
    return _SENSITIVE_ASSIGN_RE.sub(_assign_repl, text)


def _quoted(raw: str) -> tuple[str, str]:
    if len(raw) >= 2 and raw[0] in "\"'" and raw[-1] == raw[0]:
        return raw[0], raw[1:-1]
    return "", raw


def _curl_user_repl(match: re.Match[str]) -> str:
    quote, content = _quoted(match[2])
    if ":" not in content:
        return match.group(0)
    return f"{match[1]}{quote}{content.split(':', 1)[0]}:***{quote}"


# Round 3 (L-2): mysql-family programs take an attached -p password even when it is all
# digits (mysql -p123456); other programs' digit values stay as port-shaped tokens.
# Round 4: mysqladmin/mysqlsh count too, and a program word wrapped as `(mysql` or
# `$(mysql` (subshell / command substitution) still names the program.
def _is_mysql_family_program(token: str) -> bool:
    """Structural family check (round 6): any program token starting with mysql/mariadb
    is a mysql-family CLI tool, and all of them take -p as their password flag -- no
    enumerated sibling list to drift or be outrun by the next sibling name."""

    return token.startswith(("mysql", "mariadb"))


def _program_token(token: str) -> str:
    cleaned = token.strip().strip("\"'").lstrip("($[{`").rstrip(")]};:`\"'").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return cleaned[:-4] if cleaned.endswith(".exe") else cleaned


def _is_mysql_before(text: str, pos: int) -> bool:
    """True when any token before `pos` in this command segment is a mysql-family program.

    Round 5: intervening flags (mysql -u root -p…) and wrappers ((mysql…, $(mysql…,
    `mysql…`) must not defeat detection, so every token is scanned, not only the first
    or the adjacent one. Over-masking a digit value in log text is the safe direction.
    """

    segment = re.split(r"[;&|\n]", text[:pos])[-1]
    return any(_is_mysql_family_program(_program_token(token)) for token in segment.split())


def _attached_password_repl(match: re.Match[str]) -> str:
    quote, content = _quoted(match[2])
    if not content:
        return match.group(0)
    if content.isdigit() and not _is_mysql_before(match.string, match.start()):
        return match.group(0)
    return f"{match[1]}{quote}***{quote}"


def _assign_repl(match: re.Match[str]) -> str:
    prefix, quote, name, sep, value = match[1] or "", match[2] or "", match[3], match[5], match[6]
    if _sensitive_param(name):
        return f"{prefix}{quote}{name}{quote}{sep}***"
    return f"{prefix}{quote}{name}{quote}{sep}{_SENSITIVE_ASSIGN_RE.sub(_assign_repl, value)}"


def _setx_repl(match: re.Match[str]) -> str:
    quote, name, sep = match[2] or "", match[3], match[5]
    if _sensitive_param(name):
        return f"{match[1]}{quote}{name}{quote}{sep}***"
    return match.group(0)


def summarize(tool_call: dict[str, Any], limit: int = 160) -> str:
    """A short one-line description of the call for the log and the live view."""

    args = _tool_args(tool_call)
    for key in ("CommandLine", "AbsolutePath", "TargetFile", "Path", "DirectoryPath", "SearchPath", "SearchDirectory", "Url", "URL"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            text = _redact(" ".join(value.split()))
            return text if len(text) <= limit else text[: limit - 3] + "..."
    if tool_call.get("name") == "call_mcp_tool":
        return f"{args.get('ServerName')}/{args.get('ToolName')}"
    return ""


CONTENT_KEYS = {"commandline", "command", "codecontent", "replacementcontent", "content", "instruction", "description",
                "toolaction", "toolsummary", "targetcontent", "query", "prompt"}
ABSOLUTE_RE = re.compile(r"^([a-zA-Z]:[\\/]|/|~[\\/]|file:///)")


def embedded_paths(value: Any, depth: int = 0) -> Iterable[str]:
    """Strings anywhere in the arguments that look like one absolute path (file contents and commands skipped)."""

    if depth > 6:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() not in CONTENT_KEYS:
                yield from embedded_paths(item, depth + 1)
    elif isinstance(value, list):
        for item in value[:100]:
            yield from embedded_paths(item, depth + 1)
    elif isinstance(value, str) and len(value) < 1000 and "\n" not in value and ABSOLUTE_RE.match(value.strip()):
        yield value.strip()
