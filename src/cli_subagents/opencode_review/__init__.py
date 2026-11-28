"""OpenCode v2's tool hook backed by the review gate shared with Antigravity.

Each tool call is translated into the gate's tool vocabulary and judged by the
same fixed rules. What they can't settle goes to the job's reviewer chain
(agy_review.reviewer: tool-less model calls, strict JSON back, the next reviewer
only when one gives no verdict). With no reviewer configured, or when every
reviewer fails, times out or answers anything but valid JSON, the call is denied.

When csa contains shell commands in an OS sandbox (`"sandbox": true` in the context),
ordinary build and test commands inside the workspace pass without a reviewer
call (see build.py). Everything else follows the same rules either way.
"""

from __future__ import annotations

from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Callable

from cli_subagents.agy_review import hook, paths, rules
from cli_subagents.agy_review.context import load_context
from cli_subagents.agy_review import store
from cli_subagents.fsutil import no_window_kwargs
from cli_subagents.opencode_review import build


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"toolCall": {"name": name, "args": args}}


class Denied(Exception):
    """A tool call the OpenCode translation itself refuses, with the reason shown to the model."""


# Tools that stay denied even with a reviewer: Code Mode runs code that calls
# other tools, and subagents start sessions of their own.
DENIED_TOOLS = {
    "execute": "Code Mode `execute` runs code the gate can't see",
    "subagent": "csa workers can't start subagents",
    "task": "csa workers can't start subagents",
}

# csa's own package. With an editable install this is the gate's source, so
# edits there are refused; reading it stays allowed.
PACKAGE_DIR = Path(__file__).resolve().parent.parent
IMPORT_ROOT = PACKAGE_DIR.parent  # a sibling stdlib-name module could shadow imports in the host helper
# OpenCode's grep runs `rg --hidden` over a folder and returns matching lines
# without checking read permission per file (v2.1.4 core/src/ripgrep.ts,
# tool/plugin/grep.ts). Folder searches are walked first and refused when a
# searched file could hold secrets.
GREP_SKIP_DIRS = {".git"}  # rg leaves .git out of every search
GREP_IGNORED_DIRS = ("node_modules",)  # rg searches it unless git ignores it
GREP_GIT_TIMEOUT = 5
GREP_FILE_LIMIT = 5000
COMPLEX_GLOB = re.compile(r"[\[\]{}!\\]")
# The gate asks git on the host, in a folder the worker chose. The worker can write
# a folder git takes for a repository (HEAD, config, objects/, refs/ need no .git in
# the path), and that config's core.fsmonitor would run as a command. Command-line
# config wins over every config file; bare-repository discovery is refused.
GIT_SAFE_CONFIG = ("-c", "core.fsmonitor=false", "-c", "safe.bareRepository=explicit")


def _host_git(workspaces: list[str]) -> str | None:
    """git from an absolute PATH folder outside every workspace, or None.

    A bare name is unsafe here: Windows looks in the current folder first (the
    hook's, which is the workspace) unless NoDefaultCurrentDirectoryInExePath is
    set, and PATH can hold workspace folders such as an activated venv.
    """

    roots = [form for root in workspaces if root for form in (os.path.normpath(root), paths.resolve(root))]
    names = ("git.exe",) if os.name == "nt" else ("git",)
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = entry.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue
        if any(paths.inside_any(form, roots) for form in (os.path.normpath(folder), paths.resolve(folder))):
            continue
        for name in names:
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                if any(paths.inside_any(form, roots) for form in (os.path.normpath(candidate), paths.resolve(candidate))):
                    continue
                return candidate
    return None


def _git_ignores(folder: Path, name: str, git: str | None) -> bool:
    """Whether git ignores `name` in `folder`. Git missing or failing also counts as no."""

    if not git:
        return False
    try:
        result = subprocess.run([git, *GIT_SAFE_CONFIG, "check-ignore", "-q", "--", name], cwd=str(folder),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=GREP_GIT_TIMEOUT, **no_window_kwargs())
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _has_rg_ignore_override(root: str) -> bool:
    """True if `.ignore` or `.rgignore` exists in `root` or any ancestor up to the git root.

    Ripgrep lets `.ignore` and `.rgignore` override `.gitignore`, so `git check-ignore`
    cannot guarantee ripgrep will skip `node_modules` when one is present.
    """

    current = os.path.normpath(root)
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        if any(os.path.isfile(os.path.join(current, marker)) for marker in (".ignore", ".rgignore")):
            return True
        if os.path.exists(os.path.join(current, ".git")):
            break
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return False


def _skipped_dir(root: str, name: str, cache: dict[str, bool], git: str | None) -> bool:
    """Whether rg's search leaves this folder out: `.git` always, `node_modules` only when git ignores it.

    rg follows .gitignore (unless overridden by .ignore/.rgignore), so a node_modules
    that isn't definitely ignored gets searched. The answer is cached per folder for this walk.
    """

    if name in GREP_SKIP_DIRS:
        return True
    if name not in GREP_IGNORED_DIRS:
        return False
    folder = os.path.join(root, name)
    if folder not in cache:
        cache[folder] = False if _has_rg_ignore_override(root) else _git_ignores(Path(root), name, git)
    return cache[folder]


def _include_matches(name: str, include: str | None) -> bool:
    """Whether rg's --glob could select this file name. Unsure means yes."""

    if not include:
        return True
    if COMPLEX_GLOB.search(include):
        return True
    last = include.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or "*"
    return fnmatchcase(name.casefold(), last.casefold())


def _check_folder_grep(folder: Path, include: str | None, context: dict[str, Any]) -> None:
    """Raise Denied when a folder grep could return lines of a secrets or protected file."""

    scope = rules.Scope(context, {})
    trusted = [str(item) for item in [*(context.get("workspaces") or []), *(context.get("read_paths") or [])] if item]
    seen = 0
    skipped: dict[str, bool] = {}
    git = _host_git([str(item) for item in context.get("workspaces") or []])
    for root, dirs, files in os.walk(folder):
        dirs[:] = [item for item in dirs if not _skipped_dir(root, item, skipped, git)]
        for item in dirs:
            if paths.link_targets_network(os.path.join(root, item), trusted=trusted):
                raise Denied(f"CLI Subagents review: denied, {paths.NETWORK_REASON}.")
        for name in files:
            if not _include_matches(name, include):
                continue
            seen += 1
            if seen > GREP_FILE_LIMIT:
                raise Denied(f"CLI Subagents review: this search covers more than {GREP_FILE_LIMIT} files, too many to "
                             "check for secrets. Narrow it with `path` or an `include` glob such as \"*.py\".")
            full = os.path.join(root, name)
            if paths.link_targets_network(full, trusted=trusted):
                raise Denied(f"CLI Subagents review: denied, {paths.NETWORK_REASON}.")
            _resolved, reason = scope.check(full, base=str(folder))
            if reason:
                relative = os.path.relpath(full, folder)
                raise Denied(f"CLI Subagents review: this search would also read {relative} ({reason}). Narrow it with "
                             "an `include` glob that leaves that file out, such as \"*.py\", or a narrower `path`.")


# String.prototype.trim's set (WhiteSpace and LineTerminator). Python's strip()
# also removes \x1c-\x1f and \x85, which JavaScript keeps.
JS_SPACE = "\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
# Line breaks for str.splitlines() but not for OpenCode's patch parser.
ODD_BREAKS = frozenset("\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
PATCH_HEADERS = ("*** Add File: ", "*** Delete File: ", "*** Update File: ")
MOVE_HEADER = "*** Move to: "


def patch_targets(patch: str) -> list[str] | None:
    """Every path a v2 patch can write, read the way OpenCode reads it, or None to deny.

    OpenCode's parser (packages/util/src/patch.ts in v2.1.4) splits on "\\n" only,
    drops one trailing "\\r", trims headers with JS trim() and reads "*** Move to:"
    after trimEnd(). Header-like lines anywhere count, so the list can only be
    longer than OpenCode's. A patch with other line breaks is denied: the two
    parsers could disagree about where a path ends.
    """

    if ODD_BREAKS & set(patch):
        return None
    targets = []
    for line in patch.split("\n"):
        if line.endswith("\r"):
            line = line[:-1]
        header = line.strip(JS_SPACE)
        for prefix in PATCH_HEADERS:
            if header.startswith(prefix):
                targets.append(header[len(prefix):].strip(JS_SPACE))
        moved = line.rstrip(JS_SPACE)
        if moved.startswith(MOVE_HEADER) or header.startswith(MOVE_HEADER):
            source = moved if moved.startswith(MOVE_HEADER) else header
            targets.append(source[len(MOVE_HEADER):].strip(JS_SPACE))
    return targets


def _refuse_network(value: str, context: dict[str, Any], target: str | None = None) -> None:
    """Raise Denied for a network or device path outside the job's own folders, before anything opens it.

    Opening \\\\server\\share on Windows connects to that server from the host (paths.network_path).
    `value` is the path as the tool wrote it and `target` the joined form: Python 3.13's
    ntpath doesn't call a \\??\\ path absolute, so joining it to the base folder hides its prefix.
    """

    trusted = [str(item) for item in [*(context.get("workspaces") or []), *(context.get("read_paths") or [])] if item]
    # Every form is allowed only if that form itself lies inside a trusted folder:
    # the joined form is inside the workspace by construction and proves nothing.
    for form in (value, *(item for item in (target,) if item)):
        if paths.network_path(form) and not paths.inside_any(form, trusted):
            raise Denied(f"CLI Subagents review: denied, {paths.NETWORK_REASON}.")
        if paths.link_targets_network(form, trusted=trusted):
            raise Denied(f"CLI Subagents review: denied, {paths.NETWORK_REASON}.")


def translate(event: dict[str, Any], context: dict[str, Any]) -> list[dict[str, Any]]:
    """Translate v2 tool names/inputs into the gate's existing tool vocabulary.

    Unknown tools deliberately stay unknown and therefore fail closed. Patches
    are checked once for every affected path, including a rename destination.
    """

    name = str(event.get("tool") or "")
    args = event.get("input")
    if not isinstance(args, dict):
        raise ValueError("tool input must be an object")
    base = str((context.get("workspaces") or [os.getcwd()])[0])
    path = args.get("path") or args.get("filePath")
    if name in DENIED_TOOLS:
        raise Denied(f"CLI Subagents review: denied, {DENIED_TOOLS[name]}.")
    if name in ("shell", "bash"):
        if context.get("access") == "read":
            raise Denied("CLI Subagents review: denied, read-only jobs can't run shell commands.")
        return [_call("run_command", {"CommandLine": args.get("command"), "Cwd": args.get("workdir") or args.get("cwd") or base})]
    if name == "read":
        if not isinstance(path, str) or not path.strip():
            raise ValueError("read requires a path")
        target = Path(str(path or ""))
        if not target.is_absolute():
            target = Path(base) / target
        _refuse_network(str(path), context, str(target))
        tool = "list_dir" if target.is_dir() else "view_file"
        return [_call(tool, {"AbsolutePath": str(target)})]
    if name == "glob":
        if not isinstance(args.get("pattern"), str) or not args["pattern"].strip():
            raise ValueError("glob requires a pattern")
        return [_call("find_by_name", {**args, "SearchDirectory": str(path or base)})]
    if name == "grep":
        if not isinstance(args.get("pattern"), str) or not args["pattern"].strip():
            raise ValueError("grep requires a pattern")
        target = Path(str(path or base))
        if not target.is_absolute():
            target = Path(base) / target
        _refuse_network(str(path or base), context, str(target))
        # A folder search is allowed inside the workspace when no searched file can hold secrets.
        if target.is_dir():
            scope = rules.Scope(context, {})
            resolved_target, root_reason = scope.check(str(target))
            if root_reason:
                raise Denied(f"CLI Subagents review: denied, this path is off limits: {root_reason}.")
            if not scope.readable(resolved_target):
                return [_call("grep_search", {**args, "SearchPath": str(target)})]
            include = args.get("include")
            _check_folder_grep(target, include if isinstance(include, str) and include.strip() else None, context)
            return [_call("find_by_name", {**args, "SearchDirectory": str(target)})]
        return [_call("grep_search", {**args, "SearchPath": str(target)})]
    # What an edit writes goes along as CodeContent (a content key the path rules skip): a
    # reviewer judges the change itself, and a cached verdict covers only the same content.
    if name in ("edit", "write", "multiedit"):
        if not isinstance(path, str) or not path.strip():
            raise Denied("CLI Subagents review: denied, this edit names no file.")
        content = {key: value for key, value in args.items() if key not in ("path", "filePath")}
        return [_call("write_to_file", {"TargetFile": path, "CodeContent": content})]
    if name in ("patch", "apply_patch"):
        text = str(args.get("patchText") or args.get("patch") or "")
        targets = patch_targets(text)
        if targets is None:
            raise Denied("CLI Subagents review: denied, this patch has unusual line breaks, so the files it changes "
                         "can't be read reliably. Use plain \\n or \\r\\n line breaks.")
        if not targets:
            raise Denied("CLI Subagents review: denied, this patch names no file to change.")
        return [_call("write_to_file", {"TargetFile": value, "CodeContent": text}) for value in targets]
    if name in ("todo", "todoread", "todowrite", "skill", "question"):
        return [_call("manage_task" if name != "question" else "ask_question", args)]
    # v2 sanitizes the server namespace, then joins it to the tool with '_'.
    prefix = "csa-parent_"
    if name.startswith(prefix) and name[len(prefix):] in ("message_parent", "ask_parent", "check_parent_messages"):
        return [_call("call_mcp_tool", {"ServerName": "csa-parent", "ToolName": name[len(prefix):], "Arguments": args})]
    # Web access goes to the reviewer, as in the Antigravity gate.
    if name == "webfetch":
        return [_call("read_url_content", {"Url": args.get("url"), "Format": args.get("format")})]
    if name == "websearch":
        return [_call("opencode_websearch", args)]
    # Anything else (MCP tools from the user's global config, tools a later OpenCode adds)
    # is denied: the shared rules would only check it for secret paths before the reviewer.
    raise Denied(f"CLI Subagents review: denied, the gate has no rule for the tool {name or '(unnamed)'}.")


def decide(tool_call: dict[str, Any], payload: dict[str, Any], context: dict[str, Any]) -> rules.Verdict:
    """The shared fixed rules, plus ordinary build and test commands when the job runs sandboxed.

    The shared rules never see the sandbox flag: their sandbox branch is written for
    agy's sandbox (no network, BypassSandbox to leave it) and passes any command the
    rules don't flag. The reviewer still learns that commands run in a sandbox,
    because hook.evaluate builds its request from the full context.
    """

    rule_context = {**context, "sandbox": False}
    verdict = rules.decide(tool_call, payload, rule_context)
    if (verdict.action != "review" or tool_call.get("name") != "run_command" or context.get("sandbox") is not True
            or context.get("access") != "edit"):
        return verdict
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    scope = rules.Scope(rule_context, payload)
    cwd, cwd_secret = scope.check(str(args.get("Cwd") or scope.base))
    if cwd_secret or not scope.writable(cwd):
        return verdict

    def path_ok(value: str) -> bool:
        resolved, secret = scope.check(value, base=cwd)
        return secret is None and scope.short_name(value, base=cwd) is None and scope.writable(resolved)

    if build.build_or_test(str(args.get("CommandLine") or ""), cwd=cwd, path_ok=path_ok,
                           sandbox_network=context.get("sandbox_network") is not False):
        return rules.approve("an ordinary build or test command inside the workspace, run in an OS sandbox")
    return verdict


def run(raw: bytes, context_path: Path, *, on_record: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Evaluate a v2 hook input; malformed input/context always denies the call."""

    try:
        if not raw or len(raw) > hook.MAX_INPUT:
            raise ValueError("hook input is empty or too large")
        event = json.loads(raw.decode("utf-8"))
        if not isinstance(event, dict):
            raise ValueError("hook input must be an object")
        context = load_context(context_path)
        answer: dict[str, Any] = {"decision": "deny", "reason": "CLI Subagents review: denied, nothing to check."}
        try:
            payloads = translate(event, context)
        except Denied as exc:
            return {"decision": "deny", "reason": str(exc)}
        base = Path(str((context.get("workspaces") or [os.getcwd()])[0]))
        for payload in payloads:
            call = payload["toolCall"]
            if call["name"] == "write_to_file":
                written = str(call["args"].get("TargetFile") or "")
                target = Path(written)
                target = target if target.is_absolute() else base / target
                try:
                    _refuse_network(written, context, str(target))
                except Denied:
                    return {"decision": "deny", "reason": "CLI Subagents review: writes outside the workspaces are denied."}
                target = target.resolve()
                if not any(target == Path(root).resolve() or Path(root).resolve() in target.parents
                           for root in context["workspaces"]):
                    return {"decision": "deny", "reason": "CLI Subagents review: writes outside the workspaces are denied."}
                if target == IMPORT_ROOT or IMPORT_ROOT in target.parents:
                    return {"decision": "deny", "reason": "CLI Subagents review: edits to csa's own package are not allowed."}
        # One time budget for every reviewer call of this tool call (a patch can need several).
        context["_deadline"] = time.monotonic() + float(context.get("review_budget") or hook.DEFAULT_BUDGET)
        for payload in payloads:
            answer, record = hook.evaluate(payload, context, decide=decide)
            if on_record is not None:
                on_record(record)
            if context.get("log"):
                store.log_append(Path(context["log"]), record)
            if answer.get("decision") != "auto_approve":
                return answer
        approved = _approved_command(payloads)
        if approved:
            answer["approved"] = approved
        return answer
    except Exception as exc:
        return {"decision": "deny", "reason": f"CLI Subagents review failed closed ({type(exc).__name__})"}


def _approved_command(payloads: list[dict[str, Any]]) -> dict[str, str] | None:
    """The shell command and folder an approval judged, for the plugin's one-time shell approval.

    Only an absolute folder is returned: a relative workdir was judged against the
    workspace, and OpenCode may resolve it against another folder.
    """

    if len(payloads) != 1 or payloads[0]["toolCall"]["name"] != "run_command":
        return None
    args = payloads[0]["toolCall"]["args"]
    command, cwd = args.get("CommandLine"), args.get("Cwd")
    if not isinstance(command, str) or not isinstance(cwd, str) or not os.path.isabs(cwd):
        return None
    return {"command": command, "cwd": cwd}


# How long the tool hook's approval of a shell command waits for its shell invocation (non-sandboxed jobs).
# OpenCode starts the shell right after the tool hook returns; a later start is reviewed again.
SHELL_APPROVAL_SECONDS = 15


def plugin_source(python: str, script: Path, context: Path | None, *, steps: int | None = None,
                  model: str | None = None, variant: str | None = None,
                  fallback: str = "opencode/deepseek-v4.1-flash-free", restricted: tuple[str, ...] = (),
                  permissions: list[dict[str, str]] | None = None, plugin_id: str = "cli-subagents.worker",
                  guarded: bool = True, review_seconds: int = 10, sandbox: bool = False) -> str:
    """A native v2 Promise plugin (OpenCode v2.1.4 `packages/plugin/src/promise`).

    v2 configured local plugins must be directories; the caller writes this as
    server.js beside a package.json with type=module. No npm dependency is needed.

    The review call runs as a child process without blocking OpenCode's event
    loop, since a reviewer model call can take over a minute. `review_seconds`
    must cover the reviewer's own timeout; the plugin kills the check after it
    and denies the call. OpenCode 2.1.4's tool.execute.before dispatcher and
    Promise adapter impose no separate deadline (see docs/research/sandbox-main-session.md).

    Fail-closed order: the review hook (read/edit) and the model guard are
    registered before the prompt hook that moves the session off csa's
    unavailable gate model. A failed registration fails setup, OpenCode disposes
    the plugin's hooks, and the session stays on the gate model.

    Model guard: guarded (read/edit) jobs only reach the selected model. Free
    models with data-use terms run only when csa picked them (job model or
    [opencode] default_model), never from OpenCode or project settings.
    """

    system32 = Path(os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or r"C:\Windows") / "System32"
    settings = json.dumps({"python": python, "script": str(script), "context": str(context) if context else None,
                           "cmd": str(system32 / "cmd.exe"), "taskkill": str(system32 / "taskkill.exe"),
                           "steps": steps, "model": model, "variant": variant, "fallback": fallback,
                           "restricted": list(restricted), "permissions": permissions or [],
                           "id": plugin_id, "guarded": guarded, "reviewMs": max(1, int(review_seconds)) * 1000,
                           "sandbox": sandbox, "approvalMs": SHELL_APPROVAL_SECONDS * 1000,
                           "sandboxScript": str(Path(__file__).resolve().parents[1] / "sandbox" / "integrations" / "opencode.py")},
                          ensure_ascii=False)
    return '''// Generated per job by CLI Subagents for OpenCode v2.
import { spawn } from "node:child_process";
import { isAbsolute as absolutePath, resolve as resolvePath } from "node:path";
const settings = SETTINGS;
// The gate check: csa's Python hook reads the call on stdin and prints its decision.
const check = (input, script = settings.script) => new Promise((resolve, reject) => {
  const windows = process.platform === "win32";
  // Its own process group on POSIX, so a timeout also stops the reviewer it started.
  const child = spawn(settings.python, ["-I", script, settings.context],
                      { stdio: ["pipe", "pipe", "ignore"], windowsHide: true, detached: !windows });
  let out = "";
  const killTree = () => {
    try {
      // This cleanup runs on the host; never resolve either tool from worker PATH.
      if (windows) spawn(settings.cmd, ["/d", "/s", "/c", settings.taskkill, "/PID", String(child.pid), "/T", "/F"],
                         { stdio: "ignore", windowsHide: true })
        .on("error", () => child.kill());
      else process.kill(-child.pid, "SIGKILL");
    } catch (error) { child.kill(); }
  };
  const stop = error => { clearTimeout(timer); if (child.pid) killTree(); reject(error); };
  const timer = setTimeout(() => stop(new Error("timeout")), settings.reviewMs);
  child.stdout.setEncoding("utf8");
  child.stdout.on("data", chunk => { out += chunk; if (out.length > 65536) stop(new Error("too much output")); });
  child.on("error", stop);
  child.on("close", code => { clearTimeout(timer); code === 0 ? resolve(out) : reject(new Error(`exit ${code}`)); });
  child.stdin.on("error", () => {});
  child.stdin.end(input);
});
const parse = value => {
  const match = /^([^/#]+)\\/([^#]+)$/.exec(value);
  if (!match) throw new Error("CLI Subagents: OpenCode models are written provider/model.");
  return { providerID: match[1], id: match[2] };
};
const same = (left, right) => !!left && !!right && left.providerID === right.providerID && left.id === right.id;
const restricted = model => model.providerID === "opencode" &&
  settings.restricted.some(item => item.endsWith("-") ? model.id.startsWith(item) : model.id === item);
export default {
  id: settings.id,
  async setup(ctx) {
    // Without the sandbox, the shell hook checks the command the tool hook approved a moment
    // earlier. Each approval lets one shell invocation of exactly that command, in exactly
    // that folder, start within approvalMs without a second review. Kept in this process only.
    const approvals = new Map();
    const approvalKey = (command, cwd) => typeof command === "string" && typeof cwd === "string" && absolutePath(cwd)
      ? JSON.stringify([command, resolvePath(cwd)]) : null;
    const grantApproval = approved => {
      const key = approved && approvalKey(approved.command, approved.cwd);
      if (!key) return;
      const now = Date.now();
      for (const [other, ends] of approvals) {
        const left = ends.filter(end => end > now);
        left.length ? approvals.set(other, left) : approvals.delete(other);
      }
      approvals.set(key, [...(approvals.get(key) || []), now + settings.approvalMs]);
    };
    const takeApproval = (command, cwd) => {
      const key = approvalKey(command, cwd);
      if (!key || !approvals.has(key)) return false;
      const now = Date.now();
      const left = approvals.get(key).filter(end => end > now);
      const found = left.length > 0;
      if (found) left.shift();
      left.length ? approvals.set(key, left) : approvals.delete(key);
      return found;
    };
    // A thrown Error rejects only this tool call (Tool.Error).
    if (settings.context) await ctx.tool.hook("execute.before", async event => {
      // The shell hook authorizes the actual invocation, including non-tool shell routes.
      const shell = ["shell", "bash"].includes(event.tool);
      if (settings.sandbox && shell) return;
      let answer;
      try {
        answer = JSON.parse(await check(JSON.stringify({ tool: event.tool, input: event.input })));
      } catch (error) {
        throw new Error("CLI Subagents review failed closed; this tool call was denied.");
      }
      if (!answer || answer.decision !== "auto_approve")
        throw new Error((answer && answer.reason) || "CLI Subagents review denied this tool call.");
      if (shell && !settings.sandbox) grantApproval(answer.approved);
    });
    SANDBOX_HOOK
    let selected;
    let main;
    // csa picked the model only when the job or csa's config named it.
    let compaction;
    const allowed = model => settings.guarded
      ? (same(model, selected) && (!restricted(model) || !!settings.model)) ||
        (same(model, compaction) && !restricted(model))
      : !restricted(model) || (!!settings.model && same(model, selected));
    await ctx.session.hook("model.request", async event => {
      if (allowed(event.model)) return;
      const name = `${event.model.providerID}/${event.model.id}`;
      throw new Error(restricted(event.model)
        ? `CLI Subagents blocked a request to ${name}: free models with data-use terms only run when the csa job names them (model=${name}).`
        : `CLI Subagents blocked a request to ${name}: read and edit jobs only use the job's model and the compaction agent's model.`);
    });
    // Agent and provider config are post-plugins; a prompt hook runs after their
    // activation, so native settings and denials keep their final precedence.
    await ctx.session.hook("prompt", async event => {
      if (!selected) {
        let copied = false;
        let buildModel;
        await ctx.agent.transform(editor => {
          // OpenCode's compaction agent may summarize long sessions on its own model.
          const summarizer = editor.get("compaction");
          if (summarizer && summarizer.model) compaction = { providerID: summarizer.model.providerID, id: summarizer.model.id };
          const build = editor.get("build");
          if (!build) return;
          buildModel = build.model;
          editor.update("csa-worker", item => {
            const id = item.id, name = item.name;
            Object.assign(item, structuredClone(build), { id, name, hidden: true, mode: "primary" });
            item.permissions = [...structuredClone(build.permissions), ...settings.permissions];
            if (settings.steps) item.steps = settings.steps;
            copied = true;
          });
        });
        if (!copied) throw new Error("CLI Subagents could not initialize the guarded worker agent.");
        let nativeDefault;
        await ctx.model.transform(editor => { nativeDefault = editor.default.get(); });
        // The user's model wins; csa's default only fills in when none is set.
        const base = settings.model ? parse(settings.model)
          : buildModel ? { providerID: buildModel.providerID, id: buildModel.id }
          : nativeDefault ? { providerID: nativeDefault.providerID, id: nativeDefault.modelID }
          : parse(settings.fallback);
        const variant = settings.variant || (!settings.model && buildModel && buildModel.variant) || undefined;
        selected = variant ? { ...base, variant } : base;
        main = event.sessionID;
      }
      // Full access leaves subagent sessions on whatever model OpenCode picks for them.
      if (!settings.guarded && event.sessionID !== main) return;
      // An explicit session model fails with "Model unavailable" or "Variant
      // unavailable" instead of OpenCode's silent fallback to its first free model.
      await ctx.session.switchModel({ sessionID: event.sessionID, model: selected });
    });
  }
};
'''.replace("SETTINGS", settings).replace("SANDBOX_HOOK", _sandbox_hook())


def _sandbox_hook() -> str:
    from cli_subagents.sandbox.integrations.opencode import hook_source

    return hook_source()
