"""Offline endpoint controls with synthetic identities, temporary homes and no SSH service."""

import base64
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import time
from unittest.mock import patch
import uuid

from helpers import TempHome
from cli_subagents import cli, cloud, codespace as remote, codespace_host as host, tools
from cli_subagents.fsutil import read_json, write_json


class Manager(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        self.codex = self.root / "profile"
        self.codex.mkdir()
        with (self.home / "config.toml").open("a", encoding="utf-8") as file:
            file.write(f'\n[codex]\nprimary = {json.dumps(str(self.codex))}\ninclude_primary = true\n'
                       'primary_max_jobs = 2\nmax_jobs = 2\n')
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID="manager", CODEX_HOME=str(self.codex)))
        self.host = dict(name="test-box", id=5, owner=7, repository=8, private=False, machine="linux", environment="unique")
        self.base = "a" * 40
        self.pin = dict(tree="b" * 40, rules={}, branch="feature")
        self.vm = self.enterContext(patch.object(remote, "machine", return_value=self.host))
        self.enterContext(patch.object(remote.cloud_patch, "repo_base", return_value=self.base))
        self.enterContext(patch.object(remote.cloud_checkout, "branch_pin", return_value=self.pin))
        self.tip = self.enterContext(patch.object(remote.cloud_checkout, "published_tip", return_value=self.base))
        self.enterContext(patch.object(remote, "login", return_value="identity"))
        self.enterContext(patch.object(remote, "find_program", return_value="/tools/gh"))
        self.transport = self.enterContext(patch.object(remote, "gh", side_effect=AssertionError))
        self.request = self.enterContext(patch.object(remote, "request", return_value={"state": "ready"}))

    def call(self, *args, code=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            rc = cli.main(list(args))
        self.assertEqual(rc, code, err.getvalue() + out.getvalue())
        return err.getvalue() if code == 2 else json.loads(out.getvalue())

    def plan(self, *extra, code=0, task="Read the example"):
        return self.call("remote", "prepare", "--repo", "example/project", "--cwd", str(self.project),
                         "--branch", "feature", "--codespace", "test-box", "--task", task, *extra, code=code)

    def launch(self, p, action="reserve", code=0, approval="Owner approves Codespaces test"):
        return self.call("remote", action, p["job"], "--confirm", p["confirm"], "--approval", approval, code=code)

    def report(self, plan):
        return dict(state="complete", job=plan["job"], confirm=plan["confirm"], thread=str(uuid.uuid4()),
                    model=cloud.MODEL, effort=cloud.EFFORT, sent=cloud.digest(plan["outgoing"].encode()),
                    identity="identity", base=self.base, tree=self.pin["tree"], answer="finished")

    def test_empty_endpoint_never_selects_another_backend(self):
        for key in ("--ssh-host", "--codespace"):
            self.call("remote", "prepare", "--repo", "example/project", "--cwd", str(self.project),
                      "--branch", "feature", key, "", "--task", "Check", code=2)
        self.vm.assert_not_called()
        self.transport.assert_not_called()

    def test_native_reserves_without_dispatch_then_collects_once(self):
        p = self.plan()
        staged = self.launch(p)
        self.assertIn("ForwardAgent=no", staged["native_argv"])
        self.assertEqual(staged["native_argv"][0], "/tools/gh")
        self.transport.assert_not_called()
        payload = self.request.call_args.args[3]
        self.assertNotIn("cwd", payload)
        self.assertNotIn("approval", payload)
        self.assertNotIn(str(self.root), json.dumps(payload))
        self.assertEqual(payload["outgoing"], p["outgoing"])
        self.launch(p, code=2)
        self.request.return_value = {"state": "pending"}
        self.assertTrue(self.call("remote", "collect", p["job"], code=3)["remote_pending"])
        self.request.side_effect = subprocess.TimeoutExpired("ssh", 30)
        self.call("remote", "collect", p["job"], code=2)
        self.launch(p, code=2)
        self.request.side_effect = None
        self.request.return_value = self.report(p)
        result = self.call("codespace", "collect", p["job"], "--wait", "20")
        self.assertEqual(result["state"], "review")
        self.assertFalse(result["remote_pending"])
        self.assertEqual((Path(result["folder"]) / "result.md").read_text(), "finished")
        self.call("remote", "collect", p["job"], code=2)
        self.assertEqual(self.request.call_count, 4)

    def test_panel_reads_reservation_without_exposing_owner_to_host(self):
        plan = self.plan()
        self.launch(plan)
        sent = self.request.call_args.args[3]
        self.assertNotIn("owner_session", sent)
        self.assertNotIn("session_id", sent)
        before = self.request.call_count
        row, = self.call("jobs", "--json", "--include-remote", "--session", "manager")["jobs"]
        self.assertEqual((row["state"], row["backend"], row["read_only"]), ("waiting", "codespace", True))
        self.assertEqual(self.request.call_count, before)
        self.transport.assert_not_called()

    def test_missing_or_changed_evidence_stays_pending(self):
        p = self.plan()
        self.launch(p)
        for key, value in [("model", "different"), ("effort", None), ("base", "c"*40), ("tree", ""),
                           ("sent", ""), ("identity", "another"), ("state", "unverified"),
                           ("answer", " "), ("patch", "unexpected"), ("thread", "bad")]:
            with self.subTest(key=key):
                self.request.return_value = dict(self.report(p), **{key: value})
                self.call("remote", "collect", p["job"], code=2)
                self.assertTrue(cloud.status_for(p["job"])["remote_pending"])
        self.request.return_value = dict(self.report(p), state="unverified")
        self.assertEqual(self.call("remote", "collect", p["job"], "--discard", "no evidence")["state"], "discarded")

    def test_machine_and_approval_and_tip_before_dispatch(self):
        p = self.plan()
        self.launch(p, approval="ok", code=2)
        self.launch(dict(p, confirm="bad"), code=2)
        self.launch(p, action="start", code=2)
        self.vm.return_value = dict(self.host, id=6)
        self.launch(p, code=2)
        self.vm.return_value = self.host
        self.tip.return_value = "c"*40
        self.launch(p, code=2)
        with patch.object(remote.time, "time", return_value=p["created"] + 86401):
            self.launch(p, code=2)
        self.request.assert_not_called()
        self.transport.assert_not_called()
        with patch.dict(os.environ, CLI_SUBAGENTS_DEPTH="1"):
            self.launch(p, code=2)
        self.plan("--path", "AGENTS.override.md", code=2)
        self.plan("--path", "../private", code=2)
        self.plan(task="read ~/keys", code=2)

    def test_quotas_conflicts_and_cancel(self):
        p = self.plan("--path", "sample")
        self.launch(p)
        self.launch(self.plan("--path", "SAMPLE"), code=2)
        self.launch(self.plan())
        third = self.plan()
        self.launch(third, code=2)
        self.request.return_value = {"state": "failed", "error": "Never launched"}
        self.assertEqual(self.call("remote", "cancel", p["job"], code=3)["state"], "failed")
        self.request.return_value = {"state": "ready"}
        self.launch(third)
        self.assertEqual(len(cloud.pending_jobs()), 2)

    def test_local_and_cloud_endpoints_refuse_remote_specs(self):
        for key in ("codespace", "ssh_host", "backend", "remote", "execution"):
            with self.assertRaisesRegex(tools.ToolError, "local"):
                tools.call("subagent_start", {key: "codespace", "prompt": "report"})
        p = self.plan()
        self.call("cloud", "start", p["job"], "--confirm", p["confirm"], "--approval", "Approved Cloud test", code=2)
        self.call("cloud", "collect", p["job"], "--receipt", str(self.root / "none"), code=2)
        self.request.assert_not_called()

    def test_cross_provider_can_start_but_never_retry_on_lost_ack(self):
        p = self.plan()
        with patch.object(cloud, "detect_host", return_value="claude"), patch.dict(os.environ, CODEX_SESSION_ID=""):
            self.transport.side_effect = subprocess.TimeoutExpired("ssh", 60)
            self.launch(p, action="start", code=2)
            self.assertTrue(cloud.status_for(p["job"])["remote_pending"])
            self.launch(p, action="start", code=2)
            self.transport.assert_called_once()

    def test_private_transfer_needs_specific_approval(self):
        self.vm.return_value = dict(self.host, private=True)
        p = self.plan("--allow-private")
        self.launch(p, code=2)
        self.launch(p, approval="Approve Codespaces for example/project-other only", code=2)
        self.launch(p, approval="Approve GitHub for example/project only", code=2)
        self.launch(p, approval="Approve Codespaces for example/project only")

    def test_configured_cap_cannot_override_existing_leases(self):
        write_json(self.home / "remote.json", {"max_jobs": 1})
        self.launch(self.plan())
        self.launch(self.plan(), code=2)
        self.request.assert_called_once()
        write_json(self.home / "remote.json", {"max_jobs": 20})
        self.launch(self.plan())
        self.launch(self.plan(), code=2)
        self.assertEqual(self.request.call_count, 2)

    def test_bad_cap_fails_closed(self):
        write_json(self.home / "remote.json", {"max_jobs": True})
        self.launch(self.plan(), code=2)
        self.request.assert_not_called()

    def test_wrong_local_login_and_rejected_sandbox(self):
        p = self.plan()
        with patch.object(remote, "login", side_effect=ValueError("Identity unavailable")):
            self.launch(p, code=2)
        self.request.assert_not_called()
        self.request.return_value = {"state":"failed"}
        self.launch(p, code=2)
        self.assertFalse(cloud.pending_jobs())

    def test_patch_checks_before_import(self):
        p = self.plan("--path", "file")
        self.launch(p)
        reply = dict(self.report(p), patch=base64.b64encode(b"diff").decode(), result_tree="c"*40,
                     patch_sha256="wrong")
        self.request.return_value = reply
        with patch.object(remote.cloud_patch, "verify", return_value=(b"clean", ["file"])) as verify:
            self.call("remote", "collect", p["job"], code=2)
            verify.assert_not_called()
            reply["patch_sha256"] = cloud.digest(b"diff")
            r = self.call("remote", "collect", p["job"])
            self.assertEqual((Path(r["folder"]) / "review.patch").read_bytes(), b"clean")
            self.assertEqual(r["patch_sha256"], cloud.digest(b"clean"))
            self.assertFalse((self.project / "file").exists())


class Transport(TempHome):
    def test_owner_repo_machine_state_and_scope(self):
        person = dict(id=7)
        project = dict(id=8, full_name="example/project", private=False)
        row = dict(name="box", id=2, environment_id="env", owner=person, billable_owner=person,
                   repository=project, state="Available", idle_timeout_minutes=15, machine=dict(name="linux"))
        for bad in [dict(owner={"id":1}),dict(billable_owner={"id":1}),dict(name="other"),dict(state="Shutdown"),
                    dict(idle_timeout_minutes=0),dict(repository=dict(project, private=True)),
                    dict(repository=dict(project, full_name="example/other"))]:
            with self.subTest(bad=bad), patch.object(remote, "gh", side_effect=[person, dict(row, **bad)]):
                with self.assertRaises(ValueError):
                    remote.machine("box", "example/project", False)
        with patch.object(remote, "gh", side_effect=[dict(total_count=1, codespaces=[row]), person, row]):
            self.assertEqual(remote.machine(None, "example/project", False)["id"], 2)
        with patch.object(remote, "gh", return_value=dict(total_count=2)):
            with self.assertRaises(ValueError):
                remote.machine(None, "example/project", False)

    def test_ssh_alias_and_protected_transport(self):
        for name in ("-o", "host;echo", "user@example.net", "../box"):
            with self.assertRaises(ValueError):
                remote.machine(name, "example/project", True, direct=True)
        with patch.object(remote, "gh", return_value=dict(full_name="example/project", id=9, private=False)):
            vm = remote.machine("build", "example/project", False, direct=True)
        exe, argv = remote.ssh(vm)
        self.assertEqual(exe, "ssh")
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("ForwardAgent=no", argv)
        with patch.object(remote, "gh", return_value=dict(job="other", confirm="wrong")) as call:
            with self.assertRaises(ValueError):
                remote.request(dict(job="job", host=vm), "collect", "approved")
            self.assertEqual(call.call_args.kwargs["program"], "ssh")

    def test_worker_environment_does_not_inherit_credentials(self):
        with patch.dict(os.environ, GH_TOKEN="example", SSH_AUTH_SOCK="sample", OPENAI_API_KEY="fixture"):
            env = host.environment(self.root)
        self.assertFalse(set(env) & {"GH_TOKEN", "SSH_AUTH_SOCK", "OPENAI_API_KEY"})
        self.assertEqual(env["HOME"], str(self.root / "home"))

    def test_cancel_before_launch_fences_late_start(self):
        job = "20260101-000000-aaaaaa"
        folder = self.root / "jobs" / job
        folder.mkdir(parents=True)
        write_json(folder / "plan", {"confirm":"digest"})
        with patch.object(host, "ROOT", self.root):
            reply = host.main(dict(job=job, op="cancel", confirm="digest"), "")
        self.assertEqual(reply["state"], "failed")
        self.assertTrue((folder / "claimed").is_dir())
        self.assertEqual(read_json(folder / "result"), reply)

    def test_effective_sandbox(self):
        repo = self.project
        entries = [dict(path=dict(type="path",path=str(p)),access="read") for p in
                   (host.PACKAGES, repo, repo/".git", repo/".agents", repo/".codex")]
        policy = dict(type="managed", network="restricted", file_system=dict(type="restricted",entries=entries))
        context = dict(cwd=str(repo), approval_policy="never",permission_profile=policy)
        host.check_policy(context, repo, False)
        for changed in [dict(policy,network="enabled"), dict(policy,type="unrestricted"),
                        dict(policy,file_system=dict(type="restricted",entries=entries[:-1]))]:
            with self.assertRaises(ValueError):
                host.check_policy(dict(context,permission_profile=changed), repo, False)
        with self.assertRaises(ValueError):
            host.check_policy(context,repo,True)
        entries[1]["access"]="write"
        host.check_policy(context,repo,True)
        entries[2]["access"]="write"
        with self.assertRaises(ValueError):
            host.check_policy(context,repo,True)

    def test_worker_session_binding(self):
        folder = self.root / "job"
        folder.mkdir()
        (folder / "answer").write_text("ok")
        thread = str(uuid.uuid4())
        logs = self.root / "sessions/2000/01/01"
        logs.mkdir(parents=True)
        path = logs / f"rollout-day-{thread}.jsonl"
        plan = dict(job="worker", outgoing="request", model="sample", effort="high", paths=[],
                    identity=host.sha(json.dumps(["worker","person","workspace"]).encode()))
        meta = dict(id=thread, model_provider="openai",creator_user_id="person",creator_account_id="workspace")
        ctx = dict(model="sample",effort="high")
        message = dict(role="user",content=[dict(text="request")])
        events = [dict(type="thread.started",thread_id=thread),dict(type="turn.started"),
                  dict(type="item.completed",item=dict(type="agent_message",phase="final_answer",text="ok")),
                  dict(type="turn.completed")]

        def run(user=message, identity=meta, context=ctx, items=events):
            (folder/"events").write_text("\n".join(map(json.dumps,items)))
            path.write_text("\n".join(json.dumps(dict(type=k,payload=v)) for k,v in [
                ("session_meta",identity),("turn_context",context),("response_item",user)]))
            with patch.object(host, "PROFILE", self.root), patch.object(host, "check_policy"):
                return host.evidence(folder,plan)
        self.assertEqual(run()["answer"], "ok")
        for change in (dict(context=dict(ctx,effort=None)),dict(context=dict(ctx,model="other")),
                       dict(identity=dict(meta,creator_account_id="other")),dict(items=events[:-1]),
                       dict(user=dict(role="user",content=[dict(text="other")])),
                       dict(items=events[:2]+[dict(type="item.started",item=dict(type="mcp_tool_call"))]+events[2:])):
            with self.assertRaises(ValueError):
                run(**change)

    def test_wire_contains_only_request_and_shipped_helper(self):
        job = "20260101-000000-aaaaaa"
        spec = dict(host=dict(name="box"), job=job, cwd="LOCAL-CHECKOUT",approval="OWNER-QUOTE")
        with patch.object(remote,"gh",return_value=dict(job=job, confirm="preview")) as call:
            remote.request(spec, "stage", "preview", {"outgoing":"sample"})
        wire = call.call_args.kwargs["data"]
        self.assertNotIn(b"LOCAL-CHECKOUT", wire)
        self.assertNotIn(b"OWNER-QUOTE", wire)
        self.assertNotIn(b"sample", str(call.call_args.args).encode())
        self.assertIn(b"sample",wire)

    def test_no_model_call_after_prelaunch_cancel(self):
        here=self.root/"stage"
        here.mkdir()
        plan=dict(job="one", identity="same",staged=time.time(),paths=[])
        (here/"cancel").touch()
        with patch.object(host,"identity",return_value="same"),patch.object(host,"check_sandbox"), \
                patch.object(host,"verify_checkout"),patch.object(subprocess,"Popen") as run:
            with self.assertRaisesRegex(ValueError,"Cancelled"):
                host.execute(here,plan)
            run.assert_not_called()

    def test_terminal_oversize_and_metadata_discard(self):
        job = "20260202-120000-bbbbbb"
        folder = self.root / "jobs" / job
        folder.mkdir(parents=True)
        write_json(folder / "plan", {"confirm":"digest"})
        req = dict(job=job,op="discard",confirm="digest")
        with patch.object(host,"ROOT",self.root):
            self.assertEqual(host.main(req, "")["state"], "pending")
            write_json(folder / "result", {"state":"complete","answer":"oversized fixture"})
            self.assertEqual(host.main(req, "")["state"], "unverified")
            with patch.object(host,"MAX_RECEIPT",8):
                out=host.main(dict(req,op="collect"), "")
                self.assertEqual(out["state"], "unverified")
                self.assertNotIn("answer",out)

    def test_patch_size_checked_before_encoding(self):
        def fake(repo,*args):
            if args[0]=="rev-parse":
                return b"base"
            if "--name-only" in args:
                return b"example\0"
            if "--binary" in args:
                (repo.parent/"return.patch").write_bytes(b"fixture")
        with patch.object(host,"git",side_effect=fake),patch.object(host,"MAX_PATCH",3):
            with self.assertRaisesRegex(ValueError,"transfer budget"):
                host.export(self.project,dict(base="base",paths=["example"]))
