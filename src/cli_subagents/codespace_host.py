"""Standard-library helper sent over GitHub CLI stdin. Runs on the selected Linux host."""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

ROOT = (Path(__file__).resolve().parents[2] if __name__ == "__main__"
        else Path.home() / ".local/share/csa-codex")
PROFILE = ROOT / "profile"
PACKAGES = ROOT / "node_modules"
BINARY = PACKAGES / "@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex"
VERSION = "0.180.0"
MAX_RECEIPT = 64 * 1024 * 1024
MAX_PATCH = 32 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


def environment(folder):
    # No forwarded tokens, credential helpers, host profiles, terminal, or MCP configuration.
    return dict(PATH="/usr/local/bin:/usr/bin:/bin", HOME=str(folder / "home"), LANG="C.UTF-8",
                CODEX_HOME=str(PROFILE), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")


def identity(env, folder, challenge):
    """Only a per-job comparison value leaves the host."""
    require(subprocess.check_output([BINARY, "--version"], env=env, cwd=folder, timeout=15).strip()
            == f"codex-cli {VERSION}".encode(), "Install the supported Codex CLI")
    process = subprocess.Popen([BINARY, "app-server", "--stdio"], cwd=folder, env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def send(method, params, number=None):
        msg = dict(method=method, params=params)
        if number:
            msg["id"] = number
        process.stdin.write(json.dumps(msg).encode() + b"\n")
        process.stdin.flush()
        if number:
            for line in process.stdout:
                reply = json.loads(line)
                if reply.get("id") == number and not reply.get("method"):
                    return reply.get("result") or {}
            raise ValueError("Remote identity not available")

    deadline = threading.Timer(90, process.kill)
    deadline.start()
    try:
        send("initialize", {"clientInfo": {"name": "csa_identity", "version": "1"}}, 1)
        send("initialized", {})
        result = send("account/read", {"refreshToken": False}, 2)
        require((result.get("account") or {}).get("type") == "chatgpt" and result.get("userId"),
                "Sign into ChatGPT on the selected host")
        limits = send("account/rateLimits/read", {}, 3)
        require(limits.get("accountId") and limits.get("ordinaryUsageAllowed") is True,
                "No verified subscription allowance")
        return sha(json.dumps([challenge, result["userId"], limits["accountId"]]).encode())
    finally:
        deadline.cancel()
        process.stdin.close()
        try:
            process.wait(8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.stdout.close()


def git(repo, *args):
    env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME="/nonexistent",
               GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.check_output(["/usr/bin/git", "-c", "core.autocrlf=false", "-c", "http.followRedirects=false",
                                    *args], cwd=repo, env=env,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)


def checkout(folder, plan):
    repo = folder / "checkout"
    url = "https://github.com/" + plan["repo"] + ".git"
    # For private projects use only the committed ref of GitHub's own checkout.
    # No credential helper, ambient GitHub token or local working files enter the clone.
    source = url
    if plan["private"]:
        seed = (ROOT / "repos" / plan["repo"] if plan.get("ssh")
                else Path("/workspaces") / plan["repo"].split("/")[1])
        require(not seed.is_symlink() and (seed / ".git").is_dir()
                and git(seed, "remote", "get-url", "origin").decode().strip().lower() in
                (url.lower(), url[:-4].lower()), "Wrong repository in Codespace")
        source = seed.as_uri()
    git(folder, "clone", "--quiet", "--no-checkout", "--single-branch", "--no-tags", "--depth=1", "--branch",
        plan["branch"], source, "checkout")
    if plan["private"]:
        git(repo, "remote", "set-url", "origin", url)
    require(git(repo, "rev-parse", "HEAD").decode().strip() == plan["base"], "Unpublished or stale tip")
    git(repo, "restore", "--source=HEAD", "--staged", "--worktree", "--", ".")
    verify_checkout(repo, plan)
    return repo


def verify_checkout(repo, plan):
    url = "https://github.com/" + plan["repo"] + ".git"
    require(git(repo, "remote", "get-url", "origin").decode().strip().lower() == url.lower()
            and git(repo, "symbolic-ref", "HEAD").decode().strip() == "refs/heads/" + plan["branch"]
            and git(repo, "rev-parse", "HEAD").decode().strip() == plan["base"]
            and git(repo, "rev-parse", "HEAD^{tree}").decode().strip() == plan["tree"]
            and not git(repo, "status", "--porcelain", "--untracked-files=all"),
            "Remote checkout does not match the approved branch and tree")
    for path, oid in plan["rules"].items():
        require(git(repo, "hash-object", "--no-filters", "--", path).decode().strip() == oid,
                "Remote instructions differ")


def permissions(edit):
    access = "write" if edit else "read"
    return ["-c", 'default_permissions="limited"', "-c",
            'permissions.limited.filesystem={":minimal"="read",' + json.dumps(str(PACKAGES))
            + '="read",":workspace_roots"={"."="' + access + '",".git"="read",".agents"="read",".codex"="read"}}',
            "-c", "permissions.limited.network.enabled=false"]


def check_sandbox(folder, repo, env, edit):
    marker = folder / "private-marker"
    marker.write_text("outside")
    test = ('test -r .git/HEAD && test ! -r ../private-marker && test ! -w .git/HEAD && test -z "$GITHUB_TOKEN" && '
            + ('test -w .' if edit else 'test ! -w .'))
    result = subprocess.run([BINARY, "sandbox", *permissions(edit), "-P", "limited", "--", "/bin/sh", "-c", test],
                            env=env, cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    require(result.returncode == 0, "Restricted Linux sandbox check failed")


def check_policy(context, repo, edit):
    policy = context["permission_profile"]
    fs = policy["file_system"]
    require(context["cwd"] == str(repo) and context["approval_policy"] == "never"
            and policy["type"] == "managed" and policy["network"] == "restricted"
            and fs["type"] == "restricted", "Unverified sandbox")
    allowed = {repo: "write" if edit else "read", PACKAGES: "read",
               **{repo / name: "read" for name in (".git", ".agents", ".codex")}}
    seen = set()
    for entry in fs["entries"]:
        path = entry["path"]
        if path["type"] == "special":
            require(path["value"]["kind"] == "minimal" and entry["access"] == "read", "Unexpected access")
            continue
        target = Path(path["path"])
        if target.parent == PROFILE / "tmp/arg0-linux" and target.name.startswith("codex-arg0"):
            require(entry["access"] == "read", "Writable helper")
            continue
        require(target in allowed and allowed[target] == entry["access"], "Unexpected filesystem permission")
        seen.add(target)
    require(set(allowed) <= seen, "Incomplete permission evidence")


def evidence(folder, plan):
    names, answers = [], []
    thread = None
    with (folder / "events").open("rb") as stream:
        for line in stream:
            event = json.loads(line)
            name = event["type"]
            if name in ("item.started", "item.updated", "item.completed"):
                item = event["item"]
                kind = item["type"]
                require(kind in ("agent_message", "command_execution", "reasoning", "todo_list")
                        or kind == "file_change" and plan["paths"]
                        or kind == "tool_call" and item["tool"] in ("exec", "apply_patch", "wait", "update_plan"),
                        "Unsupported tool")
                if name == "item.completed" and kind == "agent_message" and item.get("phase") == "final_answer":
                    answers.append(item["text"].strip())
            else:
                names.append(name)
                if name == "thread.started":
                    thread = str(uuid.UUID(event["thread_id"]))
    require(names == ["thread.started", "turn.started", "turn.completed"], "Incomplete native events")
    logs = list((PROFILE / "sessions").glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    require(len(logs) == 1, "Missing or ambiguous native session")
    contexts, accounts, sent = [], [], []
    with logs[0].open("rb") as stream:
        for line in stream:
            entry = json.loads(line)
            kind, q = entry["type"], entry["payload"]
            if kind == "session_meta":
                require(q["id"] == thread and q["model_provider"] == "openai", "Wrong session")
                accounts.append(sha(json.dumps([plan["job"], q["creator_user_id"], q["creator_account_id"]]).encode()))
            if kind == "turn_context":
                check_policy(q, folder / "checkout", bool(plan["paths"]))
                contexts.append((q.get("model"), q.get("effort")))
            if kind == "response_item" and q.get("role") == "user" and contexts:
                sent.extend(part["text"].strip() for part in q["content"])
            if kind == "event_msg":
                require(q.get("type") not in ("model_reroute", "model_rerouted"), "Model changed")
    # The CLI prepends the tracked AGENTS instructions and environment as user-role context.
    require(accounts == [plan["identity"]] and sent and sent[-1] == plan["outgoing"].strip()
            and all(s.startswith(("# AGENTS.md instructions for ", "<environment_context>")) for s in sent[:-1]),
            "Identity or input mismatch")
    require(contexts == [(plan["model"], plan["effort"])], "Native model or effort unverified")
    require((folder / "answer").stat().st_size <= 4000000, "Oversized report")
    answer = (folder / "answer").read_text(encoding="utf-8").strip()
    require(answer and answers == [answer] and len(answer) <= 1000000, "Missing or inconsistent report")
    return dict(thread=thread, model=contexts[0][0], effort=contexts[0][1], answer=answer)


def export(repo, plan):
    require(git(repo, "rev-parse", "HEAD").decode().strip() == plan["base"], "Worker changed HEAD")
    if not plan["paths"]:
        require(not git(repo, "status", "--porcelain", "--untracked-files=all"), "Report edited files")
        return {}
    git(repo, "add", "-A", "--", ".")
    changed = git(repo, "diff", "--cached", "--no-renames", "--name-only", "-z", plan["base"]).decode().split("\0")
    require(changed[:-1] and set(changed[:-1]) <= set(plan["paths"]), "Missing or out-of-scope edits")
    artifact = repo.parent / "return.patch"
    git(repo, "diff", "--cached", "--binary", "--full-index", "--no-ext-diff",
        "--no-textconv", "--no-renames", "--output=" + str(artifact), plan["base"], "--")
    require(0 < artifact.stat().st_size <= MAX_PATCH, "Patch exceeds the remote transfer budget")
    patch = artifact.read_bytes()
    return dict(patch=base64.b64encode(patch).decode(), patch_sha256=sha(patch),
                result_tree=git(repo, "write-tree").decode().strip())


def execute(folder, plan):
    repo = folder / "checkout"
    env = environment(folder)
    require(0 <= time.time() - plan["staged"] < 1800, "Reservation expired")
    require(identity(env, folder, plan["job"]) == plan["identity"], "Remote login changed")
    check_sandbox(folder, repo, env, bool(plan["paths"]))
    verify_checkout(repo, plan)
    require(not (folder / "cancel").exists(), "Cancelled")
    argv = [BINARY, "exec", "--ignore-user-config", "--no-subagents", "--web-search", "disabled",
            "-c", "features.multi_agent=false", "-c", "features.multi_agent_v2=false",
            "-c", 'approval_policy="never"', *permissions(bool(plan["paths"])), "--json",
            "-m", plan["model"], "--effort", plan["effort"], "-o", folder / "answer", "-"]
    with (folder / "events").open("xb") as events, (folder / "errors").open("xb") as err:
        proc = subprocess.Popen(argv, cwd=repo, env=env, start_new_session=True,
                                stdin=subprocess.PIPE, stdout=events, stderr=err)
        try:
            deadline = time.monotonic() + 1800
            data = plan["outgoing"].encode()
            while proc.poll() is None:
                require(not (folder / "cancel").exists(), "Cancelled")
                require(time.monotonic() < deadline, "Worker timed out")
                try:
                    proc.communicate(input=data, timeout=2)
                except subprocess.TimeoutExpired:
                    data = None
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        require(proc.returncode == 0, "Native CLI failed. Inspect private remote diagnostics.")
    return {**evidence(folder, plan), **export(repo, plan)}


def run(folder):
    (folder / "executing").mkdir()
    require(Path.home().resolve() == (folder / "home").resolve(), "Supervisor home must be isolated")
    plan = json.loads((folder / "plan").read_bytes())
    result = dict(job=plan["job"], confirm=plan["confirm"], base=plan["base"], tree=plan["tree"],
                  sent=sha(plan["outgoing"].encode()), identity=plan["identity"])
    try:
        result.update(execute(folder, plan), state="complete")
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        result.update(state="unverified" if (folder / "events").exists() else "failed",
                      error=str(exc) if type(exc) is ValueError else type(exc).__name__)
    write(folder / "result", result)


def main(request, source):
    job = request["job"]
    require(re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}", job), "Invalid job")
    folder = ROOT / "jobs" / job
    op = request["op"]
    if op == "stage":
        folder.mkdir(parents=True, mode=0o700)
        (folder / "home").mkdir()
        plan = request["plan"]
        require(job == plan["job"], "Wrong job")
        require(identity(environment(folder), folder, job) == plan["identity"], "Wrong remote subscription")
        repo = checkout(folder, plan)
        check_sandbox(folder, repo, environment(folder), bool(plan["paths"]))
        write(folder / "plan", plan)
        (folder / "worker.py").write_text(source, encoding="utf-8")
        return dict(state="ready", job=job, confirm=plan["confirm"])
    plan = json.loads((folder / "plan").read_bytes())
    require(plan["confirm"] == request["confirm"], "Wrong remote reservation")
    if op == "collect":
        deadline = time.monotonic() + request.get("wait", 0)
        while not (folder / "result").exists() and time.monotonic() < deadline:
            time.sleep(2)
    if op == "cancel" and not (folder / "result").exists():
        try:
            (folder / "claimed").mkdir()
        except FileExistsError:
            (folder / "cancel").touch()
        else:
            write(folder / "result", dict(job=job, confirm=plan["confirm"], state="failed", error="Never launched"))
    if (folder / "result").exists():
        if op == "discard" or (folder / "result").stat().st_size > MAX_RECEIPT:
            return dict(job=job, confirm=plan["confirm"], state="unverified", error="Receipt withheld")
        return json.loads((folder / "result").read_bytes())
    return dict(state="pending", job=job, confirm=plan["confirm"])


if __name__ == "__main__":
    os.umask(0o077)
    here = Path(__file__).resolve().parent
    require(len(sys.argv) == 3 and sha((here / "plan").read_bytes()) == sys.argv[1], "Plan changed")
    if sys.argv[2] == "launch":
        # The same exclusive claim fences a late launch after cancellation.
        (here / "claimed").mkdir()
        try:
            with (here / "supervisor.log").open("xb") as out:
                subprocess.Popen([sys.executable, "-I", __file__, sys.argv[1], "worker"], cwd=here,
                                 env=environment(here), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                 start_new_session=True)
        except OSError:
            plan = json.loads((here / "plan").read_bytes())
            write(here / "result", dict(job=here.name, confirm=plan["confirm"], state="failed", error="Spawn failed"))
            raise
        print(json.dumps({"launched": here.name}))
    elif sys.argv[2] == "worker":
        require((here / "claimed").is_dir() and not (here / "result").exists(), "Unclaimed or terminal job")
        run(here)
