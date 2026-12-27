"""Cloud tests use only a fake CLI, fake desktop receipts and disposable local Git objects."""

import base64
from contextlib import redirect_stdout, redirect_stderr
from hashlib import sha256
import gzip
import io
import threading
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch
import uuid

from helpers import TempHome
from cli_subagents import cli, cloud, cloud_patch, jobs, accounts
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

    def cli(self, *args, code=0):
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
                               repo="example/sample", env="asenvcfg_fake", cwd=str(self.project), code=2)
            self.assertIn("same file", error)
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
        p = self.cli("prepare", "--env", "asenvcfg_sample", "--repo", "example/sample", "--account",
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
