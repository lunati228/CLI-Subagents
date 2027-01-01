"""Manager-operated Cloud turns. Keep their ledger separate from resumable local workers."""

from argparse import Namespace
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

from . import accounts, cloud_checkout as checkout_ops, cloud_research, jobs, limits, model_rules, observed, pins, quota
from .plans import account_cap
from .cloud_patch import CHUNK, check, decode, origins, repo_base, safe_path, verify
from .config import default_primary, home, load_config
from .cloud_identity import chatgpt_id
from .fsutil import file_lock, make_private_dir, read_json, unlock, write_json, write_private, write_text
from .hosts import detect_host
from .runtimes.codex import FILE_AUTH, LIMIT_RE

MODEL = "gpt-6.3-astra"
EFFORT = "high"
BINARY_SHA256 = "1ced3037c27ab68bd7e53e7ef5801293fea743ec7474b6318d2788c8d0bbf9a2"


def root():
    return home() / "cloud"


def job_dir(job):
    check(re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", job), "Invalid Cloud job ID")
    return root() / "jobs" / job


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prompt(spec, *, legacy=False):
    check(not spec.get("backend"), "Use the job’s original endpoint")
    job = spec["job"]
    text = (f"[depth 2 of 2: you can't start subagents] Cloud job {job}. "
            "Use only the approved task workspace. No remote writes, publishing, pushes, PRs, "
            "secrets, connections to other services, personal files or helpers. Never change Git refs. "
            "Leave verification and integration to the local manager. Report checks actually run.\n")
    if spec.get("public_research"):
        text = text.replace("connections to other services", "connections except the approved public search")
        return text + ("Public report only. No repository, shell, files, other tools or private data. "
                       "Use only codex_apps search_service.web_run with system2_search_query (q only), "
                       "open, find or click on public HTTPS sources.\n") + spec["task"]
    if spec["repo"] == "none":
        return text + "No repository. Return a report only.\n" + spec["task"]
    base = spec["base"]
    cd = ""
    if spec.get("branch"):
        folder = "/tmp/csa-" + job
        cd = "cd " + folder + "\n"
        text = text.replace("Never change Git refs.", "Only the initial clone may create refs.")
        text = text.replace("connections to other services", "connections except the approved GitHub clone")
        text += (f"First action: run this exact shell command, unchanged. If it fails, stop. No retries, "
                 "grants, other clones or ref changes. Use only this clone for the rest of the task. "
                 f"Read applicable tracked instructions before work, including {json.dumps(sorted(spec['rules']))}.\n"
                 + checkout_ops.script(spec) + "\n")
    else:
        text += (f"Use only the prepared checkout of github.com/{spec['repo']}. "
                 f"Check origin, clean status and git rev-parse HEAD == {base} before work. "
                 "Stop and report any mismatch. Read AGENTS.md and applicable tracked instructions.\n")
        # Previously approved native turns must still match their original prompt byte for byte.
        if legacy:
            checkout = f"""case "$(git remote get-url origin)" in https://github.com/{spec['repo']}|https://github.com/{spec['repo']}.git|git@github.com:{spec['repo']}.git) ;; *) exit 1 ;; esac
test -z "$(git status --porcelain)"
test "$(git rev-parse HEAD)" = "{base}"
"""
        else:
            checkout = f"""origin=$(git remote get-url origin)
origin=$(printf '%s' "$origin" | LC_ALL=C tr 'A-Z' 'a-z')
case "$origin" in {"|".join(origins(spec["repo"]))}) ;; *) exit 1 ;; esac
status=$(git status --porcelain)
test -z "$status"
head=$(git rev-parse HEAD)
test "$head" = "{base}"
"""
        text += f"""Run this as the first shell check at the repo root. Stop on failure.
set -eu
{checkout}echo CSA0 {job} {base}
"""
    if not spec["paths"]:
        return text + "Report only. Do not edit files.\n" + spec["task"]
    clean = '''git diff --quiet --
untracked=$(git ls-files --others --exclude-standard)
test -z "$untracked"'''
    if legacy:
        clean = '''test -z "$(git diff --name-only)"
test -z "$(git ls-files --others --exclude-standard)"'''
    file_args = " ".join(f"'{path}'" for path in spec["paths"])
    return text + f"""Edit only these paths: {json.dumps(spec['paths'])}. No commits.
{spec['task']}
At the repository root, finish with this separate shell call. Keep the patch outside the checkout.
set -eu
{cd}BASE={base}
test "$(git rev-parse HEAD)" = "$BASE"
OUT=/tmp/{job}.patch
git add -A -- {file_args}
{clean}
git diff --cached --binary --full-index --no-ext-diff --no-textconv --no-renames "$BASE" -- > "$OUT"
gzip -n -c "$OUT" > "$OUT.gz"
echo CSA2 "$BASE" "$(git write-tree)" "$(wc -c < "$OUT")" "$(sha256sum "$OUT" | cut -d' ' -f1)" "$(wc -c < "$OUT.gz")"
Divide the last number by {CHUNK}, rounding up. Emit that many chunks in order, one shell tool call each.
Replace both N placeholders with the zero-based index. No loops or abbreviations.
echo CSA2-N $(dd if=/tmp/{job}.patch.gz bs={CHUNK} skip=N count=1 status=none | base64 -w0)
Keep both files in the VM for recovery. Never include bytes in the final answer. Return a short report.
"""


def prepare(args, *, save=True):
    check(args.account and re.fullmatch(r"[a-zA-Z0-9._-]+", args.account), "Name a CSA account")
    branch = getattr(args, "branch", None)
    research = getattr(args, "public_research", False)
    check(type(research) is bool, "Use a boolean for public_research")
    check(not research or (args.repo == "none" and args.env == checkout_ops.DEFAULT),
          "Public research requires the default empty environment and no repository")
    check(branch is None or (branch and args.repo != "none" and args.env == checkout_ops.DEFAULT),
          "A branch clone needs a repository and the default environment")
    options = {"workspace": checkout_ops.catalog_workspace(args.env, args.catalog, args.repo)}
    if research:
        options["public_research"] = True
    task = args.task.strip()
    check(task and len(task) <= 8000, "Provide a short, explicit Cloud task")
    cloud_research.check_text(task)
    paths = args.path or []
    check(len(paths) <= 32 and all(map(safe_path, paths)) and
          len({s.casefold() for s in paths}) == len(paths), "Specify distinct, safe relative file paths")
    cwd = str(Path(args.cwd).resolve(strict=True)) if args.cwd else None
    if args.repo == "none":
        check(not paths and not cwd, "No-repository jobs take no local path or checkout")
        base = None
    else:
        check(cwd and (branch or args.env != checkout_ops.DEFAULT), "Specify --cwd and an explicit --branch for default")
        base = repo_base(cwd, args.repo)
        if branch:
            options.update(checkout_ops.branch_pin(cwd, args.repo, branch, base, paths))
    spec = dict(job=jobs.new_job_id(), env=args.env, repo=args.repo, cwd=cwd, base=base, paths=paths,
                task=task, account=args.account, model=MODEL, effort=EFFORT, created=time.time(), **options)
    if save:
        save_plan(spec)
    return preview(spec)


def save_plan(spec, batch=None):
    folder = job_dir(spec["job"])
    make_private_dir(folder.parent)
    folder.mkdir(mode=0o700)
    write_json(folder / "plan.json", spec)
    write_json(folder / "status.json", {"state": "prepared", "batch": batch})


def preview(spec, wire=None):
    if wire is None:
        wire = prompt(spec)
    identifier = digest(json.dumps([spec, wire], sort_keys=True).encode())
    return {**spec, "outgoing": wire, "confirm": identifier}


def load(job):
    folder = job_dir(job)
    spec = read_json(folder / "plan.json")
    status = read_json(folder / "status.json")
    check(isinstance(spec, dict) and spec.get("job") == job and isinstance(status, dict), "Unknown or damaged Cloud job")
    return folder, spec, status


def binary_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pinned_binary():
    binary = root() / "bin" / "0.180.0" / "codex.exe"
    check(binary.is_file() and binary_hash(binary) == BINARY_SHA256, "Missing or unverified Codex 0.180.0")
    return str(binary)


def environment(account):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "WINDIR", "COMSPEC",
        "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE", "PATH", "PATHEXT"}}
    env["CODEX_HOME"] = str(account.home)
    return env


NATIVE_ROUTE = ("Use the official Codex CLI directly from an empty folder on the approved login: "
                "codex exec --cloud --env ENV_ID --ignore-user-config --skip-git-repo-check --json "
                "-m gpt-6.3-astra --effort high - (0.180.0 or newer). "
                "Keep the owner's approval, quota and local verification rules.")


def auth_args(account):
    return [] if account.is_primary else ["-c", FILE_AUTH]


def target(runtime, name):
    account = runtime.find(name)
    check(account and account.enabled and account in runtime.pool_accounts(),
          "Use an enabled Codex subscription account")
    check(not runtime.pools and not runtime.proxy and not account.proxy and not account.spend_caps
          and account.spend_cap_usd is None and account.openrouter_weekly_cap_usd is None
          and account.job_budget_usd is None and account.kind in (None, "subscription"),
          "Unsupported account policy. Keep this job local.")
    return account


def dispatch_route(runtime, account, *, route=NATIVE_ROUTE):
    """Check only new dispatches. Recovery must work regardless of the collecting host."""
    host = detect_host()
    if host != "codex" and not (host == "unknown" and os.environ.get("CODEX_SESSION_ID")):
        return
    refusal = "Cannot start a worker on this session's own Codex account. " + route
    check(not accounts.caller_accounts(runtime, [account]), refusal)
    binary = pinned_binary()
    caller = environment(account)
    caller["CODEX_HOME"] = str(default_primary("codex"))
    current = chatgpt_id(binary, caller, [])
    chosen = chatgpt_id(binary, environment(account), auth_args(account))
    check(current and chosen, "Cannot verify distinct ChatGPT users. No Cloud worker started. "
          "Check the selected logins. For your own login, " + route)
    check(current != chosen, refusal)


def acquire(spec, checked=None, *, native=False):
    config = load_config()
    runtime = config.runtime("codex")
    account = target(runtime, spec["account"])
    if pin := pins.find(pins.scope_keys()):
        pin.check(runtime, account.name)
    if native:
        check(account.is_primary and detect_host() == "codex" and accounts.caller_accounts(runtime, [account]),
              "Reserve only for the current primary Codex login")
    elif checked is None:
        if spec.get("backend") == "codespace":
            dispatch_route(runtime, account, route="Use csa remote reserve and launch the approved job via SSH.")
        else:
            dispatch_route(runtime, account)
    else:
        check(checked == account, "Account configuration changed during the batch")
    model_rules.check(config.model_rules, runtime, [account], MODEL, EFFORT, None)
    with file_lock(home() / "state" / "admission.lock"):
        admission = limits.admit(config, "codex", account=account.name, model=MODEL, effort=EFFORT)
        check(admission.account == account.name and admission.effort == EFFORT, "No capacity for the pinned account and effort")
        slots = limits.acquire_execution_slots(config, "codex", MODEL, pinned=account.name)
        check(slots is not None, "No execution slot available")
        try:
            lease, _, _ = accounts.acquire(runtime, pinned=account.name, model=MODEL, job_id=spec["job"])
            check(lease is not None, "No account slot available")
            lease.pool_slots.extend(slots)
            slots = []
            return lease
        finally:
            for handle, path in slots:
                unlock(handle)


def thread_id(folder):
    events = folder / "events.jsonl"
    if events.exists():
        ids = []
        with events.open("rb") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                    if event.get("type") == "thread.started":
                        ids.append(str(uuid.UUID(event["thread_id"])))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
        check(len(ids) <= 1, "Ambiguous Cloud thread log")
        return ids[0] if ids else None
    return None


def batch_id(members):
    return "batch-" + digest(json.dumps(members, sort_keys=True).encode())


def make_batch(args):
    """The batch digest binds every task, path, checkout, environment and generated prompt."""
    source = read_json(Path(args.file))
    check(isinstance(source, dict) and set(source) <= {
        "repo", "env", "account", "cwd", "tasks", "branch", "public_research"},
          "Use one environment, repository, optional checkout and account, and a tasks list")
    tasks = source.get("tasks")
    check(isinstance(tasks, list) and tasks, "Provide one or more tasks")
    plans = []
    used = set()
    for task in tasks:
        if isinstance(task, str):
            task = {"task": task}
        check(isinstance(task, dict) and set(task) <= {"task", "paths"}
              and isinstance(task.get("task"), str) and isinstance(task.get("paths", []), list),
              "Each entry needs task text and optional paths")
        paths = task.get("paths", [])
        check(all(isinstance(name, str) and safe_path(name) for name in paths), "Unsafe file path")
        names = {path.casefold() for path in paths}
        check(names.isdisjoint(used), "Two workers would edit the same file")
        used.update(names)
        plans.append(prepare(Namespace(env=source.get("env", ""), repo=source.get("repo"),
                                       account=source.get("account", "primary"), cwd=source.get("cwd"),
                                       branch=source.get("branch"), catalog=getattr(args, "catalog", None),
                                       public_research=source.get("public_research", False),
                                       task=task["task"], path=paths), save=False))
    check(len({(plan["base"], plan.get("workspace")) for plan in plans}) == 1, "Base changed while planning")
    members = {plan["job"]: plan["confirm"] for plan in plans}
    check(len(members) == len(plans), "Duplicate job ID. Prepare the batch again.")
    batch = batch_id(members)
    for plan in plans:
        save_plan({k: v for k, v in plan.items() if k not in ("confirm", "outgoing")}, batch)
    write_json(root() / "batches" / f"{batch}.json", members)
    return {"batch": batch, "jobs": plans}


def members_for(batch):
    check(re.fullmatch("batch-[a-f0-9]{64}", batch), "Invalid batch ID")
    members = read_json(root() / "batches" / f"{batch}.json")
    check(isinstance(members, dict) and members and batch_id(members) == batch, "Unknown or changed batch")
    return members


def run_batch(args):
    members = members_for(args.job)
    todo, results = [], {}
    for job, confirm in members.items():
        _, spec, record = load(job)
        check(record.get("batch") == args.job and preview(spec)["confirm"] == confirm, "Batch plan changed")
        if record["state"] == "prepared":
            todo.append(Namespace(job=job, confirm=confirm, approval=args.approval, batch=args.job,
                                  catalog=getattr(args, "catalog", None)))
        else:
            results[job] = status_for(job)
    if todo:
        _, first, _ = load(todo[0].job)
        config = load_config()
        runtime = config.runtime("codex")
        account = target(runtime, first["account"])
        dispatch_route(runtime, account)
        for request in todo:
            request.checked = account
        cap, _ = quota.room_cap(runtime, time.time(), MODEL, pinned=account.name)
        counts = limits.count_active()
        available = account_cap(runtime, account) - accounts.busy_slots(runtime, account)
        widths = [available, len(todo)]
        for ceiling in (runtime.max_jobs, cap):
            if ceiling is not None:
                widths.append(ceiling - counts.by_runtime.get("codex", 0))
        if config.max_jobs is not None:
            widths.append(config.max_jobs - counts.total)
        width = min(widths)
        check(width > 0, "No available Cloud capacity")
        with ThreadPoolExecutor(max_workers=width) as pool:
            submitted = {pool.submit(start, request): request.job for request in todo}
            for future in as_completed(submitted):
                job = submitted[future]
                try:
                    results[job] = future.result()
                except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as error:
                    results[job] = {**status_for(job), "error": str(error)}
    return {"batch": args.job, "jobs": [results[j] for j in members]}


def pending_jobs():
    ids = []
    for path in sorted((root() / "jobs").glob("*/status.json")):
        status = read_json(path)
        if isinstance(status, dict) and status.get("state") == "unresolved":
            ids.append(path.parent.name)
    return ids


def check_pending_paths(spec):
    if not spec["paths"]:
        return
    names = {name.casefold() for name in spec["paths"]}
    for other in pending_jobs():
        _, other_spec, _ = load(other)
        if other_spec["repo"].casefold() == spec["repo"].casefold():
            check(names.isdisjoint(p.casefold() for p in other_spec["paths"]),
                  "A pending Cloud job already owns one of these paths")


def cli_completed(folder):
    with (folder / "events.jsonl").open("rb") as events:
        try:
            return any(json.loads(line).get("type") == "turn.completed" for line in events)
        except (ValueError, AttributeError):
            return False


def confirmed(spec, status, confirm):
    check(spec.get("workspace"), "Prepare a fresh preview with a desktop catalog")
    result = preview(spec)
    check(result["confirm"] == confirm and 0 <= time.time() - spec["created"] < 86400,
          "Expired or changed plan. Prepare again.")
    if status.get("batch"):
        check(members_for(status["batch"]).get(spec["job"]) == confirm, "Batch plan changed")
    if spec["cwd"]:
        check(repo_base(spec["cwd"], spec["repo"]) == spec["base"], "Local base changed")
    if spec.get("branch"):
        pin = checkout_ops.branch_pin(spec["cwd"], spec["repo"], spec["branch"], spec["base"], spec["paths"])
        check(all(spec.get(key) == value for key, value in pin.items()), "Checkout pin changed")
    return result


def show(args):
    _, spec, status = load(args.job)
    return confirmed(spec, status, args.confirm)


def workspace_id(binary, env, options):
    return chatgpt_id(binary, env, options, workspace=True)


def preflight(spec, args, account, binary, env):
    current = checkout_ops.catalog_workspace(spec["env"], args.catalog, spec["repo"])
    check(current == spec.get("workspace") == workspace_id(binary, env, auth_args(account)),
          "Cannot verify the selected login and Cloud workspace")
    if spec.get("branch"):
        tip = checkout_ops.published_tip(spec["cwd"], spec["repo"], spec["branch"])
        check(tip == spec["base"], "Stale tracking branch or unpublished local base. Do not push.")


def start(args):
    native = getattr(args, "operation", None) == "reserve"
    check(re.search(r"(?i)\bcloud\b", args.approval) and len(args.approval.split()) >= 3,
          "Supply the owner's explicit Cloud approval in their own words")
    if args.job.startswith("batch-"):
        check(not native, "Reserve one approved job at a time by job ID")
        return run_batch(args)
    with file_lock(job_dir(args.job) / "submit.lock", timeout=0):
        folder, spec, status = load(args.job)
        check(status["state"] == "prepared", "Already attempted. Check the original Cloud thread.")
        batch = status.get("batch")
        if native and batch:
            check(args.confirm == batch, "Use the approved batch ID with --confirm")
            args.confirm = members_for(batch)[args.job]
        else:
            check(batch == getattr(args, "batch", None), "Use the approved batch ID to start this job")
        plan = confirmed(spec, status, args.confirm)
        lease = acquire(spec, getattr(args, "checked", None), native=native)
        try:
            binary = pinned_binary()
            env = environment(lease.account)
            with tempfile.TemporaryDirectory(dir=folder) as empty:
                auth = subprocess.run([binary, "login", "status", *auth_args(lease.account)], env=env, cwd=empty,
                                      capture_output=True, timeout=30)
                check(auth.returncode == 0 and b"Logged in using ChatGPT" in auth.stdout + auth.stderr,
                      "ChatGPT subscription login required")
                preflight(spec, args, lease.account, binary, env)
                wire = plan["outgoing"]
                record = {"state": "unresolved", "started": time.time(), "approval": args.approval,
                          "confirm": args.confirm, "sent_sha256": digest(wire.encode()), "native": native,
                          "batch": batch, "remote_pending": True, **observed.manager_identity()}
                with file_lock(root() / "admit.lock"):
                    check_pending_paths(spec)
                    write_json(folder / "status.json", record)
                    lease.reserve_cloud(args.job)
                if native:
                    return {**plan, "binary": binary, "sent_sha256": record["sent_sha256"],
                            "events_file": str(folder / "events.jsonl")}
                with (folder / "events.jsonl").open("xb") as events, (folder / "stderr.log").open("xb") as err:
                    command = [binary, "exec", "--cloud", "--ignore-user-config", "--skip-git-repo-check",
                               "--json", *auth_args(lease.account), "--env", spec["env"], "-m", MODEL, "--effort", EFFORT,
                               "-o", str(folder / "answer.txt"), "-"]
                    try:
                        result = subprocess.run(command, input=wire.encode(), env=env, cwd=empty,
                                                stdout=events, stderr=err, timeout=1800)
                        record.update(exit_code=result.returncode)
                    except (KeyboardInterrupt, subprocess.TimeoutExpired):
                        record.update(interrupted=True)
                record.update(thread_id=thread_id(folder), client_ended=time.time())
                if record.get("exit_code") and not record["thread_id"]:
                    error = (folder / "stderr.log").read_text(encoding="utf-8", errors="replace")[-4000:]
                    if LIMIT_RE.search(error):
                        minutes = load_config().runtime("codex").cooldown_minutes
                        accounts.set_cooldown("codex", lease.account.name, accounts.cooldown_end(error, None, minutes),
                                              "Cloud usage limit")
                        record.update(state="refused")
                record["remote_pending"] = not (record["state"] == "refused" or
                                                 (record.get("exit_code") == 0 and cli_completed(folder)))
                write_json(folder / "status.json", record)
                return status_for(args.job)
        finally:
            lease.release(keep_owner=read_json(folder / "status.json", {}).get("remote_pending", False))


def status_for(job):
    if job.startswith("batch-"):
        return {"batch": job, "jobs": [status_for(key) for key in members_for(job)]}
    folder, spec, record = load(job)
    return {"job": job, "env": spec["env"], "repo": spec["repo"], "state": record["state"],
            "batch": record.get("batch"), "remote_pending": bool(record.get("remote_pending")),
            "files": record.get("files", []), "patch_sha256": record.get("patch_sha256"),
            "thread_id": record.get("thread_id") or thread_id(folder),
            "exit_code": record.get("exit_code"), "folder": str(folder)}


def approved_turn(receipt, spec, confirm, *, live=False):
    check(len(receipt["turns"]) == 1, "Need one turn with no follow-ups")
    turn = receipt["turns"][0]
    check(turn["status"] in ("completed", "failed", "interrupted") or (live and turn["status"] == "inProgress"),
          "Turn is still active or unknown")
    users = [i for i in turn["items"] if i["type"] == "userMessage"]
    check(len(users) == 1 and len(users[0]["content"]) == 1, "Missing or ambiguous user message")
    sent = users[0]["content"][0]
    wire = sent["text"].replace("\r\n", "\n")
    check(sent["type"] == "text" and any(preview(spec, msg)["confirm"] == confirm
                                          for msg in (wire, wire.removesuffix("\n"), wire.rstrip() + "\n")),
          "Receipt does not match the approved job")
    check(not turn.get("nextCursor") and not turn.get("hasMore")
          and not turn.get("itemCursor") and not turn.get("nextItemCursor"),
          "Incomplete command history")
    check(turn.get("id"), "Missing turn ID")
    return turn


def check_execution(thread, turn, spec):
    check(not any(i.get("truncated") for i in turn["items"]), "Incomplete action evidence")
    cloud_research.actions(turn["items"], spec.get("public_research", False))
    if not spec["paths"]:
        check(not any(i["type"] == "fileChange" for i in turn["items"]), "File change on report-only job")
    if spec.get("branch"):
        checkout_ops.check_first_action(turn["items"], spec)
    check(thread.get("model") == MODEL and thread.get("reasoningEffort") == EFFORT,
          "Astra High unverified. Keep unresolved or discard the terminal turn.")


def verified_answer(thread, turn, spec):
    check_execution(thread, turn, spec)
    check(turn["status"] == "completed" and not turn.get("error"), "Hosted turn failed or was interrupted")
    answers = [i["text"] for i in turn["items"] if i["type"] == "agentMessage" and i.get("phase") == "final_answer"]
    check(len(answers) == 1 and answers[0].strip(), "Missing or ambiguous final answer")
    return answers[0]


def export_outputs(turn, spec, patch_file):
    outputs = []
    for item in turn["items"]:
        if item["type"] != "commandExecution" or not item.get("output"):
            continue
        output = item["output"]
        text = output.get("text", "")
        if not text.startswith(("CSA0 ", "CSA1", "CSA2")):
            continue
        if patch_file and text.startswith(("CSA1-", "CSA2-")):
            continue
        check(item["status"] == "completed" and item["exitCode"] == 0
              and output.get("truncated") is False, "Incomplete export command")
        outputs.append(text.strip())
    marker = checkout_ops.marker(spec) if spec.get("branch") else f"CSA0 {spec['job']} {spec['base']}"
    check(outputs and outputs[0] == marker, "Missing verified checkout evidence")
    return outputs


def collect(args):
    audit = args.operation == "audit-search"
    with nullcontext() if audit else file_lock(job_dir(args.job) / "submit.lock", timeout=0):
        folder, spec, record = load(args.job)
        check(not spec.get("backend"), "Use the job’s original endpoint")
        native = args.native_thread
        pilot = args.operation == "pilot"
        if native:
            check(not spec.get("workspace"), "Use the original reservation for this job")
            check(record["state"] == "prepared", "Cannot associate an attempted job with another thread")
            check(re.search(r"(?i)\bcloud\b", args.approval or "") and len(args.approval.split()) >= 3,
                  "Supply the owner's explicit approval of the native Cloud run")
            confirm = members_for(record["batch"]).get(args.job) if record.get("batch") else args.confirm
            check(confirm == preview(spec)["confirm"] or confirm == preview(spec, prompt(spec, legacy=True))["confirm"],
                  "Confirm the exact preview used for native dispatch")
            record.update(confirm=confirm, approval=args.approval, native=True, thread_id=native)
        else:
            check(record["state"] == "unresolved", "No pending submission for this job")
        receipt = read_json(Path(args.receipt))
        check(isinstance(receipt, dict) and receipt.get("schemaVersion") == 1, "Use a Codex desktop read_thread receipt")
        thread = receipt["thread"]
        tid = thread["id"]
        check(str(uuid.UUID(tid)) == tid and thread.get("hostId") == "durable", "Not a hosted thread")
        emitted = thread_id(folder)
        check(not emitted or tid == emitted, "Wrong Cloud thread for the CLI event log")
        known = record.get("thread_id") or emitted
        check(not known or tid == known, "Wrong Cloud thread")
        check(receipt["page"]["hasMore"] is False and not receipt["page"].get("nextCursor"),
              "Need a complete thread")
        if "environmentConfigId" in thread:
            check(thread["environmentConfigId"] == spec["env"], "Wrong receipt environment")
        if "accountId" in thread and spec.get("workspace"):
            check(thread["accountId"] == spec["workspace"], "Wrong receipt workspace")
        if pilot:
            check(record.get("native") and spec.get("branch") and record.get("remote_pending"),
                  "Pilot requires a reserved native branch job")
            check(thread["status"]["type"] in ("active", "idle"), "Unknown thread state")
            turn = approved_turn(receipt, spec, record["confirm"], live=True)
            check(not record.get("turn") or record["turn"] == turn["id"], "Wrong Cloud turn")
            check(turn["status"] in ("inProgress", "completed") and not turn.get("error"), "Failed pilot")
            check_execution(thread, turn, spec)
            record.update(thread_id=tid, turn=turn["id"])
            write_json(folder / "status.json", record)
            return {**status_for(args.job), "checkout": checkout_ops.marker(spec), "model": MODEL, "effort": EFFORT}
        check(thread["status"]["type"] == "idle", "Need an idle thread")
        if (not native and not audit and not record.get("turn") and receipt["turns"] == []
                and known == tid and args.discard and args.discard.strip()):
            write_json(folder / "receipt.json", receipt)
            record.update(state="discarded", remote_pending=False, remote_status="empty",
                          reason=args.discard, collected_at=time.time())
            write_json(folder / "status.json", record)
            return status_for(args.job)
        turn = approved_turn(receipt, spec, record["confirm"])
        check(not record.get("turn") or record["turn"] == turn["id"], "Wrong Cloud turn")
        if audit:
            check(known == tid and spec["repo"] == "none" and spec["env"] == checkout_ops.DEFAULT,
                  "Only previously bound default reports can be audited")
            verified_answer(thread, turn, dict(spec, public_research=True))
            return {"job": args.job, "search_evidence": "compatible", "state": record["state"]}
        if native:
            record.update(state="unresolved")
            write_json(folder / "status.json", record)
        write_json(folder / "receipt.json", receipt)
        record.update(thread_id=tid, turn=turn["id"], remote_pending=False, remote_status=turn["status"])
        write_json(folder / "status.json", record)
        if args.discard and args.discard.strip():
            record.update(state="discarded", reason=args.discard)
        else:
            answer = verified_answer(thread, turn, spec)
            outputs = []
            if spec["repo"] != "none":
                outputs = export_outputs(turn, spec, args.patch)
            if spec["paths"]:
                patch, tree = decode(outputs[1:], spec["base"], patch_file=Path(args.patch) if args.patch else None)
                cwd = spec["cwd"]
                check(repo_base(cwd, spec["repo"]) == spec["base"], "Local HEAD changed. Use the approved base.")
                clean, paths = verify(cwd, spec["base"], spec["paths"], patch, tree, folder)
                write_private(folder / "review.patch", clean)
                record.update(patch_sha256=digest(clean), files=paths, tree=tree)
            write_text(folder / "result.md", answer)
            record.update(state="review", model=MODEL, effort=EFFORT)
        record.update(collected_at=time.time())
        write_json(folder / "status.json", record)

        return status_for(args.job)


def add_parser(sub):
    parser = sub.add_parser("cloud", help="Prepare, submit or reconcile an explicitly approved Codex Cloud turn.",
                            allow_abbrev=False)
    operations = parser.add_subparsers(dest="operation", required=True)
    batch = operations.add_parser("batch", allow_abbrev=False, help="Preview a JSON list of tasks for one checkout")
    batch.add_argument("file")
    plan = operations.add_parser("prepare", allow_abbrev=False, help="Local preview only")
    plan.add_argument("--env", required=True)
    plan.add_argument("--account", default="primary")
    plan.add_argument("--repo", required=True, help="GitHub owner/repository, or none for an empty environment")
    plan.add_argument("--cwd", help="Local checkout root for base verification")
    plan.add_argument("--path", action="append", help="Exact permitted file. Omit for report only.")
    plan.add_argument("--task", required=True, help="Brief sent as plain text. No local context is added.")
    plan.add_argument("--branch", help="Clone only this published branch in the default environment")
    plan.add_argument("--public-research", action="store_true", help="Public web searches only, no checkout")
    show_plan = operations.add_parser("show", allow_abbrev=False, help="Revalidate the exact local preview")
    show_plan.add_argument("job")
    show_plan.add_argument("--confirm", required=True)
    reserve = operations.add_parser("reserve", allow_abbrev=False, help="Reserve capacity for direct native CLI use only")
    reserve.add_argument("job")
    reserve.add_argument("--confirm", required=True, help="Single digest or batch ID")
    reserve.add_argument("--approval", required=True)
    submit = operations.add_parser("start", allow_abbrev=False, help="Submit once and wait for the CLI")
    submit.add_argument("job")
    submit.add_argument("--confirm", help="Digest of the exact approved preview")
    submit.add_argument("--approval", required=True, help="Owner's own words approving Cloud for this scope")
    for op in (plan, batch, reserve, submit):
        op.add_argument("--catalog", help="Fresh trusted Codex desktop environment list")
    for name in ("pilot", "audit-search"):
        inspect = operations.add_parser(name, allow_abbrev=False)
        inspect.add_argument("job")
        inspect.add_argument("--receipt", required=True)
        inspect.set_defaults(native_thread=None, discard=None)
    operations.add_parser("status", allow_abbrev=False).add_argument("job")
    receive = operations.add_parser("collect", allow_abbrev=False, help="Verify a trusted local desktop receipt")
    receive.add_argument("job")
    receive.add_argument("--receipt", required=True)
    receive.add_argument("--native-thread", help="Associate a prepared job with an existing direct Codex Cloud turn")
    receive.add_argument("--approval", help="Owner's original approval of that direct Cloud turn")
    receive.add_argument("--confirm", help="Preview digest for a single direct job")
    receive.add_argument("--patch", help="Optional original binary Git diff retrieved separately from this thread")
    receive.add_argument("--discard", help="Record a reason to reject the confirmed terminal turn without importing")
    operations.add_parser("pending", allow_abbrev=False)


def command(args):
    check(not os.environ.get("CLI_SUBAGENTS_JOB_ID") and os.environ.get("CLI_SUBAGENTS_DEPTH", "0") == "0",
          "Only the local manager can operate Cloud jobs")
    try:
        if args.operation == "pending":
            result = {"pending": [status_for(key) for key in pending_jobs()]}
        elif args.operation == "status":
            result = status_for(args.job)
        else:
            result = {"prepare": prepare, "batch": make_batch, "start": start, "collect": collect,
                      "reserve": start, "show": show, "pilot": collect, "audit-search": collect}[args.operation](args)
    except (OSError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Cloud job remains unverified ({type(exc).__name__}). Check the plan, CLI and receipt.") from exc
    print(json.dumps(result, ensure_ascii=True))
    return 3 if args.operation == "start" else 0
