"""Cloud tests use only a fake CLI, fake desktop receipts and disposable local Git objects."""

import base64
from contextlib import redirect_stdout, redirect_stderr
from hashlib import sha256
import gzip
import io
import threading
import time
import shlex

from test_cloud_checkout import shell
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch
import uuid

from helpers import TempHome
from cli_subagents import cli, cloud, cloud_checkout, cloud_patch, jobs, accounts
from cli_subagents.fsutil import read_json


class CloudTests(TempHome):
    def setUp(self):
        super().setUp()
        os.environ.pop("CODEX_SESSION_ID", None)
        self.write_config()
        self.codex = self.root / "codex"
        self.codex.mkdir()
        self.expected_home = self.codex
        with (self.home / "config.toml").open("a", encoding="utf-8") as file:
            file.write(f'\n[codex]\nprimary = {json.dumps(str(self.codex))}\ninclude_primary = true\n')
        self.thread = str(uuid.uuid4())
        self.barrier = None
        self.receipt = self.root / "receipt.json"
        self.git_run = subprocess.run
        self.calls = []
        self.failure = None
        self.catalog()
        self.enterContext(patch.object(cloud, "workspace_id", return_value=self.workspace))

    def cli(self, *args, code=0, catalog=True):
        if catalog and args[0] in ("prepare", "batch", "start") and "--catalog" not in args:
            args = (*args, "--catalog", str(self.snapshot))
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            rc = cli.main(["cloud", *args])
        self.assertEqual(rc, code, err.getvalue() + out.getvalue())
        return json.loads(out.getvalue()) if code != 2 else err.getvalue()

    def plan(self, **kw):
        plan = self.cli("prepare", "--env", "asenvcfg_base", "--repo", "none", "--account", "primary",
                        "--task", "Check the sample", **kw)
        self.assertNotIn(str(self.root), plan["outgoing"])
        return plan

    def run_fake(self, argv, **kw):
        if Path(argv[0]).stem == "git":
            return self.git_run(argv, **kw)
        self.assertEqual(argv[0], "pinned-client")
        if "login" in argv:
            output = b"Logged in using ChatGPT" if self.failure != "auth" else b"API key"
            return subprocess.CompletedProcess(argv, 0, output, b"")
        self.calls.append(argv)
        if self.barrier:
            self.barrier.wait(timeout=45)
        self.assertEqual(list(Path(kw["cwd"]).iterdir()), [])
        self.assertNotIn("OPENAI_API_KEY", kw["env"])
        self.assertNotIn("CLI_SUBAGENTS_JOB_ID", kw["env"])
        self.assertNotIn("CODEX_API_KEY", kw["env"])
        self.assertEqual(kw["env"]["CODEX_HOME"], str(self.expected_home))
        self.assertIn("--cloud", argv)
        self.assertIn("--ignore-user-config", argv)
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.3-astra")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.sent = kw["input"].decode()
        if self.failure == "quota":
            kw["stderr"].write(b"usage limit")
            return subprocess.CompletedProcess(argv, 1)
        tid = str(uuid.uuid4()) if self.barrier else self.thread
        kw["stdout"].write((json.dumps({"type": "thread.started", "thread_id": tid}) + "\n").encode())
        if self.failure == "timeout":
            raise subprocess.TimeoutExpired(argv, 1)
        if self.failure == "cancel":
            raise KeyboardInterrupt
        if self.failure == "lost":
            return subprocess.CompletedProcess(argv, 1)
        kw["stdout"].write(b'{"type":"turn.completed"}\n')
        return subprocess.CompletedProcess(argv, 0)

    def start(self, plan, approval="Owner approves Cloud for this sample", code=3):
        with patch.object(cloud, "pinned_binary", return_value="pinned-client"), \
                patch.object(cloud.subprocess, "run", side_effect=self.run_fake):
            return self.cli("start", plan["job"], "--approval", approval, "--confirm", plan["confirm"], code=code)

    def evidence(self, plan, outputs=()):
        items = [{"type": "userMessage", "content": [{"type": "text", "text": plan["outgoing"]}]}]
        for output in outputs:
            items.append({"type": "commandExecution", "status": "completed", "exitCode": 0,
                          "output": {"text": output, "truncated": False}})
        items.append({"type": "agentMessage", "phase": "final_answer", "text": "Report"})
        return dict(schemaVersion=1, thread=dict(id=self.thread, hostId="durable", status=dict(type="idle"),
                    model=cloud.MODEL, reasoningEffort="high"), page=dict(hasMore=False),
                    turns=[dict(id="turn1", status="completed", items=items)])

    def collect(self, plan, receipt, *extra, code=0):
        self.receipt.write_text(json.dumps(receipt), encoding="utf-8")
        return self.cli("collect", plan["job"], "--receipt", str(self.receipt), *extra, code=code)

    def test_preview_approval_pinning_and_no_replay(self):
        p = self.plan()
        self.assertEqual(self.cli("pending")["pending"], [])
        self.start(p, approval="yes", code=2)
        self.start(dict(p, confirm="forged"), code=2)
        self.assertFalse(self.calls)
        with patch.dict(os.environ, OPENAI_API_KEY="fixture", CODEX_API_KEY="fixture"):
            result = self.start(p)
        self.assertEqual(result["state"], "unresolved")
        self.assertEqual(self.sent, p["outgoing"])
        self.assertEqual(self.cli("pending")["pending"][0]["thread_id"], self.thread)
        self.assertIn("Already attempted", self.start(p, code=2))
        self.start(p, code=2)
        self.assertEqual(len(self.calls), 1)
        receipt = self.evidence(p)
        self.assertEqual(self.collect(p, receipt)["state"], "review")
        self.assertEqual(self.cli("pending")["pending"], [])
        self.assertFalse(jobs.job_dir(p["job"]).exists())
        self.collect(p, receipt, code=2)

    def batch(self, tasks, code=0, **kwargs):
        path = self.root / "plan.json"
        path.write_text(json.dumps({**dict(repo="none", env="asenvcfg_base", tasks=tasks), **kwargs}))
        return self.cli("batch", str(path), code=code)

    def launch_batch(self, plan, code=3):
        with patch.object(cloud, "pinned_binary", return_value="pinned-client"), \
                patch.object(cloud.subprocess, "run", side_effect=self.run_fake):
            return self.cli("start", plan["batch"], "--approval", "Approve Cloud for these tasks", code=code)

    def set_caps(self, cap):
        with (self.home / "config.toml").open("a", encoding="utf-8") as file:
            file.write(f"primary_max_jobs = {cap}\nmax_jobs = {cap}\n")

    def test_batch_eight_workers_one_approval_and_independent_returns(self):
        self.set_caps(8)
        p = self.batch([f"Check sample {n}" for n in range(8)])
        self.assertFalse(self.calls)
        self.assertIn("batch ID", self.start(p["jobs"][0], code=2))
        self.barrier = threading.Barrier(8)
        result = self.launch_batch(p)
        self.assertEqual([x["state"] for x in result["jobs"]], ["unresolved"] * 8, result)
        self.assertEqual(len({x["thread_id"] for x in result["jobs"]}), 8)
        self.assertEqual(len(self.cli("pending")["pending"]), 8)
        self.assertEqual(len(self.calls), 8)
        self.launch_batch(p)
        self.assertEqual(len(self.calls), 8)
        for plan, job in reversed(list(zip(p["jobs"], result["jobs"]))):
            self.thread = job["thread_id"]
            self.collect(plan, self.evidence(plan))
        self.assertEqual(self.cli("pending")["pending"], [])
        self.assertTrue(all(j["state"] == "review" for j in self.cli("status", p["batch"])["jobs"]))

    def test_occupied_local_slot_and_more_tasks_than_slots(self):
        self.set_caps(3)
        p = self.batch(["one", "two", "three", "four"])
        runtime = cloud.load_config().runtime("codex")
        lease, _, _ = accounts.acquire(runtime, pinned="primary", model=cloud.MODEL)
        self.assertIsNotNone(lease)
        self.addCleanup(lease.release)
        self.barrier = threading.Barrier(2)
        r = self.launch_batch(p)
        self.assertTrue(all(not j.get("error") for j in r["jobs"]), r)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(accounts.busy_slots(runtime, runtime.primary_account()), 1)

    def test_edit_overlap_scope_and_batch_tamper(self):
        with patch.object(cloud, "repo_base", return_value="a" * 40):
            error = self.batch([{"task": "one", "paths": ["file.txt"]}, {"task": "two", "paths": ["FILE.txt"]}],
                               repo="example/sample", env=self.saved_checkout(), cwd=str(self.project), code=2)
            self.assertIn("same file", error)
        self.catalog()
        p = self.batch(["one", "two"])
        path = cloud.job_dir(p["jobs"][1]["job"]) / "plan.json"
        path.write_text(json.dumps({**read_json(path), "task": "different"}))
        self.assertIn("changed", self.launch_batch(p, code=2))
        self.assertFalse(self.calls)

    def test_quota_room_step_limits_batch(self):
        self.set_caps(8)
        p = self.batch(["one", "two", "three", "four"])
        self.barrier = threading.Barrier(2)
        with patch.object(cloud.quota, "room_cap", return_value=(2, 8)):
            result = self.launch_batch(p)
        self.assertEqual(len(self.calls), 4)
        self.assertTrue(all(not j.get("error") for j in result["jobs"]), result)

    def test_unknown_turn_reserves_its_slot_until_confirmed(self):
        self.set_caps(2)
        self.failure = "lost"
        p, q, later = self.plan(), self.plan(), self.plan()
        self.start(p)
        self.start(q)
        self.start(later, code=2)
        runtime = cloud.load_config().runtime("codex")
        self.assertEqual(accounts.busy_slots(runtime, runtime.primary_account()), 2)
        blocked, _, _ = accounts.acquire(runtime, pinned="primary", model=cloud.MODEL)
        self.assertIsNone(blocked)
        self.assertEqual(len(self.calls), 2)
        self.collect(p, self.evidence(p))
        self.failure = None
        self.start(later)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(self.cli("pending")["pending"]), 2)

    def test_same_codex_home_and_alias_stop_single_and_batch_before_launch(self):
        with (self.home / "config.toml").open("a", encoding="utf-8") as file:
            file.write('primary_aliases = ["again"]\n')
        p = self.plan()
        b = self.batch(["one", "two"], account="again")
        with patch.dict(os.environ, CODEX_HOME=str(self.codex), CODEX_THREAD_ID="fixture"), \
                patch.object(cloud, "chatgpt_id", side_effect=AssertionError), \
                patch.object(cloud.limits, "admit", side_effect=AssertionError):
            for message in (self.start(p, code=2), self.launch_batch(b, code=2)):
                self.assertIn("codex exec --cloud", message)
                self.assertNotIn("spawn_agent", message)
            self.assertEqual(self.cli("pending")["pending"], [])
            denial = self.cli("start", p["job"], "--confirm", p["confirm"], "--approval",
                              "Owner approves Cloud sample", code=2)
            self.assertIn("codex exec --cloud", denial)
        self.assertFalse(self.calls)

    def test_distinct_homes_need_verified_different_users(self):
        p = self.plan()
        with patch.dict(os.environ, CODEX_SESSION_ID="fixture"):
            for ids in (["same", "same"], [None, "other"], ["one", None]):
                with patch.object(cloud, "chatgpt_id", side_effect=ids):
                    self.assertIn("codex exec --cloud", self.start(p, code=2))
            self.assertFalse(self.calls)
            with patch.object(cloud, "chatgpt_id", side_effect=["caller", "other"]):
                self.start(p)
            with patch.object(cloud, "chatgpt_id", side_effect=AssertionError):
                self.assertEqual(self.collect(p, self.evidence(p))["state"], "review")

    def test_claude_to_codex_on_primary_skips_self_check(self):
        with patch.dict(os.environ, CLAUDECODE="1", CODEX_HOME=str(self.codex)), \
                patch.object(cloud, "chatgpt_id", side_effect=AssertionError):
            self.start(self.plan())
        self.assertEqual(len(self.calls), 1)

    def test_secondary_explicit_subscription_with_distinct_identity(self):
        self.expected_home = self.root / "other"
        self.expected_home.mkdir()
        with (self.home / "config.toml").open("a", encoding="utf-8") as file:
            file.write(f'\n[[codex.accounts]]\nname = "other"\nhome = {json.dumps(str(self.expected_home))}\n')
        b = self.batch(["one", "two"], account="other")
        with patch.dict(os.environ, CODEX_THREAD_ID="fixture", CODEX_HOME=str(self.codex)):
            with patch.object(cloud, "chatgpt_id", side_effect=["x", "x"]):
                self.assertIn("own Codex account", self.launch_batch(b, code=2))
            with patch.object(cloud, "chatgpt_id", side_effect=["x", "y"]) as probe:
                result = self.launch_batch(b)
                self.assertTrue(all(not job.get("error") for job in result["jobs"]), result)
                self.assertEqual(probe.call_count, 2)
        self.assertEqual(len(self.calls), 2)
        self.assertIn("cli_auth_credentials_store=file", self.calls[0])

    def test_native_receipt_import_never_dispatches(self):
        p = self.plan()
        folder, old, _ = cloud.load(p["job"])
        old.pop("workspace")
        (folder / "plan.json").write_text(json.dumps(old))
        p = cloud.preview(old)
        self.start(p, code=2)
        receipt = self.evidence(p)
        with patch.dict(os.environ, CODEX_THREAD_ID="active", CODEX_HOME=str(self.codex)), \
                patch.object(cloud, "pinned_binary", side_effect=AssertionError):
            direct = ["--approval", "Approved Cloud dispatch", "--confirm", p["confirm"]]
            self.collect(p, receipt, "--native-thread", str(uuid.uuid4()), *direct, code=2)
            self.collect(p, receipt, "--native-thread", self.thread, code=2)
            ok = self.collect(p, receipt, "--native-thread", self.thread, *direct)
            self.assertEqual(ok["state"], "review")
            self.collect(p, receipt, "--native-thread", self.thread, *direct, code=2)
        self.assertFalse(self.calls)

    def test_identity_read_uses_public_user_id_without_refresh(self):
        from unittest.mock import Mock

        class Sink(io.BytesIO):
            def close(self):
                pass

        for identity in ("one", None):
            process = Mock()
            process.stdin = Sink()
            data = {"account": {"type": "chatgpt", "email": "same@example.invalid"}, "userId": identity}
            process.stdout = io.BytesIO((json.dumps({"id": 1, "result": {"ready": True}}) + "\n"
                                         + json.dumps({"id": 2, "result": data}) + "\n").encode())
            with patch.object(subprocess, "Popen", return_value=process):
                self.assertEqual(cloud.chatgpt_id("fake", {}, []), identity)
            requests = [json.loads(v) for v in process.stdin.getvalue().splitlines()]
            self.assertEqual([x["method"] for x in requests], ["initialize", "initialized", "account/read"])
            self.assertEqual(requests[-1]["params"], {"refreshToken": False})

    def test_owner_restrictions(self):
        p = self.plan()
        with patch.dict(os.environ, CODEX_HOME=str(self.codex), CODEX_THREAD_ID="fixture"):
            self.assertIn("own Codex account", self.start(p, code=2))
        with patch.dict(os.environ, CLI_SUBAGENTS_DEPTH="1"):
            self.assertIn("local manager", self.start(p, code=2))
        with patch.object(cloud.limits, "acquire_execution_slots", return_value=None):
            self.assertIn("slot", self.start(p, code=2))
        self.failure = "auth"
        self.assertIn("ChatGPT", self.start(p, code=2))
        self.assertFalse(self.calls)
        self.assertIn("unverified", self.cli("start", p["job"], "--confirm", p["confirm"],
                                            "--approval", "Approved Cloud sample", code=2))

    def test_reject_unsafe_request(self):
        for task in ("read ~/private", "use ghp_" + "1" * 25, "look in C:\\something"):
            self.cli("prepare", "--env", "asenvcfg_base", "--account", "primary",
                     "--repo", "none", "--task", task, code=2)
        for path in ("../escape", "/abs", "C:/foo", ".git/config", ".env", "CON.txt", "a\\b", "AGENTS.md"):
            self.assertFalse(cloud_patch.safe_path(path))
        self.cli("prepare", "--env", "asenvcfg_base", "--repo", "none", "--account", "primary",
                 "--task", "test", "--cwd", str(self.project), code=2)

    def test_reconcile_after_lost_client_or_interrupt(self):
        for failure in ("lost", "timeout", "cancel"):
            self.failure = failure
            p = self.plan()
            self.assertEqual(self.start(p)["state"], "unresolved")
            r = self.evidence(p)
            r["turns"][0]["status"] = "inProgress"
            self.collect(p, r, "--discard", "test", code=2)
            r["turns"][0]["status"] = "interrupted" if failure == "cancel" else "completed"
            if failure == "cancel":
                self.collect(p, r, code=2)
                self.assertEqual(self.collect(p, r, "--discard", "stopped")["state"], "discarded")
            else:
                self.assertEqual(self.collect(p, r)["state"], "review")
        self.assertEqual(len(self.calls), 3)

    def test_stale_plan_and_rejected_evidence(self):
        plan = self.plan()
        with patch.object(cloud.time, "time", return_value=plan["created"] + 86401):
            self.assertIn("Expired", self.start(plan, code=2))
        self.start(plan)
        receipt = self.evidence(plan)
        receipt["turns"][0]["items"].append({"type": "mcpToolCall"})
        self.collect(plan, receipt, code=2)
        receipt["turns"][0]["status"] = "failed"
        self.collect(plan, receipt, code=2)
        self.collect(plan, receipt, "--discard", "failed")
        self.assertFalse((cloud.job_dir(plan["job"]) / "result.md").exists())

    def test_empty_thread_requires_explicit_discard_and_matching_id(self):
        self.failure = "lost"
        p = self.plan()
        self.start(p)
        r = self.evidence(p)
        r["turns"] = []
        self.collect(p, r, code=2)
        r["thread"]["id"] = str(uuid.uuid4())
        self.collect(p, r, "--discard", "empty", code=2)
        r["thread"]["id"] = self.thread
        r["thread"]["status"]["type"] = "active"
        self.collect(p, r, "--discard", "empty", code=2)
        r["thread"]["status"]["type"] = "idle"
        self.assertEqual(self.collect(p, r, "--discard", "empty")["state"], "discarded")
        self.assertFalse((cloud.job_dir(p["job"]) / "result.md").exists())

    def test_limit_no_rotation(self):
        self.failure = "quota"
        self.assertEqual(self.start(self.plan())["state"], "refused")
        self.assertEqual(len(self.calls), 1)
        self.assertIn("cooldown_until", accounts.load_usage("codex")["primary"])

    def test_unverified_fails_closed(self):
        p = self.plan()
        self.start(p)
        for field, value in (("id", str(uuid.uuid4())), ("hostId", "local"), ("reasoningEffort", None),
                             ("reasoningEffort", "medium"), ("model", "wrong"), ("status", {"type": "active"})):
            r = self.evidence(p)
            r["thread"][field] = value
            self.collect(p, r, code=2)
        r = self.evidence(p)
        r["turns"][0]["items"][0]["content"][0]["text"] = "wrong"
        self.collect(p, r, code=2)
        r = self.evidence(p)
        r["turns"][0]["items"].pop()
        self.collect(p, r, code=2)
        r = self.evidence(p)
        r["page"]["hasMore"] = True
        self.collect(p, r, code=2)
        folder = cloud.job_dir(p["job"])
        self.assertFalse((folder / "result.md").exists())
        self.assertEqual(read_json(folder / "status.json")["state"], "unresolved")

    def test_edit_return_uses_isolated_index_and_no_working_tree_writes(self):
        def git(*args, data=None):
            return cloud_patch.git(self.project, *args, data=data)
        git("init", "-q", "--object-format=sha1")
        git("remote", "add", "origin", "https://github.com/example/sample")
        label = self.project / "label.txt"
        label.write_bytes(b"old\n")
        git("add", "label.txt")
        tree = git("write-tree").decode().strip()
        commit = git("-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                     "commit-tree", tree, "-m", "fixture").decode().strip()
        git("update-ref", "HEAD", commit)
        git("update-ref", "refs/remotes/origin/main", commit)
        p = self.cli("prepare", "--env", self.saved_checkout(), "--repo", "example/sample", "--account",
                     "primary", "--task", "Update the sample", "--cwd", str(self.project), "--path", "label.txt",
                     "--path", "blob.bin")
        self.start(p)
        self.assertEqual(self.sent, p["outgoing"])
        label.write_bytes(b"new\n")
        blob = self.project / "blob.bin"
        blob.write_bytes(b"\0" + os.urandom(1100000))
        git("add", ".")
        new = git("write-tree").decode().strip()
        data = git("diff", "--cached", "--binary", "--full-index", commit)
        git("read-tree", commit)
        label.write_bytes(b"user edits\n")
        blob.unlink()
        packed = gzip.compress(data, mtime=0)
        self.assertGreater(len(packed), 1024 * 1024)
        header = f"CSA2 {commit} {new} {len(data)} {sha256(data).hexdigest()} {len(packed)}"
        chunks = [f"CSA2-{i // 6144} " + base64.b64encode(packed[i:i+6144]).decode() for i in range(0, len(packed), 6144)]
        outputs = [f"CSA0 {p['job']} {commit}", header, *chunks]
        for broken in (outputs[:-1], outputs + chunks, outputs[:2] + chunks[::-1], outputs[1:],
                       [outputs[0], header.replace(new, tree), *chunks], outputs[:-1] + [outputs[-1][:-1] + "!"]):
            self.collect(p, self.evidence(p, broken), code=2)
        with self.assertRaisesRegex(ValueError, "outside"):
            cloud_patch.verify(self.project, commit, ["label.txt"], data, new, self.root)
        r = self.evidence(p, outputs)
        r["turns"][0]["items"][2]["output"]["truncated"] = True
        self.collect(p, r, code=2)
        original = self.root / "sample.patch"
        original.write_bytes(data[:-1])
        self.collect(p, self.evidence(p, outputs[:2]), "--patch", str(original), code=2)
        original.write_bytes(data)
        self.assertEqual(cloud_patch.decode([header], commit, patch_file=original), (data, new))
        ok = self.collect(p, self.evidence(p, outputs))
        self.assertEqual(ok["state"], "review")
        self.assertEqual(label.read_bytes(), b"user edits\n")
        self.assertFalse(blob.exists())
        self.assertEqual(git("write-tree").decode().strip(), tree)
        self.assertEqual(git("rev-parse", "HEAD").decode().strip(), commit)
        self.assertTrue((Path(ok["folder"]) / "review.patch").is_file())


    def saved_checkout(self):
        env = "asenvcfg_" + "1" * 32
        row = dict(environmentConfigId=env, status="ready", runnable=True,
                   repositories=[dict(repositoryId="github-42")])
        self.catalog(env, environments=[row], github=dict(full_name="example/sample", id=42))
        return env

    def catalog(self, env="asenvcfg_base", **kw):
        self.workspace = getattr(self, "workspace", str(uuid.uuid4()))
        row = dict(environmentConfigId=env, status="ready", runnable=True, repositories=[])
        self.snapshot = self.root / "desktop.json"
        data = dict(accountId=self.workspace, capturedAt=time.time(), environments=[row], nextCursor=None)
        self.snapshot.write_text(json.dumps({**data, **kw}), encoding="utf-8")
        return str(self.snapshot)

    def test_workspace_selection_and_runnable_status(self):
        default = "asenvcfg_base"
        path = self.catalog()
        row = read_json(self.snapshot)["environments"][0]
        self.catalog(environments=[row, row])
        self.assertEqual(cloud_checkout.catalog_workspace(default, path), self.workspace)
        for kw in [dict(nextCursor="more"), dict(capturedAt=0), dict(environments=[]),
                   dict(environments=[dict(row, runnable=False)]),
                   dict(environments=[row, dict(row, status="draft")]),
                   dict(environments=[dict(row, repositories=["other"])])]:
            self.catalog(**kw)
            with self.assertRaises(ValueError):
                cloud_checkout.catalog_workspace(default, path)
        saved = self.workspace + "~asenvcfg_" + "a" * 32
        self.catalog(saved)
        for wrong in [saved[:-1], saved + "~x", "~" + saved, saved.upper(), saved[1:],
                      saved.replace(self.workspace, str(uuid.uuid4())), saved.split("~")[1]]:
            with self.assertRaises(ValueError):
                cloud_checkout.catalog_workspace(wrong, path)
        row = read_json(self.snapshot)["environments"][0]
        self.catalog(saved, environments=[row, row])
        with self.assertRaises(ValueError):
            cloud_checkout.catalog_workspace(saved, path)
        self.catalog(saved)
        args = ["prepare", "--env", saved, "--repo", "none", "--task", "Report"]
        self.cli(*args, code=2, catalog=False)
        p = self.cli(*args, "--catalog", path)
        self.assertEqual(p["env"], saved)
        with patch.object(cloud, "pinned_binary", return_value="pinned-client"), \
                patch.object(cloud.subprocess, "run", side_effect=self.run_fake), \
                patch.object(cloud, "workspace_id", side_effect=[str(uuid.uuid4()), self.workspace]):
            start = ["start", p["job"], "--confirm", p["confirm"], "--approval", "Approved Cloud report",
                     "--catalog", path]
            self.assertIn("workspace", self.cli(*start, code=2))
            self.assertFalse(self.calls)
            self.cli(*start, code=3)
            self.assertIn(saved, self.calls[0])

    def reserve(self, p, *, confirm=None, code=0, tip=None):
        with patch.dict(os.environ, CODEX_THREAD_ID="fixture", CODEX_HOME=str(self.codex)), \
                patch.object(cloud, "pinned_binary", return_value="pinned-client"), \
                patch.object(cloud, "chatgpt_id", return_value=self.workspace), \
                patch.object(cloud_checkout, "published_tip", return_value=tip or p["base"]), \
                patch.object(cloud.subprocess, "run", side_effect=self.run_fake):
            result = self.cli("reserve", p["job"], "--confirm", confirm or p["confirm"],
                              "--approval", "Approved this Cloud scope", "--catalog", str(self.snapshot), code=code)
            self.assertFalse(self.calls)
            return result

    def test_panel_reads_native_reservation_and_review_without_dispatch(self):
        from cli_subagents.peek import job_feed

        def rows():
            return job_feed(None, include_remote=True, include_finished=True, session_id="fixture")["jobs"]

        plan = self.plan()
        self.assertEqual(rows(), [])
        outgoing = self.reserve(plan)["outgoing"]
        self.assertEqual(plan["outgoing"], outgoing)
        reserved, = rows()
        self.assertEqual((reserved["state"], reserved["backend"], reserved["read_only"]), ("waiting", "cloud", True))
        self.assertEqual(self.collect(plan, self.evidence(plan))["state"], "review")
        reviewed, = rows()
        self.assertEqual((reviewed["state"], reviewed["worker_model"]), ("done", cloud.MODEL))
        self.assertFalse(self.calls)

    def test_public_research_scoped_evidence_and_reservation(self):
        args = ["prepare", "--env", "asenvcfg_base", "--repo", "none", "--task", "Find public documentation",
                "--public-research", "--catalog", self.catalog()]
        p = self.cli(*args)
        self.cli(*args, "--path", "file", code=2)
        self.assertEqual(self.cli("show", p["job"], "--confirm", p["confirm"]), p)
        self.cli("show", p["job"], "--confirm", "other", code=2)
        self.assertEqual(self.reserve(p)["outgoing"], p["outgoing"])
        self.reserve(p, code=2)
        r = self.evidence(p)
        item = dict(type="mcpToolCall", server="codex_apps", tool="search_service.web_run", status="completed",
                    arguments=dict(system2_search_query=[dict(q="public manual")], n_tokens=300,
                                   open=[dict(ref_id="https://example.org/doc"), dict(ref_id="turn1reddit2")],
                                   find=[dict(ref_id="turn2view1", pattern="test")],
                                   click=[dict(ref_id="turn2view1", id=2)]))
        items = r["turns"][0]["items"]
        items.insert(1, item)
        for change in [dict(server="elsewhere"), dict(tool="unknown"), dict(type="modelRerouted"),
                       dict(type="collabAgentToolCall"), dict(status="failed"), dict(truncated=True),
                       dict(type="commandExecution"), dict(type="fileChange"), dict(type="unknown"),
                       dict(arguments=dict(open=[dict(ref_id="https://127.0.0.1/")])),
                       dict(arguments=dict(open=[dict(ref_id="https://user@example.com/")])),
                       dict(arguments=dict(open=[dict(ref_id="file:///private")])),
                       dict(arguments=dict(system2_search_query=[dict(q="q", extra=1)])),
                       dict(arguments=dict(system2_search_query=[dict(q="token=secret")])),
                       dict(arguments=dict(open=[], mystery=[]))]:
            items[1] = dict(item, **change)
            self.collect(p, r, code=2)
        items[1] = item
        r["thread"]["reasoningEffort"] = None
        self.assertIn("High unverified", self.collect(p, r, code=2))
        r["thread"]["reasoningEffort"] = "high"
        self.assertEqual(self.collect(p, r)["state"], "review")

    def test_audit_does_not_promote_legacy_search_or_retry(self):
        p = self.plan()
        self.start(p)
        r = self.evidence(p)
        r["turns"][0]["items"].insert(1, dict(type="mcpToolCall", server="codex_apps",
            tool="search_service.web_run", status="completed", arguments=dict(system2_search_query=[dict(q="test")])))
        self.assertIn("MCP", self.collect(p, r, code=2))
        before = cloud.load(p["job"])[2]
        result = self.cli("audit-search", p["job"], "--receipt", str(self.receipt))
        self.assertEqual(result["search_evidence"], "compatible")
        self.assertEqual(before, cloud.load(p["job"])[2])
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((cloud.job_dir(p["job"]) / "result.md").exists())

    def test_native_batch_accounts_for_slots_without_starting_clients(self):
        self.set_caps(2)
        path = self.root / "list.json"
        path.write_text(json.dumps(dict(env="asenvcfg_base", repo="none", public_research=True,
                                        tasks=["one", "two", "three"])))
        b = self.cli("batch", str(path), "--catalog", self.catalog())
        first, second, third = b["jobs"]
        self.reserve(first, code=2)
        for p in (first, second):
            self.reserve(p, confirm=b["batch"])
        self.reserve(third, confirm=b["batch"], code=2)
        r = self.evidence(first)
        self.collect(first, r, "--discard", "No search performed")
        self.reserve(third, confirm=b["batch"])
        self.assertEqual(len(self.cli("pending")["pending"]), 2)

    def branch_plan(self):
        def git(*args):
            return cloud_patch.git(self.project, *args).decode().strip()
        git("init", "-q", "--object-format=sha1", "-b", "dev/test")
        git("remote", "add", "origin", "https://github.com/example/sample")
        (self.project / "src").mkdir()
        (self.project / "AGENTS.md").write_bytes(b"Read the scoped rules.\n")
        (self.project / "src/AGENTS.override.md").write_bytes(b"Use local tests.\n")
        (self.project / "src/data").write_bytes(b"old\n")
        git("add", ".")
        commit = git("-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                     "commit-tree", git("write-tree"), "-m", "fixture")
        git("update-ref", "HEAD", commit)
        git("update-ref", "refs/remotes/origin/dev/test", commit)
        args = ["prepare", "--env", "asenvcfg_base", "--repo", "example/sample", "--task", "Edit sample",
                "--cwd", str(self.project), "--path", "src/data", "--catalog", self.catalog()]
        for branch in ["main", "-x", "a;echo", "a..b", "dev/test'"]:
            self.cli(*args, "--branch=" + branch, code=2)
        return self.cli(*args, "--branch", "dev/test")

    def test_branch_pilot_then_verified_patch(self):
        p = self.branch_plan()
        self.assertEqual(sorted(p["rules"]), ["AGENTS.md", "src/AGENTS.override.md"])
        self.assertNotIn(str(self.project), p["outgoing"])
        self.assertIn("Stale", self.reserve(p, tip="b"*40, code=2))
        (self.project / "extra").write_bytes(b"private")
        self.reserve(p, code=2)
        (self.project / "extra").unlink()
        self.reserve(p)
        r = self.evidence(p, [cloud_checkout.marker(p)])
        turn = r["turns"][0]
        command = turn["items"][1]
        command["command"] = "/bin/bash -lc " + shlex.quote(cloud_checkout.script(p))
        r["thread"]["status"]["type"] = "active"
        turn["status"] = "inProgress"
        turn["items"].pop()

        def pilot(code):
            self.receipt.write_text(json.dumps(r))
            return self.cli("pilot", p["job"], "--receipt", str(self.receipt), code=code)
        turn["items"].remove(command)
        pilot(2)
        turn["items"].append(command)
        for obj, key, wrong in [(r["page"], "nextCursor", "more"), (turn, "nextItemCursor", "more"), (command, "exitCode", 1),
                                (command["output"], "truncated", True), (command["output"], "text", "CSA0 wrong"),
                                (command, "command", "echo forged"), (r["thread"], "reasoningEffort", None)]:
            old = obj.get(key)
            obj[key] = wrong
            pilot(2)
            obj[key] = old
        for key in ["environmentConfigId", "accountId"]:
            r["thread"][key] = "unrelated"
            pilot(2)
            del r["thread"][key]
        turn["items"].insert(1, dict(type="fileChange"))
        pilot(2)
        turn["items"].pop(1)
        self.assertEqual(pilot(0)["thread_id"], self.thread)
        events = cloud.job_dir(p["job"]) / "events.jsonl"
        events.write_text(json.dumps(dict(type="thread.started", thread_id=str(uuid.uuid4()))))
        pilot(2)
        events.unlink()
        r["thread"]["id"] = str(uuid.uuid4())
        pilot(2)
        r["thread"]["id"] = self.thread
        self.collect(p, r, code=2)
        r["thread"]["status"]["type"] = "idle"
        turn["status"] = "completed"
        self.collect(p, dict(r, turns=[]), "--discard", "stale", code=2)
        file = self.project / "src/data"
        file.write_bytes(b"changed\n")
        cloud_patch.git(self.project, "add", "src/data")
        tree = cloud_patch.git(self.project, "write-tree").decode().strip()
        diff = cloud_patch.git(self.project, "diff", "--cached", "--binary", "--full-index", p["base"])
        cloud_patch.git(self.project, "read-tree", p["base"])
        file.write_bytes(b"old\n")
        packed = gzip.compress(diff)
        header = f"CSA2 {p['base']} {tree} {len(diff)} {sha256(diff).hexdigest()} {len(packed)}"
        turn["items"].extend(self.evidence(p, [header, "CSA2-0 " + base64.b64encode(packed).decode()])
                             ["turns"][0]["items"][1:])
        # A partial page must leave the original reservation available for a fresh read.
        turn["items"][1] = {"type": "commandExecution", "truncated": True}
        self.assertIn("Incomplete action evidence", self.collect(p, r, code=2))
        turn["items"][1] = command
        r["thread"]["reasoningEffort"] = None
        self.assertIn("High unverified", self.collect(p, r, code=2))
        self.assertFalse((cloud.job_dir(p["job"]) / "review.patch").exists())
        r["thread"]["reasoningEffort"] = "high"
        ok = self.collect(p, r)
        self.assertEqual(ok["state"], "review")
        self.assertEqual(file.read_bytes(), b"old\n")

    def test_denied_checkout_cannot_verify_even_with_high_effort(self):
        plan = self.branch_plan()
        self.reserve(plan)
        receipt = self.evidence(plan, ["Command denied by sandbox"])
        command = receipt["turns"][0]["items"][1]
        command.update(command=cloud_checkout.script(plan), exitCode=128, status="failed")
        self.assertIn("Checkout unverified", self.collect(plan, receipt, code=2))
        folder = cloud.job_dir(plan["job"])
        self.assertEqual(read_json(folder / "status.json")["state"], "unresolved")
        self.assertFalse((folder / "review.patch").exists())
        self.assertFalse((folder / "result.md").exists())
        self.assertEqual(self.calls, [])

    def test_actual_single_branch_checkout_script(self):
        if not shell():
            self.skipTest("requires a POSIX shell")
        p = self.branch_plan()
        script = cloud_checkout.script(p).replace("dest=/tmp/", "dest=./")
        self.assertIn(cloud_checkout.script(p), p["outgoing"])
        url = "https://github.com/example/sample.git"
        # A local repository substitutes for GitHub. All network protocols are disabled.
        env = dict(os.environ, GIT_ALLOW_PROTOCOL="file", REWRITE="url." + self.project.as_uri() + ".insteadOf=" + url)
        # Match the Linux worker. Windows checkout conversion changes the raw instruction blob.
        script = script.replace("git clone ", 'git -c "$REWRITE" -c core.autocrlf=false clone ')
        for i, bad in enumerate([p["tree"], p["base"], p["rules"]["AGENTS.md"], None]):
            folder = self.root / str(i)
            folder.mkdir()
            check = script.replace(bad, "b" * 40) if bad else script
            result = subprocess.run([shell(), "-c", check], cwd=folder, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, not bad, result.stderr)
            self.assertEqual(result.stdout.strip(), "" if bad else cloud_checkout.marker(p))

    def test_require_scope_for_all_environments(self):
        for bad in ["asenvcfg_bad-", "asenvcfg_" + "a" * 31, "asenvcfg_a", "asenvcfg_" + "a" * 33]:
            with self.assertRaises(ValueError):
                cloud_checkout.environment_id(bad)
        self.cli("prepare", "--env", "asenvcfg_base", "--repo", "none", "--task", "Check", catalog=False, code=2)
        env = self.saved_checkout()
        for repo in ["none", "example/other"]:
            with self.assertRaises(ValueError):
                cloud_checkout.catalog_workspace(env, self.snapshot, repo)
        data = read_json(self.snapshot)
        data["environments"][0]["repositories"].append(dict(repositoryId="github-43"))
        self.snapshot.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            cloud_checkout.catalog_workspace(env, self.snapshot, "example/sample")
        self.assertFalse(cloud_patch.safe_path("src/AGENTS.override.md"))

    def test_empty_native_thread_needs_unambiguous_original_events(self):
        p = self.plan()
        result = self.reserve(p)
        r = self.evidence(p)
        r["turns"] = []
        events = Path(result["events_file"])
        for ids in [[], [str(uuid.uuid4())], [self.thread, self.thread], [self.thread]]:
            events.write_bytes(b"".join(json.dumps(dict(type="thread.started", thread_id=i)).encode() + b"\n"
                                        for i in ids))
            ok = self.collect(p, r, "--discard", "empty", code=0 if ids == [self.thread] else 2)
        self.assertEqual(ok["state"], "discarded")
        self.assertFalse(ok["remote_pending"])

    def test_explicit_report_change_and_missing_research(self):
        p = self.plan()
        self.start(p)
        r = self.evidence(p)
        r["turns"][0]["items"].insert(1, dict(type="fileChange"))
        self.assertIn("report-only", self.collect(p, r, code=2))
        self.assertIn("Missing public search", self.cli("audit-search", p["job"], "--receipt", str(self.receipt), code=2))

    def test_published_tip_diagnostics(self):
        def read(code, stdout=b""):
            response = subprocess.CompletedProcess([], code, stdout=stdout)
            with patch.object(cloud_checkout, "git", return_value=b"https://github.com/example/sample.git"), \
                    patch.object(subprocess, "run", return_value=response):
                return cloud_checkout.published_tip(self.project, "example/sample", "dev/test")
        for code, reason in [(2, "Unpublished"), (128, "existing access"), (0, "Ambiguous")]:
            with self.assertRaisesRegex(ValueError, reason):
                read(code)
        self.assertEqual(read(0, b"a" * 40 + b"\trefs/heads/dev/test\n"), "a" * 40)

    def test_identity_probe_retries_only_directory_cleanup(self):
        from cli_subagents import cloud_identity

        with patch.object(cloud_identity.tempfile, "TemporaryDirectory") as make, \
                patch.object(cloud_identity.time, "sleep"):
            temp = make.return_value
            temp.cleanup.side_effect = [PermissionError(), None]
            with cloud_identity.probe_dir(None) as folder:
                self.assertEqual(folder, temp.name)
            make.assert_called_once()
            self.assertEqual(temp.cleanup.call_count, 2)
            temp.cleanup.side_effect = PermissionError()
            with self.assertRaises(PermissionError), cloud_identity.probe_dir(None):
                pass
