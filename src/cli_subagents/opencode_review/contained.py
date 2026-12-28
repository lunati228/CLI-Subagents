"""Commands csa's OS sandbox contains well enough to run without a reviewer.

The sandbox confines writes to the workspaces, keeps git internals and agent settings
read-only, hides credential files and passes no login variables on. A command approved here
also runs without any network, not even this PC's own servers. So a plain script, pipe
or chain can only change project files, which the agent may edit anyway.

The checks below hold back what the sandbox doesn't settle: deletes, git commands that change
something, paths outside the project, names of secrets and agent settings, services outside the
sandbox that would do the work for the command, and commands that need the network. They read the raw text, quoted code included.
A false match only costs a reviewer call.
"""

from __future__ import annotations

import os
import re
from typing import Callable

from cli_subagents.agy_review import commands, paths

# An agent's own request for the network. It starts a review and never permits anything.
NEEDS_NETWORK_RE = re.compile(r"#\s*needs-network\b", re.IGNORECASE)

_GIT_READS = {"status", "log", "diff", "show", "blame", "ls-files", "ls-tree", "rev-parse", "rev-list", "grep", "describe",
              "shortlog", "merge-base", "cat-file", "diff-tree", "name-rev", "check-ignore", "for-each-ref", "show-ref",
              "version", "--version"}
# These list something when the next word says so, and change something otherwise.
_GIT_LISTS_RE = re.compile(r"\bgit(?:\.exe)?\s+(?:branch\s+(?:--show-current|--list|--all|--remotes|--contains|--merged|--no-merged|-a|-r|-v|-vv)"
                           r"|worktree\s+list|stash\s+list|remote\s+-v|tag\s+(?:--list|-l))(?![\w-])", re.IGNORECASE)
# `npx tool` with the tool already installed in the project downloads nothing.
_NPX_RE = re.compile(r"\bnpx(?:\.cmd)?\s+(?:--no-install\s+|--no\s+)?([a-z0-9][\w.-]*)(?=\s|$|[\"'])", re.IGNORECASE)
_GIT_RE = re.compile(r"\bgit(?:\.exe)?[\"']?((?:[\s,\"']+(?:-c|--git-dir|--work-tree|--namespace)[\s=\"',]+[^\s\"',]+"
                     r"|[\s,\"']+--?[\w-]+(?:=\S+)?)*)[\s,\"']+([\w-]+)", re.IGNORECASE)
_GIT_CONFIG_RE = re.compile(r"\bgit(?:\.exe)?[\"']?[^;|&\n]*?[\s,\"'](?:-c|--exec-path|--config-env|--git-dir|--work-tree|--ext-diff"
                            r"|--textconv|--output|--open-files-in-pager|-O)\b")

# (pattern on the lowercased text, why it needs a reviewer, whether it looks dangerous rather than just unknown)
_HELD: list[tuple[re.Pattern[str], str, bool]] = [
    (re.compile(r"(?<![\w-])(?:rm|rmdir|rd|del|erase|ri|remove-item|rimraf|shred|unlink|unlinksync|rmsync|rmdirsync|rmtree|removedirs"
                r"|remove-itemproperty|clear-content|clear-item|clear-recyclebin|truncate)(?![\w-])|\bos\.remove\b|\bfs\.rm\b"
                r"|[.:]delete\s*\(|(?<!\w)-delete\b|--delete\b|\bremove_file\b|\bremove_dir|/(?:mir|purge)\b"),
     "it deletes files", True),
    # The sandbox's own temp folder is gone when the command ends.
    (re.compile(r"(?<![\w-])(?:mv|mi|move|move-item|os\.rename|os\.replace|shutil\.move)(?![\w-]).*(?:te?mp|\.\.)"),
     "it may move files to where they are lost", True),
    (re.compile(r"secret|credential|passw(?:or)?d|\bpwd\s*=|api[_-]?key|private[_-]?key|(?:access|auth|refresh|bearer|session|github|gh|npm|_)"
                r"[_-]?token|id_rsa|id_ed25519|\.pem\b|\.pfx\b|\.p12\b|\.kdbx\b|\.netrc|\.npmrc|\.pypirc|\bdpapi|protecteddata|\bcookies?\b"),
     "it names something that can be a login or key", True),
    (re.compile(r"\b(?:agents(?:\.override)?|claude(?:\.local)?|gemini)\.md\b|\.github\b|\.gitlab-ci|\.gitattributes|\.gitmodules"
                r"|\.pre-commit|\bhooks?\.json\b|\.cli-subagents|cli_subagents[\\/](?:agy_review|opencode_review|sandbox)"),
     "it names agent instructions, hooks or CI settings", True),
    (re.compile(r"\bschtasks\b|scheduledtask|\bsc(?:\.exe)\b|\bset-service\b|\bstart-service\b|\bstop-service\b|\bnew-service\b"
                r"|\bwmic\b|\b(?:invoke-)?(?:cim|wmi)(?:method|class|instance|object)\b|-comobject\b|\bcomobject\b|\bwin32com\b|\bpsexec\b"
                r"|\bwsl\b|\brunas\b|-verb\b|\breg(?:\.exe)?\s|\bhk(?:lm|cu):|\bwinreg\b|\\\\\.\\pipe|\bnamedpipe|\bctypes\b|\badd-type\b"
                r"|\bdllimport\b|\benter-pssession\b|\binvoke-command\b"),
     "it can reach programs or settings outside the sandbox", True),
    (re.compile(r"\binvoke-expression\b|\biex\b|frombase64|\bb64decode\b|\batob\b|\bbase64\b|\[char\]|\bfromcharcode\b|\bunhexlify\b"
                r"|\bfromhex\b|\bmarshal\b|(?:^|[\s;|({])&\s*[$(]"),
     "it runs or builds code the gate can't read", True),
    # Their background servers may still run from before, outside the sandbox.
    (re.compile(r"\bdotnet\b|\bgradlew?\b|\bmsbuild\b|\bbazel\b|\bdocker\b|\bpodman\b"),
     "it can hand work to a background server that runs outside the sandbox", False),
    (re.compile(r"\b(?:https?|ftp|wss?|ssh|s3|gs)://|\b(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod|start-bitstransfer|bitsadmin"
                r"|ssh|scp|sftp|rsync|ftp|telnet|nslookup|ping|tracert|test-netconnection|gh|glab|npx|bunx|uvx|pipx|winget|choco|scoop|kubectl"
                r"|helm|terraform|aws|az|gcloud|vercel|netlify|heroku|flyctl|wrangler)(?:\.exe|\.cmd)?(?=\s|$|[\"'])"
                r"|\bnet\.webclient\b|\bhttpclient\b"
                r"|\b(?:npm|pnpm|yarn|bun)(?:\.cmd|\.exe)?\s+(?:i|ci|install|add|update|upgrade|up|exec|x|dlx|create|init|link|publish|audit|login|view|info)\b"
                r"|\byarn(?:\.cmd)?\s*(?:$|[;&|])|\bpip[\d.]*\s+(?:install|download|wheel|index)\b|\buv\s+(?:pip|add|sync|tool|lock|run)\b"
                r"|\bpoetry\s+(?:install|add|update|lock|publish)\b|\bconda\s+(?:install|create|update)\b"
                r"|\bcargo\s+(?:install|add|update|fetch|publish|search|login)\b|\bgo\s+(?:get|install|mod)\b|\b(?:gem|bundle|composer|nuget)\s"),
     "it needs the network, which only a reviewed command gets", False),
]


def _git_reason(line: str) -> str | None:
    if not re.search(r"\bgit\b", line, re.IGNORECASE):
        return None
    if _GIT_CONFIG_RE.search(line):
        return "it runs git with its own settings, paths or programs"
    for match in _GIT_RE.finditer(_GIT_LISTS_RE.sub("listing", line)):
        if match.group(2).lower() not in _GIT_READS:
            return "it runs a git command that isn't plainly a read"
    return None


# A full path, also inside quoted code, where each backslash may be doubled.
_FULL_PATH_RE = re.compile(r"(?<![\w:/\\])[a-z]:[\\/][^\s\"'`|;,)<>*?]*", re.IGNORECASE)


def _outside(line: str, inside: Callable[[str], bool]) -> bool:
    """Whether the command names a path outside the project."""

    words = [word for word, revision in commands.path_candidates(line) if not revision and re.search(r"[\\/]|^\.\.$", word)]
    for word in [*words, *_FULL_PATH_RE.findall(line)]:
        plain = re.split(r"[*?\[]", re.sub(r"\\\\+", r"\\", word), maxsplit=1)[0]
        if (re.match(r"[a-zA-Z]:[\\/]", plain) or ".." in re.split(r"[\\/]", plain)
                or plain.startswith("~") or os.name != "nt" and plain.startswith("/")) and not inside(plain):
            return True
    return bool(re.search(r"\$(?:env:userprofile|env:appdata|env:localappdata|env:homepath|env:programdata|home)\b", line, re.IGNORECASE))


def _installed(name: str, cwd: str) -> bool:
    folder = os.path.join(cwd, "node_modules", ".bin")
    return any(os.path.isfile(os.path.join(folder, name + suffix)) for suffix in ("", ".cmd"))


def held_back(line: str, cwd: str, inside: Callable[[str], bool]) -> tuple[str, bool] | None:
    """(why a reviewer must see this command, whether it looks dangerous), or None when the sandbox is enough.

    `inside` says whether a path (relative to `cwd`) lies in the project or the setup shared with the job.
    """

    if NEEDS_NETWORK_RE.search(line):
        return "the agent marked it as needing the network, which only a reviewed command gets", False
    text = commands.ascii_punctuation(line).lower().replace("`", "").replace("^", "")
    text = _NPX_RE.sub(lambda match: match.group(1) if _installed(match.group(1), cwd) else match.group(0), text)
    # Quotes inside a word vanish when the shell runs it (`r""m`), so both readings count.
    for form in (text, text.replace('""', "").replace("''", "")):
        for pattern, why, risky in _HELD:
            if pattern.search(form):
                return why, risky
    if _outside(line, inside):
        return "it names a path outside the workspace", False
    git = _git_reason(commands.ascii_punctuation(line))
    if git:
        return git, True
    for word, _revision in commands.path_candidates(line):
        note = paths.needs_review_for_write(word.replace("\\", "/")) or paths.write_protection(word)
        if note:
            return note, True
    return None
