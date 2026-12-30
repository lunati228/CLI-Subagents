"""Manager-side SSH and GitHub Codespaces delegation. Never send local profiles or replay jobs."""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import uuid

from . import cloud, cloud_checkout, cloud_patch, cloud_research, codespace_host, jobs, observed
from .cloud_patch import check
from .fsutil import file_lock, find_program, read_json, write_json, write_private, write_text

MAX_RECEIPT = codespace_host.MAX_RECEIPT


def gh(*args, data=b"", timeout=60, program="gh"):
    binary = find_program(program)
    check(binary, f"Install {program} for remote delegation")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "WINDIR", "COMSPEC",
        "PROGRAMDATA", "USERNAME", "USERDOMAIN", "COMPUTERNAME", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE", "PATH", "PATHEXT", "XDG_CONFIG_HOME"}}
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_HOST="github.com")
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as payload:
        payload.write(data)
        payload.seek(0)
        with subprocess.Popen([binary, *args], env=env, stdin=payload, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, cwd=cwd) as proc:
            deadline = threading.Timer(timeout, proc.kill)
            deadline.start()
            try:
                raw = proc.stdout.read(MAX_RECEIPT + 1)
                check(len(raw) <= MAX_RECEIPT, "Oversized receipt. Keep the remote artifacts.")
                check(proc.wait() == 0, "Remote request failed. Check GitHub access, host state and SSH. Do not replay.")
            finally:
                deadline.cancel()
                if proc.poll() is None:
                    proc.kill()
        return json.loads(raw)


def machine(name, repo, private, *, direct=False):
    if direct:
        check(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}", name), "Use a trusted SSH host alias")
        project = gh("api", "repos/" + repo)
        check(project["full_name"].casefold() == repo.casefold() and (project["private"] is False or private),
              "Wrong repository or missing private approval")
        return dict(name=name, repository=project["id"], private=project["private"], ssh=True)
    if name is None:
        options = gh("api", f"repos/{repo}/codespaces?per_page=100")
        check(options["total_count"] == 1, "Select an existing Codespace by name for this repository")
        name = options["codespaces"][0]["name"]
    check(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", name), "Use the exact Codespace name")
    current = gh("api", "user")["id"]
    vm = gh("api", f"user/codespaces/{name}")
    project = vm["repository"]
    check(vm["name"] == name and vm["owner"]["id"] == current == vm["billable_owner"]["id"],
          "Use a personally owned and billed Codespace on the selected GitHub account")
    check(project["full_name"].casefold() == repo.casefold(), "Codespace belongs to another repository")
    check(project["private"] is False or private and project["private"] is True,
          "Private repository access needs separate approval and --allow-private")
    check(vm["state"] == "Available", "Start the approved Codespace separately and wait for Available")
    check(0 < vm["idle_timeout_minutes"] <= 30, "Set a Codespace idle timeout of at most 30 minutes")
    return dict(name=name, id=vm["id"], owner=current, repository=project["id"], private=project["private"],
                machine=vm["machine"]["name"], environment=vm["environment_id"])


def ssh(host):
    opts = ["-T", "-o", "ForwardAgent=no", "-o", "BatchMode=yes", "-o", "ForwardX11=no"]
    if host.get("ssh"):
        return "ssh", [*opts, "-o", "StrictHostKeyChecking=yes", "-o", "ClearAllForwardings=yes",
                       "-o", "PermitLocalCommand=no", host["name"]]
    return "gh", ["codespace", "ssh", "-c", host["name"], "--", *opts]


def source():
    return Path(codespace_host.__file__).read_text(encoding="utf-8")


def request(spec, op, confirm, plan=None, wait=0):
    data = dict(job=spec["job"], op=op, confirm=confirm, plan=plan, wait=wait)
    # The host evaluates the fixed shipped module. Task text is a separate JSON value, never shell syntax.
    wire = ("import json, os\nos.umask(0o077)\nfrom types import ModuleType\nhost=ModuleType('host')\n"
            f"source={ascii(source())}\nexec(source,vars(host))\n"
            f"request=json.loads({ascii(json.dumps(data))})\n"
            "try: result=host.main(request,source)\n"
            "except ValueError as exc: result={'refused':str(exc)}\n"
            "print(json.dumps(result))\n")
    program, prefix = ssh(spec["host"])
    result = gh(*prefix, "/usr/bin/python3", "-I", "-", data=wire.encode(), timeout=300 + wait, program=program)
    check("refused" not in result, "Codespace refused the request. Check the subscription, sandbox and branch.")
    check(result["job"] == spec["job"] and result["confirm"] == confirm, "Wrong Codespace receipt")
    return result


def prompt(spec):
    scope = ("Edit only " + json.dumps(spec["paths"]) + ". Leave changes unstaged." if spec["paths"]
             else "Read only. Return a report without changes.")
    return (f"[depth 2 of 2: you can't start subagents] Codespace job {spec['job']}. "
            "Use only this checkout. No credentials, remote writes, commits, helpers or external services. "
            f"Read applicable tracked instructions before work, including {json.dumps(sorted(spec['rules']))}. "
            f"{scope} Report checks actually run. Local manager owns verification and integration.\n{spec['task']}")


def prepare(args):
    check(args.ssh_host != "" and args.codespace != "", "Empty remote selector")
    task = args.task.strip()
    check(task and len(task) <= 8000, "Supply one bounded task")
    cloud_research.check_text(task)
    paths = args.path or []
    check(len(paths) <= 32 and all(map(cloud_patch.safe_path, paths))
          and len(set(p.casefold() for p in paths)) == len(paths), "Specify distinct safe edit paths")
    cwd = str(Path(args.cwd).resolve(strict=True))
    base = cloud_patch.repo_base(cwd, args.repo)
    pin = cloud_checkout.branch_pin(cwd, args.repo, args.branch, base, paths)
    direct = args.ssh_host is not None
    host = machine(args.ssh_host if direct else args.codespace, args.repo, args.allow_private, direct=direct)
    spec = dict(job=jobs.new_job_id(), created=time.time(), backend="codespace", host=host, cwd=cwd,
                env=("ssh/" if direct else "codespace/") + host["name"], repo=args.repo, base=base, paths=paths, task=task,
                account=args.account, model=cloud.MODEL, effort=cloud.EFFORT,
                helper=cloud.digest(source().encode()), **pin)
    cloud.save_plan(spec)
    return cloud.preview(spec, prompt(spec))


def login(account, job):
    binary = cloud.pinned_binary() if os.name == "nt" else find_program("codex")
    check(binary, "Codex CLI required for local subscription comparison")
    result = cloud.chatgpt_id(binary, cloud.environment(account), cloud.auth_args(account), binding=job)
    check(result, "Cannot verify the local ChatGPT account and workspace")
    return result


def verify_host(spec):
    target = spec["host"]
    check(machine(target["name"], spec["repo"], target["private"], direct=bool(target.get("ssh"))) == target, "Codespace identity changed")


def check_capacity(spec):
    cloud.check_pending_paths(spec)
    busy = 0
    for other in cloud.pending_jobs():
        _, prior, status = cloud.load(other)
        if prior.get("backend") == "codespace" and status.get("remote_pending"):
            busy += 1
    policy = cloud.home() / "remote.json"
    if policy.exists():
        config = read_json(policy)
        limit = config.get("max_jobs") if isinstance(config, dict) else None
        check(type(limit) is int and limit > 0, "Invalid remote.json max_jobs")
        check(busy < limit, "All remote worker slots are occupied")


def launch(args, folder, spec, record):
    native = args.operation == "reserve"
    check(record["state"] == "prepared", "Already attempted. Collect the original job. Never replay.")
    words = r"(?i)\bssh\b" if spec["host"].get("ssh") else r"(?i)\bcodespaces?\b"
    check(re.search(words, args.approval) and len(args.approval.split()) >= 3,
          "Supply the owner's explicit approval for this host and scope")
    if spec["host"]["private"]:
        names = re.findall(r"[a-zA-Z0-9_./-]+", args.approval.casefold())
        check(spec["repo"].casefold() in names, "Name the exact private repository in the approval")
    wire = prompt(spec)
    check(cloud.preview(spec, wire)["confirm"] == args.confirm and 0 <= time.time() - spec["created"] < 86400
          and spec["helper"] == cloud.digest(source().encode()), "Changed or expired preview")
    check((spec["model"], spec["effort"]) == (cloud.MODEL, cloud.EFFORT), "Unsupported worker settings")
    verify_host(spec)
    repo, cwd, branch = spec["repo"], spec["cwd"], spec["branch"]
    check(cloud_patch.repo_base(cwd, repo) == spec["base"], "Local base changed")
    pin = cloud_checkout.branch_pin(cwd, repo, branch, spec["base"], spec["paths"])
    check(all(spec[k] == v for k, v in pin.items()) and
          cloud_checkout.published_tip(cwd, repo, branch) == spec["base"], "Branch or instructions changed")
    check_capacity(spec)
    lease = cloud.acquire(spec, native=native)
    reserved = False
    try:
        job = spec["job"]
        # Avoid starting a local identity server per simultaneous remote request.
        with file_lock(cloud.root() / "remote-identity.lock", timeout=240):
            binding = login(lease.account, job)
        outgoing = {k: spec[k] for k in ("job", "repo", "base", "branch", "tree", "rules", "paths", "model", "effort")}
        outgoing.update(private=spec["host"]["private"], ssh=bool(spec["host"].get("ssh")),
                        staged=time.time(), identity=binding, confirm=args.confirm, outgoing=wire)
        reply = request(spec, "stage", args.confirm, outgoing)
        check(reply["state"] == "ready", "Missing Codespace checkout evidence")
        with file_lock(cloud.root() / "admit.lock"):
            check_capacity(spec)
            record.update(state="unresolved", started=time.time(), confirm=args.confirm, approval=args.approval,
                          identity=binding, sent_sha256=cloud.digest(wire.encode()), native=native, remote_pending=True,
                          **observed.manager_identity())
            write_json(folder / "status.json", record)
            lease.reserve_cloud(job)
            reserved = True
    finally:
        lease.release(keep_owner=reserved)
    worker = f".local/share/csa-codex/jobs/{job}/worker.py"
    manifest = cloud.digest(json.dumps(outgoing).encode())
    command = (f'cd "$HOME" && echo "{spec["helper"]}  {worker}" | sha256sum --status -c - && '
               f'exec /usr/bin/python3 -I {worker} {manifest} launch')
    program, prefix = ssh(spec["host"])
    argv = [*prefix, command]
    if native:
        return {**cloud.status_for(job), "native_argv": [find_program(program), *argv]}
    reply = gh(*argv, program=program)
    check(reply == {"launched": job}, "No launch acknowledgement. Check the original job.")
    return cloud.status_for(job)


def verify_result(spec, record, result, folder):
    check(result["state"] == "complete" and result["base"] == spec["base"] and result["tree"] == spec["tree"]
          and result["identity"] == record["identity"] and result["sent"] == record["sent_sha256"],
          "Missing checkout, identity or prompt evidence")
    check(result["model"] == cloud.MODEL and result["effort"] == cloud.EFFORT, "Unverified model or effort")
    tid = str(uuid.UUID(result["thread"]))
    check(result["answer"].strip(), "Missing worker report")
    if spec["paths"]:
        patch = base64.b64decode(result["patch"], validate=True)
        check(0 < len(patch) <= codespace_host.MAX_PATCH and hashlib.sha256(patch).hexdigest() == result["patch_sha256"],
              "Patch size or digest mismatch")
        check(cloud_patch.repo_base(spec["cwd"], spec["repo"]) == spec["base"], "Local HEAD changed")
        clean, paths = cloud_patch.verify(spec["cwd"], spec["base"], spec["paths"], patch, result["result_tree"], folder)
        write_private(folder / "review.patch", clean)
        record.update(files=paths, patch_sha256=cloud.digest(clean), tree=result["result_tree"])
    else:
        check("patch" not in result, "Unexpected patch for a report")
    write_text(folder / "result.md", result["answer"])
    record.update(state="review", thread_id=tid, model=result["model"], effort=result["effort"])


def collect(args, folder, spec, record):
    check(record["state"] == "unresolved", "No pending Codespace job")
    check(cloud.preview(spec, prompt(spec))["confirm"] == record["confirm"], "Local plan changed")
    result = getattr(args, "receipt", None)
    if result is None:
        verify_host(spec)
        op = "discard" if (getattr(args, "discard", "") or "").strip() else args.operation
        result = request(spec, op, record["confirm"])
    else:
        check(result["job"] == args.job and result["confirm"] == record["confirm"], "Wrong waiting job")
    if result["state"] == "pending":
        return cloud.status_for(args.job)
    check(result["state"] in ("failed", "complete", "unverified"), "Missing terminal evidence")
    write_json(folder / "receipt.json", result)
    if result["state"] == "failed":
        record.update(state="failed")
    elif getattr(args, "discard", "") and args.discard.strip():
        record.update(state="discarded", reason=args.discard)
    else:
        verify_result(spec, record, result, folder)
    record.update(remote_pending=False, collected_at=time.time())
    write_json(folder / "status.json", record)
    return cloud.status_for(args.job)


def add_parser(sub):
    parser = sub.add_parser("remote", aliases=["codespace"], help="Delegate via SSH or GitHub Codespaces.",
                            allow_abbrev=False)
    ops = parser.add_subparsers(dest="operation", required=True)
    plan = ops.add_parser("prepare", allow_abbrev=False)
    targets = plan.add_mutually_exclusive_group()
    targets.add_argument("--codespace", help="Existing personally billed Codespace for this repository")
    targets.add_argument("--ssh-host", help="Approved Linux alias in your SSH configuration")
    for name in ("repo", "cwd", "branch", "task"):
        plan.add_argument("--" + name, required=True)
    plan.add_argument("--account", default="primary")
    plan.add_argument("--path", action="append")
    plan.add_argument("--allow-private", action="store_true")
    for action in ("reserve", "start", "status", "collect", "cancel"):
        op = ops.add_parser(action, allow_abbrev=False)
        op.add_argument("job")
        if action in ("reserve", "start"):
            op.add_argument("--confirm", required=True)
            op.add_argument("--approval", required=True)
        elif action == "collect":
            op.add_argument("--discard")
            op.add_argument("--wait", type=int, default=0)


def command(args):
    check(not os.environ.get("CLI_SUBAGENTS_JOB_ID") and os.environ.get("CLI_SUBAGENTS_DEPTH", "0") == "0",
          "Only the manager may operate Codespaces")
    try:
        if args.operation == "prepare":
            result = prepare(args)
        else:
            wait = getattr(args, "wait", 0)
            check(0 <= wait <= 1800, "Wait must be 0 to 1800 seconds")
            if wait:
                check(not args.discard, "Discard only after the terminal check")
                # A concurrent manager can still cancel while SSH waits.
                _, spec, record = cloud.load(args.job)
                check(spec.get("backend") == "codespace" and record["state"] == "unresolved"
                      and cloud.preview(spec, prompt(spec))["confirm"] == record["confirm"], "No matching pending job")
                verify_host(spec)
                args.receipt = request(spec, "collect", record["confirm"], wait=wait)
            with file_lock(cloud.job_dir(args.job) / "submit.lock", timeout=0):
                folder, spec, record = cloud.load(args.job)
                check(spec.get("backend") == "codespace", "Not a Codespace job")
                if args.operation in ("start", "reserve"):
                    result = launch(args, folder, spec, record)
                elif args.operation == "status":
                    result = cloud.status_for(args.job)
                else:
                    result = collect(args, folder, spec, record)
    except (OSError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Unverified Codespace operation ({type(exc).__name__}). Check status before continuing.") from exc
    print(json.dumps(result))
    return 3 if result.get("state") in ("failed", "unresolved") and args.operation in ("collect", "cancel") else 0
