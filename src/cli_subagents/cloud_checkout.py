"""Pin a supported desktop environment and a single published GitHub branch."""

import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import time
import uuid

from .cloud_patch import check, git
from .fsutil import find_program, read_json

DEFAULT = "asenvcfg_base"


def environment_id(value):
    workspace, sep, name = value.rpartition("~")
    if sep:
        check(re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", workspace)
              and re.fullmatch("asenvcfg_[a-f0-9]{32}", name), "Malformed workspace environment ID")
    else:
        check(name == DEFAULT or re.fullmatch("asenvcfg_[a-f0-9]{32}", name), "Use a saved environment ID")
    return workspace


def catalog_workspace(env, path, repo="none"):
    """Read the manager's local export, never cookies, tokens or a worker's report."""
    prefix = environment_id(env)
    check(path, "Supply --catalog from the signed-in desktop for this route")
    data = read_json(Path(path))
    check(isinstance(data, dict) and "nextCursor" in data and data["nextCursor"] is None
          and isinstance(data.get("environments"), list), "Incomplete desktop environment list")
    check(0 <= time.time() - data["capturedAt"] <= 900, "Refresh the desktop environment list")
    workspace = data["accountId"]
    check(workspace and str(uuid.UUID(workspace)) == workspace and (not prefix or prefix == workspace),
          "Wrong workspace for environment")
    matches = [row for row in data["environments"] if row["environmentConfigId"] == env]
    check(matches, "Environment unavailable to this workspace")
    row = matches[0]
    check(len(matches) == 1 or (env == DEFAULT and all(r == row for r in matches)),
          "Ambiguous desktop environment")
    check(row["status"] == "ready" and row["runnable"] is True, "Environment is not runnable. Do not retry publication.")
    mounts = row["repositories"]
    if env == DEFAULT or repo == "none":
        check(mounts == [], "Expected an empty environment")
    else:
        # The desktop supplies opaque GitHub IDs. The manager exports public GitHub API metadata locally.
        github = data.get("github") or {}
        check(len(mounts) == 1 and github.get("full_name", "").casefold() == repo.casefold()
              and type(github.get("id")) is int and github["id"] > 0
              and mounts[0]["repositoryId"] == f"github-{github['id']}",
              "Need one matching repository and trusted GitHub ID metadata")
    return workspace


def published_tip(cwd, repo, branch):
    ref = "refs/heads/" + branch
    url = "https://github.com/" + repo + ".git"
    check(git(cwd, "ls-remote", "--get-url", url).decode().strip() == url, "Refusing a rewritten GitHub URL")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    result = subprocess.run([find_program("git"), "-c", "http.followRedirects=false",
                             "ls-remote", "--exit-code", "--heads", url, ref],
                            cwd=cwd, env=env, input=b"", capture_output=True, timeout=45)
    check(result.returncode != 2, "Unpublished branch. Never push to prepare Cloud work.")
    check(result.returncode == 0, "Cannot read GitHub branch. Check existing access and connectivity.")
    fields = result.stdout.decode().split()
    check(len(fields) == 2 and fields[1] == ref, "Ambiguous remote branch")
    return fields[0]


def branch_pin(cwd, repo, branch, base, paths):
    check(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]{0,199}", branch) and branch != "HEAD",
          "Specify a literal branch name")
    git(cwd, "check-ref-format", "--branch", branch)
    ref = "refs/remotes/origin/" + branch
    tracked = git(cwd, "for-each-ref", "--format=%(objectname) %(refname)", ref).decode().splitlines()
    check(not git(cwd, "status", "--porcelain", "--untracked-files=all"), "Use a clean checkout")
    check(tracked == [base + " " + ref], "Local HEAD must match the exact origin tracking branch. "
          "Check for stale tracking data or an unpublished base. Never push for this operation.")
    tree = git(cwd, "rev-parse", base + "^{tree}").decode().strip()
    scopes = {PurePosixPath(".")}
    for path in paths:
        scopes.update(PurePosixPath(path).parents)
    names = sorted(str(p / n) for p in scopes for n in ("AGENTS.md", "AGENTS.override.md", "CLAUDE.md"))
    rules = {}
    for entry in git(cwd, "ls-tree", "-z", base, "--", *names).split(b"\0"):
        if entry:
            meta, name = entry.decode().split("\t", 1)
            mode, kind, oid = meta.split()
            check(mode in ("100644", "100755") and kind == "blob" and name in names,
                  "Instructions must be regular tracked files")
            rules[name] = oid
    return dict(branch=branch, tree=tree, rules=rules)


def marker(spec):
    return f"CSA0 {spec['job']} {spec['base']} {spec['tree']} {spec['branch']}"


def script(spec):
    url = f"https://github.com/{spec['repo']}.git"
    branch = spec["branch"]
    lines = [
        "set -eu",
        f"dest=/tmp/csa-{spec['job']}",
        'test ! -e "$dest" && test ! -L "$dest" || exit 1',
        f'GIT_TERMINAL_PROMPT=0 git clone --quiet --single-branch --depth=1 --no-tags --branch {branch} {url} "$dest"',
        'cd "$dest"',
        "origin=$(git remote get-url origin)",
        f'test "$origin" = "{url}"',
        "ref=$(git symbolic-ref HEAD)",
        f'test "$ref" = "refs/heads/{branch}"',
        "head=$(git rev-parse HEAD)",
        f'test "$head" = "{spec["base"]}"',
        "tree=$(git rev-parse 'HEAD^{tree}')",
        f'test "$tree" = "{spec["tree"]}"',
        "status=$(git status --porcelain --untracked-files=all)",
        'test -z "$status"',
    ]
    for path, oid in sorted(spec["rules"].items()):
        lines.extend([f"rule=$(git hash-object --no-filters -- {shlex.quote(path)})", f'test "$rule" = "{oid}"'])
    return "\n".join([*lines, "echo " + marker(spec)])


def check_first_action(items, spec):
    first = next((i for i in items if i["type"] not in ("userMessage", "agentMessage", "reasoning")), {})
    check(first.get("type") == "commandExecution", "Need the exact checkout as the first action")
    expected = script(spec)
    command = first["command"].replace("\r\n", "\n").strip()
    if command != expected:
        parts = shlex.split(command)
        check(len(parts) == 3 and parts[0] in ("bash", "sh", "/bin/bash", "/bin/sh", "/usr/bin/bash")
              and parts[1] in ("-c", "-lc") and parts[2].strip() == expected, "Checkout command changed")
    output = first.get("output") or {}
    check(first.get("status") == "completed" and first.get("exitCode") == 0
          and output.get("truncated") is False and output.get("text", "").strip() == marker(spec),
          "Checkout unverified. Check existing GitHub access, branch, base and rules before fan-out.")
