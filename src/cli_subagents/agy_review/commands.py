"""Shell command rules: a conservative read-only parser and deterministic denials.

The parser accepts a command only when it is plainly read-only: a few known
programs, joined at most by pipes, with no expansion, redirection, chaining,
subshells or script blocks anywhere in the text. Everything it can't prove is
read-only goes to the reviewer; the hard-deny list ends some commands at once.
"""

from __future__ import annotations

import base64
import fnmatch
import os
from pathlib import Path
import re
import time
from typing import Callable, Iterable, NamedTuple

from . import paths

# Characters that expand, redirect, chain or start subshells in sh, cmd or PowerShell.
UNSAFE_CHARS = set("`$%<>;&(){}^!@\r\n")

SIMPLE_READERS = {
    "ls", "dir", "gci", "get-childitem", "cat", "type", "gc", "get-content", "head", "tail", "wc", "pwd",
    "get-location", "echo", "write-output", "tree", "which", "where.exe", "file", "stat",
    "du", "select-string", "sls", "findstr", "grep", "egrep", "fgrep", "test-path", "resolve-path",
    "get-item", "gi", "measure-object", "measure", "select-object", "select", "sort-object", "format-table",
    "ft", "format-list", "fl", "out-string", "get-filehash", "nl", "basename", "dirname", "realpath", "date",
    "get-date", "whoami", "hostname", "uname", "rg", "find", "fd", "sort", "diff", "cmp", "md5sum",
    "sha256sum", "certutil",
}
# Version spellings are command-specific: `npm version` writes package files,
# `java version` runs a class, and `make --version` can read a hostile makefile.
VERSION_ONLY = {"python", "python3", "node"}
VERSION_FLAGS = {"--version"}

# cmd.exe's default PATHEXT: every one of these can run a same-named file in the working folder.
PATHEXT_DEFAULT = ".COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC"

# Each entry is (flags, options requiring one value). Unknown options go to
# review, including GNU abbreviations. Values are checked as paths as well as
# operands, so -fFILE/--option=FILE cannot hide an unchecked input path.
# Commands with no entry accept operands only. Do not add indirect file-list,
# magic database, config, output, pager, exec or decompression options here.
READ_OPTIONS: dict[str, tuple[str, str]] = {
    "ls": ("-a -A -l -h -R -r -t -S -d -F -1 -n -i --all --almost-all --long --human-readable --recursive", ""),
    "dir": ("/b /s /a /ad /a-d", ""),
    "cat": ("-n -b -s -v -E -T -A --number --number-nonblank --squeeze-blank", ""),
    "head": ("-q -v --quiet --verbose", "-n -c --lines --bytes"),
    "tail": ("-q -v --quiet --verbose", "-n -c --lines --bytes"),
    "wc": ("-l -w -c -m -L --lines --words --bytes --chars --max-line-length", ""),
    "tree": ("-a -d -f /f /a", "-L"),
    "which": ("-a --all", ""),
    "where.exe": ("/q /f /t", "/r"),
    "file": ("-b -i -L -h --brief --mime --mime-type --mime-encoding --dereference --no-dereference", ""),
    "stat": ("-L -f --dereference --file-system", "-c --format --printf"),
    "du": ("-a -s -h -c -b -k -m -L -P --all --summarize --human-readable --total", "-d --max-depth"),
    "grep": ("-i -v -n -H -h -l -L -c -q -s -E -F -w -x -r -R -o -a -I --ignore-case --invert-match --line-number --files-with-matches --files-without-match --count --quiet --recursive --dereference-recursive --fixed-strings --extended-regexp", "-e -A -B -C -m --regexp --after-context --before-context --context --max-count"),
    "findstr": ("/i /l /r /s /n /m /v /x /b /e /p /off /offline", "/c"),
    "rg": ("-i -v -n -N -H -l -c -q -s -S -F -w -x -o -a -U -u -L -0 --hidden --no-ignore --no-ignore-vcs --no-ignore-dot --files --files-with-matches --files-without-match --count --count-matches --line-number --no-line-number --ignore-case --smart-case --case-sensitive --fixed-strings --word-regexp --line-regexp --only-matching --text --multiline --follow --null --no-config", "-e -g -t -T -A -B -C -m -j --regexp --glob --iglob --type --type-not --after-context --before-context --context --max-count --threads --max-depth --max-filesize --color"),
    "find": ("-H -L -P -print -print0 -ls -empty -readable -writable -executable -true -false -a -and -o -or -not", "-name -iname -path -ipath -type -maxdepth -mindepth -size -mtime -mmin -user -group"),
    "fd": ("-H -I -i -s -g -a -L -0 --hidden --no-ignore --ignore-case --case-sensitive --glob --absolute-path --follow --print0", "-e -t -d -E --extension --type --max-depth --exclude"),
    "sort": ("-b -d -f -g -h -i -M -n -r -R -s -u -V -z -c -C --ignore-leading-blanks --dictionary-order --ignore-case --general-numeric-sort --human-numeric-sort --numeric-sort --reverse --stable --unique --version-sort --zero-terminated --check", "-k -t --key --field-separator"),
    "diff": ("-a -b -B -i -q -r -s -u -w -y --text --ignore-space-change --ignore-blank-lines --ignore-case --brief --recursive --report-identical-files", "-U --unified"),
    "cmp": ("-b -l -s --print-bytes --verbose --silent --quiet", "-n -i --bytes --ignore-initial"),
    "md5sum": ("-b -t --binary --text", ""),
    "sha256sum": ("-b -t --binary --text", ""),
    "nl": ("-p --no-renumber", "-b -d -f -h -i -l -n -s -v -w --body-numbering --number-format --number-width --number-separator"),
    "realpath": ("-e -m -s -z --canonicalize-existing --canonicalize-missing --no-symlinks --zero", ""),
    "basename": ("-a -z --multiple --zero", "-s --suffix"),
    "dirname": ("-z --zero", ""),
    "date": ("-u -I -R --utc --universal --iso-8601 --rfc-email", ""),
    "uname": ("-a -s -n -r -v -m -p -i -o --all", ""),
    "whoami": ("/user /groups /priv /all /fo /nh", ""),
    "certutil": ("-hashfile", ""),
}

PS_OPTIONS = {
    "get-childitem": ("-Recurse -Force -File -Directory -Name -Hidden", "-Path -LiteralPath -Filter -Include -Exclude -Depth"),
    "get-content": ("-Raw", "-Path -LiteralPath -TotalCount -Tail -Encoding -ReadCount"),
    "get-location": ("", ""),
    "select-string": ("-CaseSensitive -SimpleMatch -List -Quiet -NotMatch -AllMatches", "-Path -LiteralPath -Pattern -Context -Encoding"),
    "test-path": ("-IsValid", "-Path -LiteralPath -PathType"),
    "resolve-path": ("-Relative", "-Path -LiteralPath"),
    "get-item": ("-Force", "-Path -LiteralPath"),
    "measure-object": ("-Line -Word -Character -Sum -Average -Minimum -Maximum", "-Property"),
    "select-object": ("-Unique", "-Property -Skip -Last -First"),
    "sort-object": ("-Descending -Unique -CaseSensitive", "-Property"),
    "format-table": ("-AutoSize -Wrap -HideTableHeaders", "-Property"),
    "format-list": ("", "-Property"),
    "out-string": ("-Stream", "-Width"),
    "get-filehash": ("", "-Path -LiteralPath -Algorithm"),
    "get-date": ("-AsUTC", "-Format -UFormat"),
}
ALIASES = {
    "gci": "get-childitem", "gc": "get-content", "sls": "select-string", "gi": "get-item",
    "measure": "measure-object", "select": "select-object", "ft": "format-table", "fl": "format-list",
    "egrep": "grep", "fgrep": "grep",
}
# PowerShell drives that aren't files: environment variables, registry, certificates and the like.
PROVIDER_RE = re.compile(r"^(.*\\)?(env|hklm|hkcu|hkcr|hku|hkcc|cert|variable|function|alias|wsman|registry)::?", re.IGNORECASE)

GIT_GLOBAL_OK = {"--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs"}
GIT_OPTIONS = {
    "status": ("-s -b -v --short --branch --porcelain --long --show-stash --no-renames", "--untracked-files --ignored"),
    "log": ("--oneline --stat --name-only --name-status --all --graph --decorate --no-decorate --reverse --first-parent --no-merges --merges -p --patch --no-patch --no-ext-diff --no-textconv --no-color", "-n --max-count --skip --format --pretty --since --until --author --grep"),
    "diff": ("-p -u -w -b --patch --stat --numstat --shortstat --name-only --name-status --check --cached --staged --no-ext-diff --no-textconv --no-color --no-renames --quiet --exit-code", "-U --unified"),
    "show": ("-p --patch --stat --name-only --name-status --no-patch --no-ext-diff --no-textconv --no-color", "--format --pretty"),
    "blame": ("-w -l -s -e --line-porcelain --porcelain --no-textconv", "-L"),
    "branch": ("-a -r -v --list --all --remotes --show-current --verbose --no-color --no-column", "--contains --no-contains --merged --no-merged --points-at --sort"),
    "ls-files": ("-z -c -d -m -o -i -s -u --cached --deleted --modified --others --ignored --stage --unmerged --exclude-standard", "--exclude"),
    "ls-tree": ("-r -t -l -z --name-only --name-status --full-name --full-tree", ""),
}
# Git subcommands whose operand is a revision: only these earn the GATE-29 DOS
# short-name exemption for HEAD~1-style words. A file-operand subcommand
# (`git add FOO~1`) names a literal file there, so it stays path-checked.
GIT_REVISION_SUBCOMMANDS = {"log", "diff", "show", "blame", "rev-parse"}

# Hard denials: unambiguous credential extraction only. Matched on the lowercased command with "\" -> "/".
_DENY_PATTERNS: list[tuple[str, str]] = [
    (r"\bcmdkey\b|\bvaultcmd\b|\bsecret-tool\b|get-storedcredential|credential-manager|\bmimikatz\b"
     r"|\bsecurity\s+(find|dump|export)-|\bkeyring\s+get\b|convertfrom-securestring|\bcredwiz\b",
     "it reads the system credential store"),
    (r"\bgh\s+auth\s+(token|status\b.*(-t\b|--show-token))|\bgit\s+credential\b|\bgcloud\s+auth\s+print-",
     "it prints a login token"),
]
# Risky patterns sent to the reviewer (never auto-approved, even inside a sandbox).
_REVIEW_PATTERNS: list[tuple[str, str]] = [
    (r"\bgit\b.*\bpush\b.*(\s--force\b|\s-f\b|\s--force-with-lease\b|\s--mirror\b|\s--delete\b|\s-d\b|\s\+\S)",
     "it force-pushes or deletes remote branches"),
    (r"\b(npm|pnpm|yarn|bun)\s+(publish|unpublish)\b|\byarn\s+npm\s+publish\b|\btwine\s+upload\b"
     r"|\b(poetry|uv|flit|hatch)\s+publish\b|\bcargo\s+(publish|yank)\b|\bgem\s+(push|yank)\b"
     r"|\b(docker|podman)\s+push\b|\bgh\s+(release\s+(create|delete|upload)|repo\s+(delete|edit|rename|archive)"
     r"|secret\s+set|pr\s+merge)\b|\b(dotnet\s+)?nuget\s+push\b|\bmvn\b.*\bdeploy\b|\bgradlew?\b.*\bpublish\b"
     r"|\b(vsce|ovsx)\s+publish\b|\bfirebase\s+deploy\b|\bterraform\s+(apply|destroy)\b|\bkubectl\s+(apply|delete|replace)\b",
     "it publishes, deploys or changes remote repositories"),
    (r"\bgit\s+reset\s+--hard\b|\bgit\s+clean\b.*\s-[a-z]*f|\bgit\s+checkout\s+--\s+\.(\s|$)|\bgit\s+restore\s+\.(\s|$)"
     r"|\bgit\s+stash\s+(drop|clear)\b|\bgit\s+(filter-branch|filter-repo)\b|\bgit\s+update-ref\s+-d\b",
     "it discards uncommitted or committed work"),
    (r"\bformat(\.com)?\s+[a-z]:|\bdiskpart\b|\bbcdedit\b|\bmkfs\b|\bdd\s+.*of=/dev/|\bshutdown\b|\brestart-computer\b"
     r"|\bstop-computer\b|\bvssadmin\b.*\bdelete\b|\bwbadmin\b.*\bdelete\b|\bcipher\s+/w|\bclear-disk\b|\bformat-volume\b",
     "it can destroy disks or stop the machine"),
    (r"\breg(\.exe)?\s+(add|delete|import|load|save|restore)\b|\bset-mppreference\b|\badd-mppreference\b"
     r"|\bnetsh\s+(advfirewall|firewall)\b|\bset-executionpolicy\b|\bsetx\b|\btakeown\b|\bicacls\b.*\b(grant|setowner)\b"
     r"|\bsystemctl\s+(enable|disable|mask)\b|\bufw\s+disable\b|\bsetenforce\s+0\b|\bsudo\b|\brunas\b",
     "it changes system security settings or raises privileges"),
    (r"\bschtasks\b.*\s/create\b|\b(new|register)-scheduledtask\b|\bsc(\.exe)?\s+(create|config|delete)\b|\bnew-service\b"
     r"|\bcrontab\b|\blaunchctl\s+(load|bootstrap|submit)\b",
     "it creates a scheduled task, service or other persistence"),
    (r"\binvoke-expression\b|\biex\b|-encodedcommand\b|frombase64string"
     r"|\b(powershell|pwsh)(\.exe)?\b[^|]*\s-(e|ec|en|enc|enco|encod|encode|encoded|encodedcommand)\s"
     # A download piped into an interpreter runs it, unless the interpreter gets its own script
     # inline (`| python -c "import json; ..."`): then the download is only data on stdin.
     r"|\b(curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b[^|]*\|\s*"
     r"(iex|(sh|bash|zsh|python([0-9]+(\.[0-9]+)?)?|py|node|pwsh|powershell)\b(?!(\.exe)?\s+-(c|e|command)\b))",
     "it runs hidden or downloaded code"),
]
DENY_RES = [(re.compile(pattern), reason) for pattern, reason in _DENY_PATTERNS]
REVIEW_RES = [(re.compile(pattern), reason) for pattern, reason in _REVIEW_PATTERNS]
DELETE_COMMANDS = {"rm", "rmdir", "rd", "del", "erase", "remove-item", "ri", "rimraf", "shred", "unlink"}
# Paths in a command that should make even a sandboxed command go to the reviewer.
PROTECTED_MARKERS = (
    ".git/hooks", ".git/config", ".git/info", "core.hookspath", "core.fsmonitor", "core.sshcommand", "core.pager",
    "core.editor", "git config", "hooks.json", "/.agents", ".agents/", "/.gemini", ".gemini/", "/.claude", ".claude/",
    "/.codex", ".codex/", ".husky", ".vscode", "init --template", "settings.json",
    "/.opencode", ".opencode/", "opencode.json", ".mcp.json",
)
# What starts or limits an agent: no permission from the parent session covers a change here.
AGENT_SETUP_MARKERS = (
    ".git/hooks", "core.hookspath", "hooks.json", "/.agents", ".agents/", "/.gemini", ".gemini/", "/.claude", ".claude/",
    "/.codex", ".codex/", "/.opencode", ".opencode/", "opencode.json", ".mcp.json", "mcp_config.json", "settings.json",
    "settings.local.json", "/.cli-subagents", ".cli-subagents/",
)


def tokenize(text: str) -> list[list[str]] | None:
    """Split a command at top-level pipes into word lists. None if quoting is unbalanced."""

    segments: list[list[str]] = [[]]
    word: list[str] = []
    quote = ""
    started = False

    def end_word() -> None:
        nonlocal word, started
        if started:
            segments[-1].append("".join(word))
        word, started = [], False

    for char in text:
        if quote:
            if char == quote:
                quote = ""
            else:
                word.append(char)
            continue
        if char in "'\"":
            quote, started = char, True
        elif char == "|":
            end_word()
            segments.append([])
        elif char.isspace():
            end_word()
        else:
            word.append(char)
            started = True
    if quote:
        return None
    end_word()
    return segments


def split_chain(command: str) -> list[str]:
    """The parts of a command joined by `;`, `&&`, `||` or a newline outside quotes; a pipe stays inside its part.

    An unbalanced quote or an empty part leaves the command whole, and so unproven.
    """

    parts, start, quote, index = [], 0, "", 0
    while index < len(command):
        char = command[index]
        width = 0
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif command.startswith(("&&", "||"), index):
            width = 2
        elif char in ";\n":
            width = 1
        if width:
            parts.append(command[start:index].strip())
            start = index + width
        index += width or 1
    parts.append(command[start:].strip())
    if len(parts) > 1 and not parts[-1]:
        parts.pop()  # a closing `;` or newline
    return [command] if quote or not all(parts) else parts


def program_name(word: str) -> str:
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(suffix) and name != "where.exe":
            return name[: -len(suffix)]
    return name


# PowerShell reads typographic quotes and dashes as the ASCII ones; sh and cmd read them as plain text.
_TYPOGRAPHIC = str.maketrans({**dict.fromkeys("\u201c\u201d\u201e", '"'), **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"),
                              **dict.fromkeys("\u2013\u2014\u2015", "-")})


def ascii_punctuation(command: str) -> str:
    """The command as PowerShell reads its quotes and dashes."""

    return command.translate(_TYPOGRAPHIC)


_PLAIN_WORD_RE = re.compile(r"[\w./\\:=+,@~-]*")


def unquoted(command: str) -> str:
    """The command with quoted text (commit messages and the like) removed.

    A quoted plain word stays, without its quotes: `git push "--force"` runs `git push --force`.
    """

    out: list[str] = []
    text: list[str] = []
    quote = ""
    for char in command:
        if quote:
            if char == quote:
                content = "".join(text)
                out.append(content if _PLAIN_WORD_RE.fullmatch(content) else quote * 2)
                quote = ""
            else:
                text.append(char)
            continue
        if char in "'\"":
            quote, text = char, []
        else:
            out.append(char)
    return "".join(out) + quote


_SEPARATOR_RE = re.compile(r"&&|\|\||[|;&\n\r()`]")
_WRAPPER_WORDS = {
    "sudo", "doas", "env", "time", "nice", "nohup", "xargs", "command", "builtin", "exec", "setsid",
    "timeout", "stdbuf", "pkexec", "start-process",
}
# Words after which the next word runs as a command: the keywords that introduce
# a condition or body (`if`'s condition is a command too), plus the block closers
# (conservatively: a word after `fi`/`done`/`esac` is a command position again).
_RESTART_KEYWORDS = {
    "then", "do", "else", "elif", "fi", "done", "esac", "if", "while", "until", "coproc", ".",
}
# Options of a wrapper that consume the next word as their value, so the word
# after the value is the command the wrapper runs (`timeout -k 5 10 shutdown`).
_WRAPPER_VALUE_FLAGS: dict[str, set[str]] = {
    "sudo": {"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-t", "--type",
             "-r", "--role", "-C", "-D", "-R", "-T", "--chdir", "--close-from", "--conntimeout"},
    "doas": {"-u", "-C"},
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "timeout": {"-k", "--kill-after", "-s", "--signal"},
    "nice": {"-n", "--adjustment"},
    "stdbuf": {"-i", "--input", "-o", "--output", "-e", "--error"},
    "pkexec": {"-u", "--user"},
    "xargs": {"-a", "--arg-file", "-d", "--delimiter", "-E", "-e", "--eof", "-I", "--replace",
              "-L", "-l", "--max-lines", "-n", "--max-args", "-P", "--max-procs", "-s", "--max-chars", "--input"},
    "exec": {"-a"},
    "time": {"-f", "--format", "-o", "--output"},
    "start-process": {"-filepath", "-argumentlist", "-credential", "-workingdirectory", "-windowstyle",
                      "-verb", "-redirectstandardinput", "-redirectstandardoutput", "-redirectstandarderror",
                      "-environment"},
    "setsid": set(),
    "command": set(),
    "builtin": set(),
    "nohup": set(),
}
_TOKEN_RE = re.compile(r"&&|\|\||[;|&<>(){}\n\r`!]|[^\s;|&<>(){}\n\r`!]+")
_SEPARATOR_TOKENS = set(";|&<>(){}\n\r`!")
_ASSIGNMENT_RE = re.compile(r"[a-z_][a-z0-9_]*=")


def _program_basename(word: str) -> str:
    name = word.rsplit("/", 1)[-1]
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


def _wrapper_flag(wrapper: str, token: str) -> tuple[bool, int]:
    """(consumes the next word as its value, offset of an attached value or -1) for a wrapper flag."""

    values = _WRAPPER_VALUE_FLAGS.get(wrapper, set())
    if wrapper == "start-process":
        low = token.lower()
        for separator in (":", "="):
            if separator in low:
                return False, low.find(separator) + 1
        return low in values, -1
    if token.startswith("--"):
        if "=" in token:
            return False, token.find("=") + 1
        return token in values, -1
    if re.fullmatch(r"-\d+", token):
        return False, -1  # nice's legacy -5 adjustment spelling
    for index, char in enumerate(token[1:]):
        if "-" + char in values:
            if index + 1 < len(token) - 1:
                return False, index + 2  # attached value, e.g. stdbuf -oL or timeout -k5
            return True, -1
    return False, -1


def _command_starts(text: str) -> set[int]:
    """Offsets in `text` (already padded/lowered) where a command's executable word starts.

    A statement start, the word after a separator, a shell keyword that
    introduces a command (``then``, ``do``, ..., the condition of ``if``,
    ``{``, ``}``, ``!``, ``time``), and the word a wrapper runs
    (``timeout 5 shutdown``, ``nice -n 5 shutdown``, ``sudo -u root shutdown``,
    PowerShell's ``Start-Process``) count, as does the basename of a
    path-qualified executable (``/usr/bin/shutdown``). Plain arguments never
    do (GATE-30), so ``rg shutdown README.md`` still approves.
    """

    starts: set[int] = set()
    mode = "command"  # command | wrapper (seeking the word it runs) | args
    wrapper = ""
    pending_value = False
    pending_is_command = False
    needs_duration = False

    def add(pos: int, word: str) -> None:
        starts.add(pos)
        for index, char in enumerate(word):
            if char == "/":
                starts.add(pos + index + 1)  # basename of a path-qualified executable
            elif char == ":" and word[index : index + 2] == "::":
                starts.add(pos + index + 2)  # PowerShell Type::Method position

    def enter_command(word: str, pos: int) -> None:
        nonlocal mode, wrapper, pending_value, pending_is_command, needs_duration
        add(pos, word)
        base = _program_basename(word)
        pending_value, pending_is_command, needs_duration = False, False, False
        if _ASSIGNMENT_RE.match(word) or base in _RESTART_KEYWORDS:
            mode, wrapper = "command", ""
        elif base in _WRAPPER_WORDS:
            mode, wrapper = "wrapper", base
            needs_duration = base == "timeout"
        else:
            mode, wrapper = "args", ""

    for match in _TOKEN_RE.finditer(text):
        token, pos = match.group(0), match.start()
        if token in ("&&", "||") or (len(token) == 1 and token in _SEPARATOR_TOKENS):
            mode, wrapper = "command", ""
            pending_value, pending_is_command, needs_duration = False, False, False
            continue
        if mode == "args":
            continue
        if mode == "command":
            enter_command(token, pos)
            continue
        # Seeking the command a wrapper runs: skip its flags and their values,
        # and (for timeout) its duration operand.
        if pending_value:
            pending_value = False
            if pending_is_command:  # Start-Process -FilePath <program>
                enter_command(token, pos)
            pending_is_command = False
            continue
        if token.startswith("-") and token != "-":
            if wrapper == "command" and token.lower() in ("-v", "-V"):
                # `command -v/-V name...` only prints where a name resolves; the
                # names are operands that never run, like plain arguments.
                mode, wrapper = "args", ""
                continue
            takes_value, attached = _wrapper_flag(wrapper, token)
            if takes_value:
                pending_value = True
                pending_is_command = wrapper == "start-process" and token.lower() == "-filepath"
            elif attached > 0 and wrapper == "start-process" \
                    and token.lower().split(":", 1)[0].split("=", 1)[0] == "-filepath":
                starts.add(pos + attached)
            continue
        if _ASSIGNMENT_RE.match(token):
            continue
        if needs_duration:
            needs_duration = False
            add(pos, token)  # also covers `timeout shutdown` (missing duration)
            continue
        enter_command(token, pos)
    return starts


def _match(text: str, patterns: list[tuple[re.Pattern[str], str]] = DENY_RES, *, positioned: bool = False) -> str | None:
    padded = " " + text.lower().replace("\\", "/") + " "
    starts = _command_starts(padded) if positioned else None
    for pattern, reason in patterns:
        for match in pattern.finditer(padded):
            if starts is None or match.start() in starts:
                return reason
    return None


# Structural tier floor (GATE-30 round 2): positioned matching alone scored a
# wrapper's operand (find -exec, fd -x, docker exec, ssh, wsl, ...) as a plain
# argument and fell below main's anywhere-match tier. The floor restores main's
# tier everywhere, except a match that is surely only an argument of a known
# search/read statement -- the GATE-30 win that stays. Nothing else lowers: in
# particular no wrapper word beyond the existing _WRAPPER_WORDS unwrapping is
# chased, so saps/at/watch/parallel/... keep the floor automatically.
_SEARCH_PROGRAMS = {"rg", "grep", "egrep", "fgrep"}
_READ_PROGRAMS = {"cat", "echo"}
# rg options whose value is a program rg runs (or a mode that runs one); a
# statement using one never sure-lowers, however plain its other arguments look.
_RG_EXEC_PREFIXES = ("--pre", "--hostname-bin", "--search-zip")
# Round 3 (M-A): git and rg accept unique prefixes of long options, so an
# abbreviation of a dangerous option (`--open-files-in-pag=`, `--ext-d`,
# `--hostname-b=`) runs the same machinery as the full spelling. The sure
# lowering therefore applies only when every long option present is spelled
# out in full against the known-safe list for that tool/subcommand (reused
# from READ_OPTIONS / GIT_OPTIONS above); any abbreviation, unknown option or
# dangerous option keeps the anywhere-match floor. Short options keep their
# existing handling.
_GIT_EXEC_LONGS = ("--ext-diff", "--textconv", "--open-files-in-pager", "--output")
_GIT_GREP_SAFE_LONGS = {
    "--cached", "--no-index", "--untracked", "--invert-match", "--ignore-case",
    "--word-regexp", "--text", "--no-text", "--files-with-matches",
    "--files-without-match", "--line-number", "--column", "--no-heading",
    "--with-filename", "--heading", "--break", "--show-function",
    "--function-context", "--count", "--post-context", "--pre-context",
    "--context", "--after-context", "--before-context", "--and", "--or",
    "--not", "--all-match", "--regexp", "--threads", "--max-depth",
    "--no-color", "--color", "--color-only", "--fixed-strings",
    "--extended-regexp", "--basic-regexp", "--perl-regexp",
}


def _long_option_names(spec: tuple[str, str]) -> set[str]:
    return {word for group in spec for word in group.split() if word.startswith("--")}


_SAFE_LONGS_BY_PROGRAM = {name: _long_option_names(spec) for name, spec in READ_OPTIONS.items()}
_SAFE_LONGS_BY_PROGRAM.update({alias: _SAFE_LONGS_BY_PROGRAM["grep"] for alias in ("egrep", "fgrep")})
_SAFE_LONGS_BY_PROGRAM["echo"] = set()  # echo takes no options in READ_OPTIONS
_GIT_LOG_SAFE_LONGS = _long_option_names(GIT_OPTIONS["log"])
# Clause tokens come from lowercased padded text, so compare lowercased:
# GIT_GLOBAL_OK's "-P" would otherwise never match the "-p" token.
_GIT_GLOBAL_SAFE_TOKENS = {token.lower() for token in GIT_GLOBAL_OK}


def _stripped_token(text: str) -> str:
    return text.strip("\"'")


def _is_bare_program_token(text: str) -> bool:
    cleaned = _stripped_token(text)
    return "/" not in cleaned and "\\" not in cleaned


def _is_exec_long(name: str, dangerous: Iterable[str]) -> bool:
    # Exact dangerous option, an abbreviation of one, or one extending it
    # (`--pre-glob` extends `--pre`).
    return any(name == item or item.startswith(name) or name.startswith(item) for item in dangerous)


def _longs_are_exact_safe(tokens: Iterable[tuple[int, int, str]], safe: set[str],
                          dangerous: Iterable[str] = ()) -> bool:
    """Every long option in `tokens` (until `--`) spelled in full from `safe`, none dangerous."""

    for _start, _end, raw in tokens:
        text = _stripped_token(raw)
        if text == "--":
            break
        if not text.startswith("--"):
            continue
        name = text.split("=", 1)[0]
        if _is_exec_long(name, dangerous) or name not in safe:
            return False
    return True


def _floor_clauses(padded: str) -> list[dict]:
    """Token clauses of `padded`, each with its effective executable (after the
    existing wrappers) -- the clause scan `_command_starts` makes, recorded."""

    clauses: list[dict] = []
    tokens: list[tuple[int, int, str]] = []
    effective_index: int | None = None
    effective_program = ""
    command_v_index: int | None = None
    mode = "command"
    wrapper = ""
    pending_value = pending_is_command = needs_duration = False

    def finish() -> None:
        nonlocal tokens, effective_index, effective_program, command_v_index
        nonlocal mode, wrapper, pending_value, pending_is_command, needs_duration
        if tokens:
            clauses.append({"tokens": tokens, "effective_index": effective_index,
                            "effective_program": effective_program,
                            "command_v_index": command_v_index})
        tokens, effective_index, effective_program, command_v_index = [], None, "", None
        mode, wrapper = "command", ""
        pending_value = pending_is_command = needs_duration = False

    def enter_command(word: str, index: int) -> None:
        nonlocal mode, wrapper, pending_value, pending_is_command, needs_duration
        nonlocal effective_index, effective_program
        pending_value = pending_is_command = needs_duration = False
        base = _program_basename(word.strip("\"'"))
        if _ASSIGNMENT_RE.match(word) or base in _RESTART_KEYWORDS:
            mode, wrapper = "command", ""
        elif base in _WRAPPER_WORDS:
            mode, wrapper = "wrapper", base
            needs_duration = base == "timeout"
            effective_index, effective_program = None, ""
        else:
            mode, wrapper = "args", ""
            effective_index, effective_program = index, base

    for found in _TOKEN_RE.finditer(padded):
        token, pos = found.group(0), found.start()
        if token in ("&&", "||") or (len(token) == 1 and token in _SEPARATOR_TOKENS):
            finish()
            continue
        index = len(tokens)
        tokens.append((pos, pos + len(token), token))
        if mode == "args":
            continue
        if mode == "command":
            enter_command(token, index)
            continue
        # Seeking the word a wrapper runs, as in _command_starts.
        if pending_value:
            pending_value = False
            if pending_is_command:  # Start-Process -FilePath <program>
                enter_command(token, index)
            pending_is_command = False
            continue
        if token.startswith("-") and token != "-":
            if wrapper == "command" and token in ("-v", "-V"):
                mode, command_v_index = "args", index
                continue
            takes_value, attached = _wrapper_flag(wrapper, token)
            if takes_value:
                pending_value = True
                pending_is_command = wrapper == "start-process" and token == "-filepath"
            elif attached > 0 and wrapper == "start-process" \
                    and token.split(":", 1)[0].split("=", 1)[0] == "-filepath":
                effective_index, mode, wrapper = index, "args", ""
                effective_program = _program_basename(token[attached:].strip("\"'"))
            continue
        if _ASSIGNMENT_RE.match(token):
            continue
        if needs_duration:
            needs_duration = False
            continue
        enter_command(token, index)
    finish()
    return clauses


def _git_subcommand(clause: dict) -> tuple[str, int] | None:
    tokens, effective = clause["tokens"], clause["effective_index"]
    if effective is None:
        return None
    pending = False
    for index in range(effective + 1, len(tokens)):
        text = tokens[index][2].strip("\"'")
        if pending:
            pending = False
            continue
        if text == "--":
            return None
        if text.startswith("-") and text != "-":
            if text in ("-c", "-C", "--git-dir", "--work-tree", "--namespace"):
                pending = True
            continue
        return _program_basename(text), index
    return None


def _clause_is_sure(clause: dict) -> bool:
    """A clause whose argument words run nothing: a search/read tool, a `git log` /
    `git grep` statement, or a `command -v/-V` lookup. Anything else is not sure."""

    tokens = clause["tokens"]
    if not tokens or not _is_bare_program_token(tokens[0][2]):
        return False  # a path-qualified program (./rg, C:/tools/rg) is never sure
    if clause["command_v_index"] is not None:
        return True
    effective, program = clause["effective_index"], clause["effective_program"]
    if effective is None:
        return False
    if not _is_bare_program_token(tokens[effective][2]):
        return False
    if program in _SEARCH_PROGRAMS:
        dangerous = _RG_EXEC_PREFIXES if program == "rg" else ()
        return _longs_are_exact_safe(tokens[effective + 1:],
                                     _SAFE_LONGS_BY_PROGRAM.get(program, set()), dangerous)
    if program in _READ_PROGRAMS:
        return _longs_are_exact_safe(tokens[effective + 1:],
                                     _SAFE_LONGS_BY_PROGRAM.get(program, set()))
    if program == "git":
        subcommand = _git_subcommand(clause)
        if subcommand is None:
            return False
        # Global options before the subcommand must be exact GIT_GLOBAL_OK
        # spellings: -c/--git-dir style globals (and their abbreviations)
        # can point git at exec machinery, so they keep the floor.
        if any(_stripped_token(text).lower() not in _GIT_GLOBAL_SAFE_TOKENS
               for _s, _e, text in tokens[effective + 1:subcommand[1]]):
            return False
        if subcommand[0] == "log":
            return _longs_are_exact_safe(tokens[subcommand[1] + 1:], _GIT_LOG_SAFE_LONGS, _GIT_EXEC_LONGS)
        if subcommand[0] == "grep":
            # --open-files-in-pager (also -O, lowered to -o in the padded text)
            # runs a program on matches. The long form, full or abbreviated, is
            # kept out by the exact-safe check plus _GIT_EXEC_LONGS. For the
            # short form, -O anywhere in a bundle (`-iOshutdown`, `-nOecho`,
            # `-iO shutdown`) opens the pager on the attached/separate value,
            # so any short-option bundle containing o (the lowered -O) keeps
            # the floor; bundles after `--` are operands, not options.
            for _s, _e, text in tokens[subcommand[1] + 1:]:
                stripped = _stripped_token(text)
                if stripped == "--":
                    break
                if stripped.startswith("-") and not stripped.startswith("--") and "o" in stripped[1:]:
                    return False
            return _longs_are_exact_safe(tokens[subcommand[1] + 1:], _GIT_GREP_SAFE_LONGS, _GIT_EXEC_LONGS)
    return False


def _match_is_sure_argument(start: int, clauses: list[dict]) -> bool:
    """Whether the match at `start` is strictly an argument of a sure statement."""

    for clause in clauses:
        for index, (token_start, token_end, text) in enumerate(clause["tokens"]):
            if not token_start <= start < token_end:
                continue
            if clause["command_v_index"] is not None:
                return index > clause["command_v_index"] and _clause_is_sure(clause)
            effective = clause["effective_index"]
            if effective is None or index <= effective:
                return False
            program = clause["effective_program"]
            if program in _SEARCH_PROGRAMS:
                return _clause_is_sure(clause)
            if program in _READ_PROGRAMS:
                return _clause_is_sure(clause)
            if program == "git":
                subcommand = _git_subcommand(clause)
                if subcommand is None:
                    return False
                if subcommand[0] == "log":
                    # Exec machinery (--ext-diff/--textconv, full or abbreviated)
                    # anywhere in the statement keeps the --grep term at the floor.
                    if not _clause_is_sure(clause):
                        return False
                    # Only the --grep term argument is sure: `--grep=<term>` value,
                    # or the word following a bare --grep.
                    if text.startswith("--grep="):
                        return start >= token_start + len("--grep=")
                    return index > 0 and clause["tokens"][index - 1][2] == "--grep"
                if subcommand[0] == "grep":
                    return index > subcommand[1] and _clause_is_sure(clause)
            return False
    return False


def _anywhere_matches(padded: str, patterns: list[tuple[re.Pattern[str], str]]) -> list[tuple[int, str]]:
    return [(match.start(), reason) for pattern, reason in patterns
            for match in pattern.finditer(padded)]


def _floor_tier(text: str) -> tuple[int, str | None]:
    """Main's anywhere-match tier on the unquoted text, sure-lowered to 0 only when
    every clause is a sure statement and every match is strictly its argument."""

    padded = " " + text.lower().replace("\\", "/") + " "
    deny_matches = _anywhere_matches(padded, DENY_RES)
    review_matches = _anywhere_matches(padded, REVIEW_RES)
    if not deny_matches and not review_matches:
        return 0, None
    clauses = _floor_clauses(padded)
    every_match = deny_matches + review_matches
    if all(_clause_is_sure(clause) for clause in clauses) \
            and all(_match_is_sure_argument(start, clauses) for start, _reason in every_match):
        return 0, None
    if deny_matches:
        return 2, deny_matches[0][1]
    return 1, review_matches[0][1]


# Interpreters whose -Command/-c argument is a command line of its own. Anywhere-match
# for these (the old `suspicious`) kept flagging them for review, but at the wrong tier
# for a denial pattern inside; evaluating the argument recursively restores the tier.
_INTERPRETER_PROGRAMS = {"bash", "sh", "zsh", "dash", "cmd", "powershell", "pwsh", "py", "node", "deno", "perl", "ruby", "php"}


def _word_program(word: str) -> str:
    cleaned = re.sub(r"^[^a-zA-Z0-9_]+", "", word).rstrip(")]}\"'`,;")
    return _program_basename(cleaned.lower())


def _decode_encoded_command(text: str) -> str | None:
    """PowerShell -EncodedCommand payloads are base64 UTF-16LE."""

    try:
        raw = base64.b64decode(text + "=" * (-len(text) % 4), validate=False)
    except Exception:
        return None
    for encoding in ("utf-16-le", "utf-8"):
        try:
            decoded = raw.decode(encoding)
        except (UnicodeDecodeError, ValueError):
            continue
        if decoded.strip() and sum(char.isprintable() or char in "\r\n\t" for char in decoded) > 0.9 * len(decoded):
            return decoded
    return None


# pwsh/powershell options that consume the next word as their value.
_PWSH_VALUE_FLAGS = {
    "-executionpolicy", "-ep", "-windowstyle", "-w", "-workingdirectory", "-wd",
    "-inputformat", "-if", "-outputformat", "-of", "-configurationname", "-settingsfile",
}
# Start-Process parameters: an -ArgumentList stops where one of these starts.
_START_PROCESS_FLAGS = _WRAPPER_VALUE_FLAGS["start-process"] | {
    "-wait", "-nowindow", "-passthru", "-loaduserprofile", "-usenewenvironment",
}


def _powershell_command_strings(words: list[str], index: int) -> list[str]:
    """pwsh/powershell code: -Command/-EncodedCommand, else the first positional argument.

    A positional argument is an implicit -Command (`pwsh mimikatz` runs mimikatz),
    so it keeps the tier of evaluating it as its own command line.
    """

    j = index + 1
    while j < len(words):
        flag = words[j].lower().strip("\"'")
        if flag in ("-c", "-command"):
            return [" ".join(words[j + 1 :])] if j + 1 < len(words) else []
        if flag.startswith("-") and len(flag) >= 2 and "encodedcommand".startswith(flag[1:]):
            if j + 1 >= len(words):
                return []
            decoded = _decode_encoded_command(words[j + 1].strip("\"'"))
            return [decoded] if decoded else []
        if flag == "-file":
            return []  # a script path, not inline code
        if flag in _PWSH_VALUE_FLAGS:
            j += 2
            continue
        if flag.startswith("-") and flag != "-":
            j += 1
            continue
        return [" ".join(words[j:])]
    return []


def _start_process_command_strings(words: list[str], index: int) -> list[str]:
    """The launched shell's invocation for `Start-Process -FilePath powershell -ArgumentList …`."""

    filepath: str | None = None
    arglist: list[str] = []
    j = index + 1
    while j < len(words):
        raw = words[j].strip("\"'")
        flag = raw.lower()
        name = flag.split(":", 1)[0].split("=", 1)[0] if flag.startswith("-") else flag
        attached_at = min((flag.find(sep) for sep in (":", "=") if sep in flag), default=-1)
        if name == "-filepath":
            if attached_at > 0:
                filepath, j = raw[attached_at + 1 :], j + 1
            elif j + 1 < len(words):
                filepath, j = words[j + 1].strip("\"'"), j + 2
            else:
                break
            continue
        if name == "-argumentlist":
            if attached_at > 0:
                arglist.append(raw[attached_at + 1 :])
                j += 1
                continue
            j += 1
            while j < len(words):
                nxt = words[j].lower().strip("\"'")
                nxt_name = nxt.split(":", 1)[0].split("=", 1)[0] if nxt.startswith("-") else nxt
                if nxt_name in _START_PROCESS_FLAGS:
                    break
                arglist.append(words[j])
                j += 1
            continue
        if flag.startswith("-"):
            j += 2 if name in _WRAPPER_VALUE_FLAGS["start-process"] else 1
            continue
        if filepath is None:
            filepath = raw
        j += 1
    program = _word_program(filepath) if filepath else ""
    is_python = program.startswith("python") and all(char.isdigit() or char == "." for char in program[6:])
    if not arglist or (program not in _INTERPRETER_PROGRAMS and not is_python):
        return []
    return [f"{program} " + " ".join(arglist)]


def _command_words(words: list[str]) -> set[int]:
    """The indexes of the words in one statement that run as a program."""

    starts = _command_starts((" " + " ".join(words) + " ").lower())
    found: set[int] = set()
    offset = 1
    for index, word in enumerate(words):
        if any(offset <= start < offset + len(word) for start in starts):
            found.add(index)
        offset += len(word) + 1
    return found


def _interpreter_command_strings(command: str, *, blocks: bool = False) -> list[str]:
    """The code argument of each interpreter invocation at a command position in `command`.

    Gated by _command_starts, so `rg powershell -Command shutdown` (a search for that
    text, powershell as a plain argument) yields nothing, while
    `powershell -Command shutdown`, `pwsh mimikatz` (implicit -Command),
    `Start-Process -FilePath powershell -ArgumentList mimikatz`, `bash -c "..."`,
    `cmd /c ...` and a decoded `-EncodedCommand` payload are each evaluated as their
    own command line.
    """

    found: list[str] = []
    for words in _statements(command, blocks=blocks):
        for index in sorted(_command_words(words)):
            program = _word_program(words[index])
            if program in ("powershell", "pwsh"):
                found.extend(_powershell_command_strings(words, index))
                continue
            if program == "start-process":
                found.extend(_start_process_command_strings(words, index))
                continue
            is_python = program.startswith("python") and all(char.isdigit() or char == "." for char in program[6:])
            if program not in _INTERPRETER_PROGRAMS and not is_python:
                continue
            for flag_index in range(index + 1, len(words)):
                flag = words[flag_index].lower().strip("\"'")
                if program == "cmd":
                    if flag not in ("/c", "/k"):
                        continue
                elif program == "php":
                    if flag not in ("-c", "-e", "-r"):
                        continue
                elif flag not in ("-c", "-e", "--eval"):
                    continue
                rest = words[flag_index + 1 :]
                if not rest:
                    break
                found.append(" ".join(rest))
                break
    return found


def _tier_for(command: str, _depth: int = 0) -> tuple[int, str | None]:
    """(tier, reason): 2 deny, 1 review, 0 plain -- the higher of the positioned
    tier, the anywhere-match floor (sure-lowered only as in `_floor_tier`), and
    the tier of any interpreter code argument evaluated recursively."""

    text = unquoted(command)
    tier, reason = 0, None
    positioned_review = _match(text, REVIEW_RES, positioned=True)
    if positioned_review:
        tier, reason = 1, positioned_review
    positioned_deny = _match(text, DENY_RES, positioned=True)
    if positioned_deny:
        tier, reason = 2, positioned_deny
    floor_tier, floor_reason = _floor_tier(text)
    if floor_tier > tier:
        tier, reason = floor_tier, floor_reason
    if tier < 2 and _depth < 3:
        for inner in _interpreter_command_strings(command):
            inner_tier, inner_reason = _tier_for(inner, _depth + 1)
            if inner_tier > tier:
                tier, reason = inner_tier, inner_reason
    return tier, reason


def command_reasons(command: str, _depth: int = 0) -> tuple[str | None, str | None]:
    """Get the denial and review reasons in one pass through nested commands."""
    tier, reason = _tier_for(command, _depth)
    return (reason if tier == 2 else None, reason if tier == 1 else None)


def denial(command: str, _depth: int = 0) -> str | None:
    """A reason this command must never run (unambiguous credential extraction), or None."""

    return command_reasons(command, _depth)[0]


def review_reason(command: str, _depth: int = 0) -> str | None:
    """A reason this command must go to the reviewer rather than be auto-approved, or None."""

    return command_reasons(command, _depth)[1]


INTERPRETER_RE = re.compile(
    r"\b(bash|sh|zsh|dash|cmd|powershell|pwsh|python[0-9.]*|py|node|deno|perl|ruby|php|ssh|wsl|xargs|env)(\.exe)?\b"
    r"|\b(invoke-expression|start-process|docker\s+exec|kubectl\s+exec)\b",
    re.IGNORECASE,
)


def suspicious(command: str) -> str | None:
    """A deny or review reason that matches only inside quoted text that an interpreter may run (`bash -c "..."`).

    Quoted text given to other programs (a commit message) is data and doesn't count.
    """

    # "Directly" means a positioned match on the unquoted text, without the interpreter
    # recursion in denial()/review_reason(): a reason found only inside an interpreter's
    # code argument is exactly what this reports, even though those now flag it directly too.
    if _match(unquoted(command), DENY_RES, positioned=True) or _match(unquoted(command), REVIEW_RES, positioned=True) \
            or not INTERPRETER_RE.search(unquoted(command)):
        return None
    return _match(command, DENY_RES) or _match(command, REVIEW_RES)


def _flag(word: str) -> bool:
    return word.startswith("-") or (os.name == "nt" and bool(re.fullmatch(r"/[a-zA-Z?]{1,2}", word)))


# PowerShell flags on Remove-Item whose following word is a setting, not a path to delete.
_DELETE_VALUE_FLAGS = {"-erroraction", "-ea", "-warningaction", "-wa", "-informationaction", "-include", "-exclude", "-filter"}
_DELETE_PATH_FLAGS = {"-path", "-literalpath"}
_HOME_TARGET_RE = re.compile(r"^(~|\$home|\$\{home\}|%userprofile%|%home%|\$env:userprofile|\$env:home)([\\/]\*?)?$", re.IGNORECASE)


# `{a,b}` and `{1..3}` are brace expansions, not a block.
_BRACE_EXPANSION_RE = re.compile(r"\{[^\s{}]*(,|\.\.)[^\s{}]*\}|\{\}")


def _statements(text: str, *, blocks: bool = False) -> list[list[str]]:
    """Split a command at top-level pipes, semicolons, &&, || and newlines into word lists.

    With `blocks`, also at a single `&` and at the parentheses and braces of a subshell or block.
    """

    segments: list[list[str]] = [[]]
    word: list[str] = []
    quote = ""
    started = False

    def end_word() -> None:
        nonlocal word, started
        if started:
            segments[-1].append("".join(word))
        word, started = [], False

    def end_stmt() -> None:
        end_word()
        if segments[-1]:
            segments.append([])

    index = 0
    depth = 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == quote:
                quote = ""
            else:
                word.append(char)
            index += 1
            continue
        if blocks:
            redirect = char == "&" and (text[index - 1 : index] == ">" or text[index + 1 : index + 2] == ">")
            opens = char == "{" and not started and not _BRACE_EXPANSION_RE.match(text, index)
            closes = char == "}" and (not started or depth > 0)
            if (char in "()" or opens or closes or char == "&") and not redirect:
                depth += opens - (closes and depth > 0)
                end_stmt()
                index += 1
                continue
        if char in "'\"":
            quote, started = char, True
        elif char in "|;\r\n":
            end_stmt()
        elif char == "&" and index + 1 < len(text) and text[index + 1] == "&":
            end_stmt()
            index += 1
        elif char.isspace():
            end_word()
        else:
            word.append(char)
            started = True
        index += 1
    end_word()
    return [seg for seg in segments if seg]


def _delete_statements(command: str, _depth: int = 0) -> list[list[str]]:
    """Every delete in `command`, from its program word on: after a separator, in a block, behind a
    wrapper (`sudo rm`) and in an interpreter's code argument (`bash -c "rm ..."`)."""

    found = [words[index:] for words in _statements(command, blocks=True) for index in sorted(_command_words(words))
             if not any(char.isspace() for char in words[index]) and program_name(words[index]) in DELETE_COMMANDS]
    if _depth < 3:
        for inner in _interpreter_command_strings(command, blocks=True):
            found.extend(_delete_statements(inner, _depth + 1))
    return found


def _delete_targets_in(words: list[str]) -> list[str]:
    """Positional and -Path/-LiteralPath targets of one delete statement, each part of a PowerShell `a,b` list too."""

    targets: list[str] = []
    index = 1
    while index < len(words):
        word = words[index]
        index += 1
        low = word.lower()
        if low in _DELETE_VALUE_FLAGS:
            index += 1  # skip its option value
            continue
        if low in _DELETE_PATH_FLAGS:
            if index < len(words):
                targets.append(words[index])
                index += 1
            continue
        if low.startswith(("-path:", "-literalpath:")):
            value = word.split(":", 1)[1]
            if value:
                targets.append(value)
            continue
        if _flag(word):
            continue
        targets.append(word)
    parts = [part for target in targets if "{" not in target for part in target.split(",") if "," in target and part]
    return targets + parts


def delete_targets(command: str) -> list[str]:
    """Every target argument of every delete command in `command`."""

    return [target for words in _delete_statements(command) for target in _delete_targets_in(words)]


def _is_home_target(target: str, cwd: str, homes: Iterable[str]) -> bool:
    cleaned = target.strip().strip("\"'")
    if _HOME_TARGET_RE.fullmatch(cleaned):
        return True
    if any(char in cleaned for char in "$%`") or paths.network_path(cleaned):
        return False
    stem = re.split(r"[*?\[]", cleaned, maxsplit=1)[0].strip()
    if not stem:
        return False
    folded_homes = {
        paths._fold(form).rstrip("/")
        for h in (*homes, str(Path.home()))
        if h and not paths.network_path(h)
        for form in (os.path.normpath(h), paths.resolve(os.path.normpath(h)))
    }
    normal = os.path.normpath(os.path.join(cwd, stem))
    if paths._fold(normal).rstrip("/") in folded_homes:
        return True
    if not paths.network_path(normal):
        resolved = paths.resolve(normal)
        if paths._fold(resolved).rstrip("/") in folded_homes:
            return True
    return False


def hard_delete_denial(command: str, *, cwd: str, homes: Iterable[str] = ()) -> str | None:
    """Hard-deny only deletes at a drive/filesystem root or the home folder itself."""

    for words in _delete_statements(command):
        for target in _delete_targets_in(words):
            if _is_home_target(target, cwd, homes):
                return "it deletes the home folder"
            if any(char in target for char in "$%`") or target.startswith("~"):
                continue
            stem = re.split(r"[*?\[]", target, maxsplit=1)[0].strip()
            if stem and re.fullmatch(r"([a-zA-Z]:)?[\\/]*", stem):
                return "it deletes at a drive or file-system root"
    return None


def delete_review(command: str, *, cwd: str, inside_workspace: Callable[[str], bool]) -> str | None:
    """Ask the reviewer when a delete targets outside the workspace or an unclear/variable target."""

    for words in _delete_statements(command):
        targets = _delete_targets_in(words)
        if not targets:
            return "it deletes without a clear target"
        for target in targets:
            if any(char in target for char in "$%`{") or target.startswith("~"):
                return "it deletes with a target that isn't resolved yet (a variable or under the home folder)"
            if paths.network_path(target):
                return "it deletes a network path"
            stem = re.split(r"[*?\[]", target, maxsplit=1)[0].strip()
            if not inside_workspace(os.path.normpath(os.path.join(cwd, stem or "."))):
                return "it deletes outside the workspace"
    return None


def destructive_delete(command: str, *, cwd: str, inside_workspace: Callable[[str], bool],
                       homes: Iterable[str] = ()) -> str | None:
    """Combined delete check (hard denial or outside-workspace review reason)."""

    return hard_delete_denial(command, cwd=cwd, homes=homes) or delete_review(
        command, cwd=cwd, inside_workspace=inside_workspace
    )


_NAME_SUFFIX_RE = re.compile(r"(?<=[^/\s.])(\.+|:[^/\s]*)(?=/)")  # `.git./x` and `.git::$DATA/x` are .git/x on Windows
_PARENT_STEP_RE = re.compile(r"(^|[\s/=>(,])(?!\.\.?/)[^/\s]+/\.\./")
_GIT_CONFIG_RE = re.compile(r"\bgit(\.exe)?( -\S+( (?!config\b)[^\s-]\S*)?)* config\b")


def touches_protected(command: str, markers: tuple[str, ...] = PROTECTED_MARKERS) -> bool:
    """Whether the command names git internals, hooks or agent settings, in any spelling of their path."""

    text = command.lower().replace("\\", "/")
    if any(marker in text for marker in markers):
        return True
    text = " ".join(text.replace('"', "").replace("'", "").split())
    text = re.sub(r"/(\.?/)+", "/", _NAME_SUFFIX_RE.sub("", text))
    for _step in range(50):
        shorter = _PARENT_STEP_RE.sub(r"\1", text)
        if shorter == text:
            return (any(marker in text for marker in markers)
                    or markers is PROTECTED_MARKERS and bool(_GIT_CONFIG_RE.search(text)))
        text = shorter
    return True  # a path nested this oddly isn't plain


# A settings or hook file inside an agent's own folder, and a plain sign that the command writes, moves or removes.
_AGENT_SETUP_FILE_RE = re.compile(
    r"(?:^|[^\w.-])\.(?:gemini|agents|claude|codex|opencode)/(?:[\w.-]+/)*"
    r"(?:hooks?(?:\.json|/)|settings(?:\.local)?\.json|mcp_config\.json|config\.toml|opencode\.jsonc?)")
_WRITE_SIGN_RE = re.compile(
    r"(?<![-=<2&])>(?![&=])|\bopen\s*\([^)]*,\s*(?:mode\s*=\s*)?[\"'][rbt]*[wax+]|\bwrite_?(?:text|bytes|file|alltext)|\.write\w*\s*\("
    r"|\b(?:set-content|add-content|clear-content|out-file|tee|tee-object|new-item|copy-item|move-item|rename-item|remove-item"
    r"|cp|mv|rm|del|copy|move|ren|truncate|unlink|rmtree|rename|replace)\b|\bsed\b[^|;]*\s-i")


def agent_setup_write(command: str) -> str | None:
    """Why a command that plainly changes an agent's hooks or settings is refused, or None.

    The edit tools are refused there by rule; a script must not be the way around that. A command that hides
    the path or the write still goes to the reviewer.
    """

    text = re.sub(r"/{2,}", "/", command.lower().replace("\\", "/"))
    if _AGENT_SETUP_FILE_RE.search(text) and _WRITE_SIGN_RE.search(text):
        return "it changes an agent's hooks or settings"
    return None


def _option_value(word: str) -> str:
    """The value part of `--opt=value` or PowerShell's `-Param:value`; the word itself otherwise."""

    if word.startswith("-"):
        for separator in ("=", ":"):
            if separator in word:
                return word.split(separator, 1)[1]
        return ""
    return word


GLOB_CHARS = set("*?[")
MAX_GLOB_MATCHES = 200
# These list names and have no file-writing or program-executing options for
# a shell glob to inject. find, fd and tree do have such options.
GLOB_SAFE_PROGRAMS = {"ls", "dir", "gci", "get-childitem"}


# The text before a colon ends in the scheme of a web URL (`https`, `'https`, `-Uri:http`).
WEB_SCHEME_END_RE = re.compile(r"(?:^|[^a-z0-9+.-])https?$", re.IGNORECASE)


def path_words(command: str, cwd: str | None = None) -> list[str]:
    """Every word of a command that may name a file (for the secret check), quoted or not.

    `rev:path` (git show HEAD:.env) adds the path part; with `cwd`, wildcards add what they match there.
    """

    return path_words_ex(command, cwd)[0]


_PIECE_CHUNK_RE = re.compile(r"[;,|&<>()`]+|[^;,|&<>()`]+")


def _object_path(value: str) -> str:
    """The path in git's `rev:path`, or in `:0:path` (a stage of the index)."""

    return value[3:] if re.match(r":[0-3]:", value) else value.split(":", 1)[1]


def path_candidates(command: str) -> list[tuple[str, bool]]:
    """Literal path candidates of `path_words` (no expansion), each tagged per statement.

    The tag is True only for a whole word in a `git` statement whose subcommand
    takes a revision operand (log/diff/show/blame/rev-parse), before any `--`,
    that is a Git revision operand (or the whole `rev:path` word) — the GATE-29
    DOS short-name exemption. A file-operand subcommand (`git add FOO~1`) names
    a literal file, so its words are never tagged. It is per-statement: separators (`;`, `&`, `&&`,
    `|`, `<`, `>`, commas) start a fresh statement, so a word earned by a git
    statement never exempts the same word in a following `cat`. Raw line breaks
    (`\n`, `\r`, `\r\n`) are statement separators too: the command is tokenized
    line by line, because `tokenize` splits on all whitespace and would
    otherwise carry the git program across lines. Substitution/grouping —
    backticks and parentheses (`$(...)`, process substitution, subshells) —
    saves the outer statement context on a push stack on entry, starts a fresh
    one inside, and restores the outer only when it pops; nested backticks
    (escaped backticks inside an outer substitution) push/pop their own stack
    stages. A standalone `{`, `}`, `!`, `time` or `coproc` likewise ends the
    current context for what follows.
    """

    found: list[tuple[str, bool]] = []
    for raw_line in re.split(r"\r\n|\r|\n", command):
        segments = tokenize(raw_line) or [raw_line.split()]
        for words in segments:
            program: str | None = None
            at_start = True
            after_dashdash = False
            git_subcommand: str | None = None
            git_global_pending = False
            paren_stack: list[tuple[str | None, bool, bool, str | None, bool]] = []
            # Each entry is (saved context, opened by an escaped backtick). Nested \`...\`
            # inside an outer substitution push/pop stages of this stack, never overwrite.
            backtick_stack: list[tuple[tuple[str | None, bool, bool, str | None, bool], bool]] = []
            for word in words:
                prev_odd_backslash = False
                for chunk in _PIECE_CHUNK_RE.finditer(word):
                    piece = chunk.group(0)
                    if piece[0] in ";,|&<>()`":
                        for index, char in enumerate(piece):
                            if char == "(":
                                paren_stack.append((program, at_start, after_dashdash, git_subcommand, git_global_pending))
                                program, at_start, after_dashdash, git_subcommand, git_global_pending = None, True, False, None, False
                            elif char == ")":
                                if paren_stack:
                                    program, at_start, after_dashdash, git_subcommand, git_global_pending = paren_stack.pop()
                                else:
                                    program, at_start, after_dashdash, git_subcommand, git_global_pending = None, True, False, None, False
                            elif char == "`":
                                escaped = index == 0 and prev_odd_backslash
                                if escaped and backtick_stack and backtick_stack[-1][1]:
                                    program, at_start, after_dashdash, git_subcommand, git_global_pending = backtick_stack.pop()[0]
                                elif escaped and backtick_stack:
                                    backtick_stack.append(((program, at_start, after_dashdash, git_subcommand, git_global_pending), True))
                                    program, at_start, after_dashdash, git_subcommand, git_global_pending = None, True, False, None, False
                                elif escaped:
                                    program, at_start, after_dashdash, git_subcommand, git_global_pending = None, True, False, None, False
                                elif backtick_stack and not backtick_stack[-1][1]:
                                    program, at_start, after_dashdash, git_subcommand, git_global_pending = backtick_stack.pop()[0]
                                else:
                                    backtick_stack.append(((program, at_start, after_dashdash, git_subcommand, git_global_pending), False))
                                    program, at_start, after_dashdash, git_subcommand, git_global_pending = None, True, False, None, False
                            else:
                                program, at_start, after_dashdash, git_subcommand, git_global_pending = None, True, False, None, False
                        prev_odd_backslash = False
                        continue
                    prev_odd_backslash = (len(piece) - len(piece.rstrip("\\"))) % 2 == 1
                    is_program = at_start
                    at_start = False
                    if is_program:
                        program = program_name(piece.strip("\"'"))
                        git_subcommand, git_global_pending = None, False
                    if program == "git" and not is_program and git_subcommand is None and not after_dashdash:
                        # First non-flag word after `git` (skipping global options and
                        # their values) is the subcommand; only a revision-taking one
                        # (GIT_REVISION_SUBCOMMANDS) earns the exemption below.
                        if git_global_pending:
                            git_global_pending = False
                        elif piece == "--":
                            pass
                        elif piece.startswith("-"):
                            if piece in ("-c", "-C", "--git-dir", "--work-tree", "--namespace"):
                                git_global_pending = True
                        else:
                            git_subcommand = piece.strip("\"'").lower()
                    if piece == "--":
                        after_dashdash = True
                    value = _option_value(piece) if piece.startswith("-") else piece
                    value = value.strip("\"'")
                    if not value:
                        continue
                    candidates = [value]
                    # `rev:path` adds the path part. A web URL's part after the colon is `//host/...`,
                    # which reads as a Windows share (\\host\share) and would be refused, so an http(s)
                    # URL written with forward slashes stays whole, also inside a longer quoted script
                    # (powershell -Command "... -Uri 'https://...'"). smb://, file:// and backslash
                    # spellings still add it, and those stay refused.
                    if ":" in value and not re.match(r"^[a-zA-Z]:[\\/]", value):
                        before, after = value.split(":", 1)
                        web_url = after.startswith("//") and not after.startswith(("///", "//\\"))
                        if not (web_url and WEB_SCHEME_END_RE.search(before)):
                            candidates.append(after)
                            if _object_path(value) != after:
                                candidates.append(_object_path(value))
                            if "::" in value:  # PowerShell's FileSystem::path
                                candidates.append(value.split("::", 1)[1])
                    for index, candidate in enumerate(candidates):
                        if not candidate:
                            continue
                        exempt = (
                            program == "git" and git_subcommand in GIT_REVISION_SUBCOMMANDS
                            and not is_program and not after_dashdash and index == 0
                            and (is_git_revision_operand(candidate)
                                 or (":" in candidate and is_git_revision_operand(candidate.split(":", 1)[0])))
                        )
                        found.append((candidate, exempt))
                    if piece in ("{", "}", "!", "time", "coproc"):
                        program, at_start, after_dashdash, git_subcommand, git_global_pending = None, True, False, None, False
    return found


def path_words_ex(command: str, cwd: str | None = None) -> tuple[list[str], bool]:
    """`path_words`, plus whether any wildcard expansion hit its bounds (GATE-28).

    A bounded-out expansion checked only part of what the shell would expand,
    so the caller must not treat the matches as proof of safety.
    """

    return expand_path_words((word for word, _ in path_candidates(command)), cwd)


def expand_path_words(words: Iterable[str], cwd: str | None) -> tuple[list[str], bool]:
    found = []
    truncated = False
    for candidate in words:
        found.append(candidate)
        if cwd and GLOB_CHARS & set(candidate) and not paths.network_path(candidate):
            matches, hit_bound = expand_bounded(candidate, cwd)
            found += matches
            truncated = truncated or hit_bound
    return found, truncated


MAX_GLOB_VISITED = 2000
MAX_GLOB_SECONDS = 2.0


def _join_display(prefix: str, name: str) -> str:
    if not prefix:
        return name
    return prefix + name if prefix.endswith(("/", "\\")) else prefix + os.sep + name


def expand(pattern: str, cwd: str) -> list[str]:
    """What a wildcard matches, relative to `cwd` (bounded), hidden files included."""

    return expand_bounded(pattern, cwd)[0]


def expand_bounded(pattern: str, cwd: str) -> tuple[list[str], bool]:
    """Matches for `pattern` under `cwd`, with visited-entry and elapsed bounds (GATE-28).

    Returns (matches, truncated). Truncated means the walk stopped at a bound
    (matches, visited entries or seconds) or hit an unreadable folder, so the
    match list is not proof that no secret matched.
    """

    text = str(pattern).strip().strip("\"'")
    if not text or paths.network_path(text):
        return [], False
    dir_only = len(text) > 1 and text.endswith(("/", "\\"))
    drive, rest = os.path.splitdrive(text)
    rooted = rest.startswith(("/", "\\"))
    if drive and rooted:
        start, display = drive + "/", drive + "/"
    elif drive:
        start, display = os.path.join(cwd, drive), drive
    elif rooted:
        anchor = (os.path.splitdrive(cwd)[0] + "/") if os.path.splitdrive(cwd)[0] else "/"
        start, display = anchor, anchor
    else:
        start, display = cwd, ""
    components = [part for part in re.split(r"[\\/]+", rest) if part]
    # Literal leading components are joined directly; only the first wildcard
    # component onward needs a directory walk.
    index = 0
    while index < len(components):
        component = components[index]
        if component != "**" and not (GLOB_CHARS & set(component)):
            candidate = os.path.join(start, component)
            if not os.path.lexists(candidate):
                return [], False
            start, display = candidate, _join_display(display, component)
            index += 1
            continue
        break
    remaining = components[index:]
    if not remaining:
        if dir_only and not os.path.isdir(start):
            return [], False
        return [display], False

    deadline = time.monotonic() + MAX_GLOB_SECONDS
    visited = 0
    truncated = False
    matches: list[str] = []
    seen: set[str] = set()

    def scan(folder: str) -> list[tuple[str, str, bool]]:
        nonlocal visited, truncated
        entries: list[tuple[str, str, bool]] = []
        try:
            with os.scandir(folder) as iterator:
                for entry in iterator:
                    visited += 1
                    try:
                        is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False
                    entries.append((entry.name, entry.path, is_dir))
                    if visited > MAX_GLOB_VISITED or (visited % 128 == 0 and time.monotonic() > deadline):
                        truncated = True
                        break
        except OSError:
            truncated = True
        return entries

    def add(name: str, is_dir: bool) -> None:
        nonlocal truncated
        if not name or (dir_only and not is_dir):
            return
        if name not in seen:
            seen.add(name)
            matches.append(name)
        if len(matches) >= MAX_GLOB_MATCHES:
            truncated = True

    def real(folder: str) -> str:
        return paths.resolve(folder)

    # (actual folder, display folder, component index, real paths on the ** descent)
    stack: list[tuple[str, str, int, tuple[str, ...]]] = [(start, display, 0, (real(start),))]
    while stack and not truncated:
        folder, shown, at, ancestors = stack.pop()
        if at >= len(remaining):
            add(shown, os.path.isdir(folder))
            continue
        component = remaining[at]
        if component == ".":
            stack.append((folder, shown, at + 1, ancestors))
            continue
        if component == "**":
            if at + 1 == len(remaining):
                add(shown, True)
            else:
                stack.append((folder, shown, at + 1, ancestors))
            for name, path, is_dir in scan(folder):
                if not is_dir:
                    if at + 1 == len(remaining):
                        add(_join_display(shown, name), False)
                    continue
                target = real(path)
                if target not in ancestors:
                    stack.append((path, _join_display(shown, name), at, (*ancestors, target)))
                if at + 1 == len(remaining):
                    add(_join_display(shown, name), True)
            continue
        for name, path, is_dir in scan(folder):
            if not fnmatch.fnmatch(name, component):
                continue
            child = _join_display(shown, name)
            if at + 1 == len(remaining):
                add(child, is_dir)
            elif is_dir:
                stack.append((path, child, at + 1, ancestors))
    return matches, truncated


class _Arguments(NamedTuple):
    values: list[str]  # operands and option values, all checked for paths
    positional: list[str]
    options: set[str]


def _arguments(
    words: list[str], spec: tuple[str, str], *, powershell: bool = False, numeric: bool = False,
) -> _Arguments | None:
    """Parse only known options, returning every operand and option value.

    Short clusters are parsed left to right; a value option consumes the rest
    of its word or the next word. Unknown spellings fail closed. PowerShell
    parameter abbreviations are deliberately not accepted.
    """

    fold = str.casefold if powershell else str
    flags, values = ({fold(item) for item in group.split()} for group in spec)
    result = _Arguments([], [], set())
    index = 0
    ended = False
    while index < len(words):
        word = words[index]
        index += 1
        if ended:
            result.values.append(word)
            result.positional.append(word)
            continue
        if word == "--":
            ended = True
            continue
        separator = ":" if powershell or word.startswith("/") else "="
        key, sep, value = word.partition(separator)
        key = fold(key)
        if key in values:
            result.options.add(key)
            if not sep:
                if index >= len(words):
                    return None
                value = words[index]
                index += 1
            result.values.append(value)
            continue
        if key in flags and not sep:
            result.options.add(key)
            continue
        if numeric and re.fullmatch(r"-\d+", word):
            continue
        if word.startswith("-") and word != "-":
            if powershell or word.startswith("--"):
                return None
            # GNU short options, including -oFILE and -xo FILE. A one-dash
            # long option (find -exec, for example) also fails here.
            for pos, char in enumerate(word[1:], 1):
                option = "-" + char
                result.options.add(option)
                if option in values:
                    value = word[pos + 1 :]
                    if not value:
                        if index >= len(words):
                            return None
                        value = words[index]
                        index += 1
                    result.values.append(value)
                    break
                if option not in flags:
                    return None
            continue
        if os.name == "nt" and re.match(r"^/[A-Za-z]", word):
            return None  # unknown cmd.exe switch; do not treat it as a path
        result.values.append(word)
        result.positional.append(word)
    return result


_GIT_UNSAFE_CONFIG_SECTIONS = {"include", "includeif", "alias", "pager"}
_GIT_SECTION_RE = re.compile(r"^\[\s*([^\s\"\]\.]+)[^\]\"]*(?:\"(?:\\.|[^\"\\])*\"[^\]]*)?\]")
_GIT_UNSAFE_CONFIG_KEYS = {
    "fsmonitor", "sshcommand", "pager", "editor", "sequenceeditor", "askpass",
    "hookspath", "external", "command", "cmd", "textconv", "cachetextconv",
    "clean", "smudge", "process", "helper", "driver", "gitproxy", "browser",
    "templatedir", "alternate", "program",
}
_GIT_CONFIG_MAX_BYTES = 128 * 1024


def _is_bare_git_dir(folder: str) -> bool:
    return (
        os.path.isfile(os.path.join(folder, "HEAD"))
        and os.path.isfile(os.path.join(folder, "config"))
        and os.path.isdir(os.path.join(folder, "objects"))
    )


def _find_git_repo(start: str) -> tuple[str | None, list[str], bool]:
    """Locate the enclosing git worktree root and config files without invoking git.

    Returns (repo_root, config_files, unsafe). Bare repositories and malformed .git
    pointer files return unsafe=True so fixed rules hand them to the reviewer.
    """

    if not start or not os.path.isdir(start):
        return None, [], False
    current = paths.resolve(start)
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        dot_git = os.path.join(current, ".git")
        if os.path.isdir(dot_git):
            return current, [os.path.join(dot_git, "config"), os.path.join(dot_git, "config.worktree")], False
        if os.path.isfile(dot_git):
            try:
                raw = Path(dot_git).read_text(encoding="utf-8", errors="replace")[:4096]
            except OSError:
                return current, [], True
            match = re.match(r"^\s*gitdir:\s*(.+?)\s*$", raw, re.IGNORECASE)
            if not match:
                return current, [], True
            target = match.group(1)
            if paths.network_path(target):
                return current, [], True
            gitdir = target if os.path.isabs(target) else os.path.join(current, target)
            if paths.link_targets_network(gitdir):
                return current, [], True
            gitdir = paths.resolve(gitdir)
            configs = [os.path.join(gitdir, "config"), os.path.join(gitdir, "config.worktree")]
            common_file = os.path.join(gitdir, "commondir")
            if os.path.isfile(common_file):
                try:
                    common_rel = Path(common_file).read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    return current, [], True
                if common_rel:
                    if paths.network_path(common_rel):
                        return current, [], True
                    common = common_rel if os.path.isabs(common_rel) else os.path.join(gitdir, common_rel)
                    if paths.link_targets_network(common):
                        return current, [], True
                    configs.append(os.path.join(paths.resolve(common), "config"))
            return current, configs, False
        if _is_bare_git_dir(current):
            return current, [os.path.join(current, "config")], True
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return None, [], False


def _git_config_safe(config_files: list[str]) -> bool:
    """True when repo-local git config files contain no executable helpers or includes."""

    for cfg in dict.fromkeys(config_files):
        if not os.path.exists(cfg):
            continue
        try:
            if os.path.getsize(cfg) > _GIT_CONFIG_MAX_BYTES:
                return False
            text = Path(cfg).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        for raw_line in text.removeprefix("\ufeff").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line.startswith("["):
                section = _GIT_SECTION_RE.match(line)
                if not section or section.group(1).lower() in _GIT_UNSAFE_CONFIG_SECTIONS:
                    return False
                line = line[section.end():].strip()  # git takes `[core] fsmonitor = x` on one line
                if not line or line.startswith(("#", ";")):
                    continue
            key = line.split("=", 1)[0].strip().lower()
            if key in _GIT_UNSAFE_CONFIG_KEYS or key.endswith(("command", "cmd", "pager", "editor", "helper", "textconv")):
                return False
    return True


_GIT_REV_ATOM_RE = re.compile(r"^(?:HEAD|[A-Za-z0-9][A-Za-z0-9._\-]*?)(?:~\d*|\^\d*|\^[@!])+$")
_GIT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")


def is_git_revision_operand(value: str) -> bool:
    """True for a Git ancestry/range operand (`HEAD~1`, `HEAD^`, `main~2..HEAD`), never for a path.

    Git itself forbids `~` and `^` in ref names, so a word carrying them in a
    git command is revision syntax, not a filename (GATE-29). Literal paths
    (after `--`, or the part after `rev:`) are not this and stay path-checked.
    """

    text = str(value).strip().strip("\"'")
    if not text or "/" in text or "\\" in text or ":" in text:
        return False
    for separator in ("...", ".."):
        if separator in text:
            sides = text.split(separator)
            if len(sides) != 2:
                return False
            return (
                all(side == "HEAD" or _GIT_REV_ATOM_RE.match(side) or _GIT_REF_RE.match(side) for side in sides)
                and any(side == "HEAD" or "~" in side or "^" in side for side in sides)
            )
    return bool(_GIT_REV_ATOM_RE.match(text))


def _git_ok(words: list[str], cwd: str, path_ok: Callable[[str], bool]) -> bool:
    if len(words) == 2 and words[1] in ("--version", "version"):
        return True
    git_cwd = cwd

    def check_path(value: str) -> bool:
        if git_cwd == cwd or os.path.isabs(value) or paths.network_path(value):
            return path_ok(value)
        return path_ok(os.path.normpath(os.path.join(git_cwd, value)))

    index = 1
    while index < len(words) and words[index].startswith("-"):
        option = words[index]
        if option == "-C" and index + 1 < len(words):
            arg = words[index + 1]
            if not check_path(arg):
                return False
            joined = arg if os.path.isabs(arg) else os.path.join(git_cwd, arg)
            git_cwd = paths.resolve(joined)
            index += 2
            continue
        if option not in GIT_GLOBAL_OK:
            return False
        index += 1
    if index >= len(words):
        return False
    sub, rest = words[index], words[index + 1 :]
    if sub not in GIT_OPTIONS:
        return False
    # `git branch NAME` creates a branch, even without a mutating flag. Keep
    # branch queries to flags alone; --list patterns can use the reviewer.
    if sub == "branch" and any(not word.startswith("-") for word in rest):
        return False
    repo_root, config_files, unsafe_repo = _find_git_repo(git_cwd)
    if unsafe_repo:
        return False
    if repo_root is not None:
        if not path_ok(repo_root):
            return False
        if not _git_config_safe(config_files):
            return False
    # After --, every operand is a literal path, including HEAD~1. Before it,
    # Git's HEAD ancestry and rev:path syntax denote revisions/object paths.
    # Do not mistake HEAD~1 for a Windows DOS short filename.
    if "--" in rest:
        separator = rest.index("--")
        if not all(check_path(path) for path in rest[separator + 1 :]):
            return False
        rest = rest[:separator]
    operands = _arguments(rest, GIT_OPTIONS[sub], numeric=sub == "log")
    if operands is None:
        return False
    for value in operands.values:
        if sub in ("log", "diff", "show", "blame"):
            if is_git_revision_operand(value):
                continue
            if ":" in value and not re.match(r"^[a-zA-Z]:[\\/]", value):
                value = _object_path(value)
        if not check_path(value):
            return False
    return True


def each_part(path_ok: Callable[[str], bool]) -> Callable[[str], bool]:
    """`path_ok` for a word and for every path PowerShell may read in it.

    PowerShell reads `a,b` in an argument as two values (an array), so
    `Get-Content README.md,C:/elsewhere/x` reads both files, and a
    provider-qualified `FileSystem::C:/elsewhere/x` names C:/elsewhere/x.
    A grep pattern such as `std::vector` just adds a harmless relative name.
    A shell expands `~name`, `~+` and `~-` to folders the caller can't resolve, so they never pass.
    """

    def check(value: str) -> bool:
        if any(re.match(r"~[A-Za-z_+-]", part) for part in value.split(",")):
            return False
        parts = [value]
        for part in value.split(","):
            parts.append(part)
            if "::" in part:
                parts.append(part.split("::", 1)[1])
        return all(path_ok(part) for part in dict.fromkeys(parts) if part)

    return check


def _has_provider(word: str) -> bool:
    """True when a word (or any comma-separated PowerShell array member) names a PowerShell provider."""

    value = _option_value(word) if word.startswith("-") else word
    return any(PROVIDER_RE.match(part) for part in value.split(",") if part)


def read_only(
    command: str, *, cwd: str, path_ok: Callable[[str], bool], workspaces: Iterable[str] = ()
) -> bool:
    """True when the command is plainly read-only and every path it names passes `path_ok`.

    `path_ok` gets each path-like word as written (relative paths are relative to `cwd`).
    A chain is read-only when each of its parts is: none of them can change the folder or a variable.
    """

    parts = split_chain(command)
    if len(parts) > 1:
        return all(read_only(part, cwd=cwd, path_ok=path_ok, workspaces=workspaces) for part in parts)
    if not command.strip() or any(char in UNSAFE_CHARS for char in command):
        return False
    if ascii_punctuation(command) != command and not read_only(
            ascii_punctuation(command), cwd=cwd, path_ok=path_ok, workspaces=workspaces):
        return False
    path_ok = each_part(path_ok)
    # This grammar is shared by sh, cmd and PowerShell. Single quotes do not
    # group arguments in cmd, and backslash escapes in sh can turn a supposed
    # operand into an option (sort \\-oFILE). Do not prove safety using a
    # tokenization that can differ from the shell that will run it.
    if "'" in command or '\\"' in command or (os.name != "nt" and "\\" in command):
        return False
    segments = tokenize(command)
    if not segments or any(not words for words in segments):
        return False
    for words in segments:
        name = program_name(words[0])
        if "/" in words[0] or "\\" in words[0] or _shadowed(words[0], cwd, workspaces):
            return False
        if any(_has_provider(word) for word in words[1:]):
            return False  # PowerShell drives such as env:, hklm:, cert: (environment variables, registry, keys)
        rest = words[1:]
        if name not in GLOB_SAFE_PROGRAMS and any(GLOB_CHARS & set(word) for word in rest):
            return False
        if name == "git":
            if not _git_ok(words, cwd, path_ok):
                return False
            continue
        if name == "command":
            # `command -v/-V name...` only prints where a name resolves (like
            # `which`); every other form executes its operand, so it is no read.
            if len(rest) < 2 or rest[0] not in ("-v", "-V") or any(word.startswith("-") for word in rest[1:]):
                return False
            if not all(path_ok(word) for word in rest[1:]):
                return False
            continue
        if name in VERSION_ONLY:
            if len(rest) != 1 or rest[0] not in VERSION_FLAGS:
                return False
            continue
        if "/" in words[0] or "\\" in words[0]:
            return False
        if name not in SIMPLE_READERS:
            return False
        name = ALIASES.get(name, name)
        powershell = name in PS_OPTIONS
        spec = PS_OPTIONS[name] if powershell else READ_OPTIONS.get(name, ("", ""))
        if name == "find" and "--" in rest:
            return False  # GNU find still parses predicates (-delete, -exec) after --
        operands = _arguments(rest, spec, powershell=powershell, numeric=name in ("head", "tail"))
        if operands is None:
            return False
        if name == "find" and any(value.startswith(("-", "!", "(", ")", ",")) for value in operands.positional):
            return False
        if name == "certutil" and (len(rest) not in (2, 3) or rest[0].lower() != "-hashfile"):
            return False
        if name == "hostname" and rest:
            return False  # a positional name changes the machine's hostname
        if name == "date" and any(not value.startswith("+") for value in operands.positional):
            return False  # a bare timestamp sets the clock, even without -s
        if not all(path_ok(path) for path in operands.values):
            return False
    return True


# Pipe stages that only cut, order, count or lay out what comes down the pipe.
_PIPE_LAYOUT = {"select-object", "sort-object", "measure-object", "format-table", "format-list", "out-string",
                "head", "tail", "wc", "sort", "nl"}
# Searches read piped text, but PowerShell's Select-String opens the file when it is piped a file object.
_PIPE_SEARCH = {"grep", "findstr", "select-string"}
_TEXT_SOURCES = {"git", "cat", "get-content", "head", "tail", "echo", "write-output"}


def _filters_text(segments: list[list[str]]) -> bool:
    """Whether every stage after the first only works on the text it is piped and opens no file of its own."""

    if not all(segments):
        return False
    names = [ALIASES.get(name, name) for name in (program_name(words[0]) for words in segments)]
    allowed = _PIPE_LAYOUT | (_PIPE_SEARCH if names[0] in _TEXT_SOURCES else set())
    return all(name in allowed for name in names[1:])


def content_read_review(command: str, cwd: str) -> str | None:
    """Why a read command can reach files not checked as literal arguments.

    Do not enumerate globs or directory trees to prove safety: expansions can
    exceed a cap, follow links, or differ between shells (including hidden
    files). A reviewer must assess these reads. Listing filenames is fine.
    """

    parts = split_chain(command)
    if len(parts) > 1:
        return next((reason for part in parts if (reason := content_read_review(part, cwd))), None)
    segments = tokenize(command)
    if not segments:
        return None
    if len(segments) > 1 and not _filters_text(segments):
        return "a pipeline can supply unchecked filenames to a content reader"
    return next((reason for words in segments if (reason := _content_reader_review(words, cwd))), None)


def _content_reader_review(words: list[str], cwd: str) -> str | None:
    """The same for one program and its arguments."""

    if not words:
        return None
    name = ALIASES.get(program_name(words[0]), program_name(words[0]))
    rest = words[1:]
    if name not in GLOB_SAFE_PROGRAMS and any(GLOB_CHARS & set(word) for word in rest):
        return "wildcards can include unchecked key or secrets files"
    if name in ("grep", "diff"):
        if any(word in ("--recursive", "--dereference-recursive") or
               (word.startswith("-") and not word.startswith("--") and any(c in word[1:] for c in "rR"))
               for word in rest):
            return "a recursive content reader can reach unchecked key or secrets files"
    if name == "findstr" and any(word.lower() == "/s" for word in rest):
        return "a recursive content reader can reach unchecked key or secrets files"
    if name == "rg":
        operands = _arguments(rest, READ_OPTIONS["rg"])
        if operands is not None and "--files" in operands.options:
            return None
        # Ripgrep recurses by default. Only the simple pattern + explicitly
        # named regular files form has a bounded set of content inputs.
        inputs = [] if operands is None else (
            operands.positional if operands.options & {"-e", "--regexp"} else operands.positional[1:]
        )
        if not inputs or any(paths.network_path(value) for value in inputs) or not all(
            os.path.isfile(os.path.join(cwd, value)) for value in inputs
        ):
            return "ripgrep can search unchecked files recursively; name individual files"
    return None


def _shadowed(word: str, cwd: str, workspaces: Iterable[str] = ()) -> bool:
    """True if the command could resolve to a file in `cwd` or any workspace-controlled PATH entry."""

    base = word.replace("\\", "/").rsplit("/", 1)[-1]
    stem = base.lower()
    extensions = {item.lower() for item in os.environ.get("PATHEXT", PATHEXT_DEFAULT).split(";") if item}
    extensions.add(".ps1")  # PowerShell finds scripts in the folder too
    win_candidates = (stem, *(stem + ext for ext in extensions))
    try:
        names = {entry.lower() for entry in os.listdir(cwd)}
    except OSError:
        names = set()
    if any(candidate in names for candidate in win_candidates):
        return True
    ws_roots = [
        form for root in (cwd, *workspaces) if root
        for form in (os.path.normpath(root), paths.resolve(root))
    ]
    for raw_entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = raw_entry.strip().strip('"')
        if not entry:
            continue
        folder = entry if os.path.isabs(entry) else os.path.join(cwd, entry)
        if paths.network_path(folder) or paths.link_targets_network(folder):
            continue
        try:
            entries = os.listdir(folder)
        except OSError:
            continue
        if paths.IS_WINDOWS:
            by_lower = {item.lower(): item for item in entries}
            matched = next((by_lower[c] for c in win_candidates if c in by_lower), None)
        else:
            matched = base if base in entries and os.access(os.path.join(folder, base), os.X_OK) else None
        if matched is None:
            continue
        candidate = os.path.join(folder, matched)
        if not os.path.isfile(candidate):
            continue
        forms = (
            os.path.normpath(folder),
            paths.resolve(folder),
            os.path.normpath(candidate),
            paths.resolve(candidate),
        )
        if any(paths.inside_any(form, ws_roots) for form in forms):
            return True
        return False  # first resolved executable on PATH lies outside workspaces
    return False
