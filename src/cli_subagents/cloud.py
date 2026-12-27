"""Manager-operated Cloud turns. Keep their ledger separate from resumable local workers."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

from . import accounts, jobs, limits, model_rules
from .cloud_patch import CHUNK, MAX_CHUNKS, check, decode, repo_base, safe_path, verify
from .config import home, load_config
from .fsutil import file_lock, make_private_dir, read_json, unlock, write_json, write_private, write_text
from .hosts import detect_host
from .runtimes.codex import LIMIT_RE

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


def prompt(spec):
    job = spec["job"]
    text = (f"[depth 2 of 2: you can't start subagents] Cloud job {job}. "
            "Use only the approved task workspace. No remote writes, publishing, pushes, PRs, "
            "secrets, connections to other services, personal files or helpers. Never change Git refs. "
            "Leave verification and integration to the local manager. Report checks actually run.\n")
    if spec["repo"] == "none":
        return text + "No repository. Return a report only.\n" + spec["task"]
    base = spec["base"]
    text += (f"Use only the prepared checkout of github.com/{spec['repo']}. "
             f"Check origin, clean status and git rev-parse HEAD == {base} before work. "
             "Stop and report any mismatch. Read AGENTS.md and applicable tracked instructions.\n")
    text += f"""Run this as the first shell check at the repo root. Stop on failure.
set -eu
case "$(git remote get-url origin)" in https://github.com/{spec['repo']}|https://github.com/{spec['repo']}.git|git@github.com:{spec['repo']}.git) ;; *) exit 1 ;; esac
test -z "$(git status --porcelain)"
test "$(git rev-parse HEAD)" = "{base}"
echo CSA0 {job} {base}
"""
    if not spec["paths"]:
        return text + "Report only. Do not edit files.\n" + spec["task"]
    file_args = " ".join(f"'{path}'" for path in spec["paths"])
    return text + f"""Edit only these paths: {json.dumps(spec['paths'])}. No commits.
{spec['task']}
At the repository root, finish with this separate shell call. Keep the patch outside the checkout.
set -eu
BASE={base}
test "$(git rev-parse HEAD)" = "$BASE"
OUT=/tmp/{job}.patch
git add -A -- {file_args}
test -z "$(git diff --name-only)"
test -z "$(git ls-files --others --exclude-standard)"
git diff --cached --binary --full-index --no-ext-diff --no-textconv --no-renames "$BASE" -- > "$OUT"
echo CSA1 "$BASE" "$(git write-tree)" "$(wc -c < "$OUT")" "$(sha256sum "$OUT" | cut -d' ' -f1)"
Then use a separate shell call per {CHUNK} bytes for the entire file. Replace N with 0,1,... in order.
echo CSA1-N $(dd if=/tmp/{job}.patch bs={CHUNK} skip=N count=1 status=none | base64 -w0)
Stop if empty or more than {MAX_CHUNKS} chunks. Keep these outputs in tool results only. Final answer is a short report.
"""


def prepare(args):
    check(args.account and re.fullmatch(r"[a-zA-Z0-9._-]+", args.account), "Name a CSA account")
    check(re.fullmatch(r"asenvcfg_[a-zA-Z0-9_-]{1,120}", args.env), "Use a saved environment ID")
    task = args.task.strip()
    check(task and len(task) <= 8000, "Provide a short, explicit Cloud task")
    check(not re.search(r"(?i)(?:[a-z]:[\\/]|/users/|/home/|~[/\\]|-----BEGIN .*PRIVATE KEY|"
                        r"sk-[\w-]{20,}|gh[pousr]_[\w]{20,}|github_pat_|authorization\s*:|"
                        r"(?:token|password|api[_-]?key)\s*[:=]\s*\S+)", task), "Remove local paths or sensitive text")
    paths = args.path or []
    check(len(paths) <= 32 and all(map(safe_path, paths)) and
          len({s.casefold() for s in paths}) == len(paths), "Specify distinct, safe relative file paths")
    cwd = str(Path(args.cwd).resolve(strict=True)) if args.cwd else None
    if args.repo == "none":
        check(not paths and not cwd, "No-repository jobs take no local path or checkout")
        base = None
    else:
        check(cwd and args.env != "asenvcfg_base", "Use an explicitly prepared repository environment and --cwd")
        base = repo_base(cwd, args.repo)
    spec = dict(job=jobs.new_job_id(), env=args.env, repo=args.repo, cwd=cwd, base=base, paths=paths,
                task=task, account=args.account, model=MODEL, effort=EFFORT, created=time.time())
    folder = job_dir(spec["job"])
    make_private_dir(folder.parent)
    folder.mkdir(mode=0o700)
    write_json(folder / "plan.json", spec)
    write_json(folder / "status.json", {"state": "prepared"})
    return preview(spec)


def preview(spec):
    wire = prompt(spec)
    identifier = digest(json.dumps([spec, wire], sort_keys=True).encode())
    return {**spec, "outgoing": wire, "confirm": identifier}


def load(job):
    folder = job_dir(job)
    spec = read_json(folder / "plan.json")
    status = read_json(folder / "status.json")
    check(isinstance(spec, dict) and spec.get("job") == job and isinstance(status, dict), "Unknown or damaged Cloud job")
    return folder, spec, status


def pinned_binary():
    binary = root() / "bin" / "0.180.0" / "codex.exe"
    check(binary.is_file() and digest(binary.read_bytes()) == BINARY_SHA256, "Missing or unverified Codex 0.180.0")
    return str(binary)


def environment(account):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "WINDIR", "COMSPEC",
        "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE", "PATH", "PATHEXT"}}
    env["CODEX_HOME"] = str(account.home)
    return env


def acquire(spec):
    config = load_config()
    runtime = config.runtime("codex")
    account = runtime.find(spec["account"])
    check(account and account.enabled and account.is_primary and account in runtime.pool_accounts(),
          "Only the named primary ChatGPT subscription is supported")
    check(detect_host() != "codex" or not accounts.caller_accounts(runtime, [account]),
          "Cannot start a worker on this session's own Codex account")
    check(not runtime.pools and not runtime.proxy and not account.spend_caps and account.spend_cap_usd is None
          and account.job_budget_usd is None and account.kind in (None, "subscription"),
          "Unsupported account policy. Keep this job local.")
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
        with events.open("rb") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                    if event.get("type") == "thread.started":
                        return str(uuid.UUID(event["thread_id"]))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    return None


def start(args):
    with file_lock(root() / "submit.lock"):
        folder, spec, status = load(args.job)
        check(status["state"] == "prepared", "Already attempted. Check the original Cloud thread.")
        check(preview(spec)["confirm"] == args.confirm and 0 <= time.time() - spec["created"] < 86400,
              "Expired or changed plan. Prepare again.")
        check(re.search(r"(?i)\bcloud\b", args.approval) and len(args.approval.split()) >= 3,
              "Supply the owner's explicit Cloud approval in their own words")
        check(not (root() / "pending").exists(), "Reconcile the previous Cloud job first")
        if spec["cwd"]:
            check(repo_base(spec["cwd"], spec["repo"]) == spec["base"], "Local base changed")
        binary = pinned_binary()
        lease = acquire(spec)
        try:
            env = environment(lease.account)
            with tempfile.TemporaryDirectory(dir=folder) as empty:
                auth = subprocess.run([binary, "login", "status"], env=env, cwd=empty,
                                      capture_output=True, timeout=30)
                check(auth.returncode == 0 and b"Logged in using ChatGPT" in auth.stdout + auth.stderr,
                      "ChatGPT subscription login required")
                wire = prompt(spec)
                record = {"state": "unresolved", "started": time.time(), "approval": args.approval,
                          "confirm": args.confirm, "sent_sha256": digest(wire.encode())}
                write_json(folder / "status.json", record)
                write_text(root() / "pending", args.job)
                with (folder / "events.jsonl").open("xb") as events, (folder / "stderr.log").open("xb") as err:
                    command = [binary, "exec", "--cloud", "--ignore-user-config", "--skip-git-repo-check",
                               "--json", "--env", spec["env"], "-m", MODEL, "--effort", EFFORT,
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
                if record.get("state") == "refused":
                    write_json(folder / "status.json", record)
                    (root() / "pending").unlink()
                    return status_for(args.job)
                write_json(folder / "status.json", record)
                return status_for(args.job)
        finally:
            lease.release()


def status_for(job):
    folder, spec, record = load(job)
    return {"job": job, "env": spec["env"], "repo": spec["repo"], "state": record["state"],
            "files": record.get("files", []), "patch_sha256": record.get("patch_sha256"),
            "thread_id": record.get("thread_id") or thread_id(folder),
            "exit_code": record.get("exit_code"), "folder": str(folder)}


def collect(args):
    with file_lock(root() / "submit.lock"):
        folder, spec, record = load(args.job)
        pending = root() / "pending"
        if record["state"] in ("review", "discarded", "refused") and pending.exists() and pending.read_text() == args.job:
            pending.unlink()
            return status_for(args.job)
        check(pending.read_text() == args.job and record["state"] == "unresolved", "No pending submission for this job")
        check(preview(spec)["confirm"] == record["confirm"], "Plan changed after approval")
        check(Path(args.receipt).stat().st_size <= 4 * 1024 * 1024, "Oversized receipt")
        receipt = read_json(Path(args.receipt))
        check(isinstance(receipt, dict) and receipt.get("schemaVersion") == 1, "Use a Codex desktop read_thread receipt")
        thread = receipt["thread"]
        tid = thread["id"]
        check(str(uuid.UUID(tid)) == tid and thread.get("hostId") == "durable", "Not a hosted thread")
        known = record.get("thread_id") or thread_id(folder)
        check(not known or tid == known, "Wrong Cloud thread")
        check(thread["status"]["type"] == "idle" and receipt["page"]["hasMore"] is False
              and len(receipt["turns"]) == 1, "Need one complete, idle thread with no follow-ups")
        turn = receipt["turns"][0]
        check(turn["status"] in ("completed", "failed", "interrupted"), "Turn is still active")
        users = [i for i in turn["items"] if i["type"] == "userMessage"]
        check(len(users) == 1 and len(users[0]["content"]) == 1, "Missing or ambiguous user message")
        sent = users[0]["content"][0]
        check(sent["type"] == "text" and sent["text"].replace("\r\n", "\n").rstrip() == prompt(spec).rstrip(),
              "Receipt does not match the approved job")
        check(len(turn["items"]) < 100 and not turn.get("nextCursor") and not turn.get("hasMore")
              and not turn.get("itemCursor") and not turn.get("nextItemCursor"),
              "Incomplete command history")
        check(turn.get("id"), "Missing turn ID")
        write_json(folder / "receipt.json", receipt)
        if args.discard and args.discard.strip():
            record.update(state="discarded", reason=args.discard)
        else:
            check(thread.get("model") == MODEL and thread.get("reasoningEffort") == EFFORT,
                  "Astra High unverified. Keep unresolved or discard the terminal turn.")
            check(turn["status"] == "completed" and not turn.get("error"), "Hosted turn failed or was interrupted")
            answers = [i["text"] for i in turn["items"] if i["type"] == "agentMessage" and i.get("phase") == "final_answer"]
            check(len(answers) == 1 and answers[0].strip(), "Missing or ambiguous final answer")
            check(not any(i["type"] in ("collabAgentToolCall", "modelRerouted", "mcpToolCall") for i in turn["items"]),
                  "Unsupported delegation or model change")
            if spec["repo"] != "none":
                outputs = []
                for item in turn["items"]:
                    if item["type"] == "commandExecution" and item.get("output"):
                        output = item["output"]
                        if output.get("text", "").startswith(("CSA0 ", "CSA1")):
                            check(item["status"] == "completed" and item["exitCode"] == 0
                                  and output.get("truncated") is False, "Incomplete export command")
                            outputs.append(output["text"].strip())
                check(outputs and outputs[0] == f"CSA0 {spec['job']} {spec['base']}", "Missing verified checkout evidence")
            if spec["paths"]:
                patch, tree = decode(outputs[1:], spec["base"])
                cwd = spec["cwd"]
                check(repo_base(cwd, spec["repo"]) == spec["base"], "Local HEAD changed. Use the approved base.")
                clean, paths = verify(cwd, spec["base"], spec["paths"], patch, tree, folder)
                write_private(folder / "review.patch", clean)
                record.update(patch_sha256=digest(clean), files=paths, tree=tree)
            write_text(folder / "result.md", answers[0])
            record.update(state="review", model=MODEL, effort=EFFORT)
        record.update(thread_id=tid, turn=turn["id"], remote_status=turn["status"], collected_at=time.time())
        write_json(folder / "status.json", record)
        pending.unlink()
        return status_for(args.job)


def add_parser(sub):
    parser = sub.add_parser("cloud", help="Prepare, submit or reconcile an explicitly approved Codex Cloud turn.",
                            allow_abbrev=False)
    operations = parser.add_subparsers(dest="operation", required=True)
    plan = operations.add_parser("prepare", allow_abbrev=False, help="Local preview only")
    plan.add_argument("--env", required=True)
    plan.add_argument("--account", required=True)
    plan.add_argument("--repo", required=True, help="GitHub owner/repository, or none for an empty environment")
    plan.add_argument("--cwd", help="Local checkout root for base verification")
    plan.add_argument("--path", action="append", help="Exact permitted file. Omit for report only.")
    plan.add_argument("--task", required=True, help="Brief sent as plain text. No local context is added.")
    submit = operations.add_parser("start", allow_abbrev=False, help="Submit once and wait for the CLI")
    submit.add_argument("job")
    submit.add_argument("--confirm", required=True, help="Digest of the exact approved preview")
    submit.add_argument("--approval", required=True, help="Owner's own words approving Cloud for this scope")
    operations.add_parser("status", allow_abbrev=False).add_argument("job")
    receive = operations.add_parser("collect", allow_abbrev=False, help="Verify a trusted local desktop receipt")
    receive.add_argument("job")
    receive.add_argument("--receipt", required=True)
    receive.add_argument("--discard", help="Record a reason to reject the confirmed terminal turn without importing")
    operations.add_parser("pending", allow_abbrev=False)


def command(args):
    check(not os.environ.get("CLI_SUBAGENTS_JOB_ID") and os.environ.get("CLI_SUBAGENTS_DEPTH", "0") == "0",
          "Only the local manager can operate Cloud jobs")
    try:
        if args.operation == "pending":
            file = root() / "pending"
            result = status_for(file.read_text()) if file.exists() else {"pending": None}
        elif args.operation == "status":
            result = status_for(args.job)
        else:
            result = {"prepare": prepare, "start": start, "collect": collect}[args.operation](args)
    except (OSError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Cloud job remains unverified ({type(exc).__name__}). Check the plan, CLI and receipt.") from exc
    print(json.dumps(result, ensure_ascii=True))
    return 3 if args.operation == "start" else 0
