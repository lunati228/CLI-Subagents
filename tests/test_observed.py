"""Panel visibility over disposable ledgers. No network, remote client or real provider."""

import json
import os
import subprocess
import sys
import time
from unittest.mock import patch

from prop import prop
from test_json_feeds import json_command
from test_watch_peek import JobFiles, folder_state

from cli_subagents import cloud, jobs, limits, observed, peek
from cli_subagents.fsutil import read_json, write_json


class ObservedTests(JobFiles):
    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.job = jobs.new_job_id()
        self.identifier = "bridge-" + self.job
        self.folder = self.home / "observed" / "bridge"
        self.path = self.folder / (self.job + ".json")
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID="manager"))

    def bridge(self, **fields):
        record = dict(schema=1, job_id=self.job, runtime="codex", model=cloud.MODEL, account="primary", access="read",
                      effort="high", started_at=self.now - 200, updated_at=self.now, state="running",
                      **observed.manager_identity())
        record.update(fields)
        observed.publish_bridge(record)

    def cli(self, *args, code=0):
        proc = subprocess.run([sys.executable, "-m", "cli_subagents", *args], env=dict(os.environ, PYTHONUTF8="1"),
                              capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(proc.returncode, code, proc.stderr)
        return json.loads(proc.stdout) if "--json" in args and not code else proc.stderr or proc.stdout

    def test_end_to_end_and_read_only(self):
        self.bridge(thread_id="0123456789ab", prompt="private task", title="private title", cwd="private checkout")
        self.assertNotIn("private", self.path.read_text())
        self.assertNotIn("remote_active", self.cli("jobs", "--json"))
        self.assertEqual(self.cli("jobs", "--json")["jobs"], [])
        before = folder_state(self.folder)
        data = self.cli("jobs", "--json", "--include-remote", "--session", "manager")
        row, = data["jobs"]
        self.assertEqual((row["job_id"], row["source_job_id"], row["backend"], row["state"]),
                         (self.identifier, self.job, "bridge", "running"))
        self.assertNotIn("thread_id", row)
        self.assertEqual(row["model_check"], "unverified")
        self.assertIs(row["read_only"], True)
        self.assertEqual(data["remote_active"], [dict(backend="bridge", runtime="codex", account="primary", count=1)])
        detail = self.cli("peek", self.identifier, "--json")
        self.assertTrue(detail["running"])
        self.assertEqual(detail["thread_id"], "0123456789ab")
        self.assertEqual(detail["tool_calls"], [])
        self.assertNotIn("private", json.dumps(detail))
        first = self.cli("peek", self.identifier, "--json", "--since", "0")
        self.assertEqual(first["items"], [dict(kind="notice", text=row["message"])])
        self.assertEqual(self.cli("peek", self.identifier, "--json", "--since", first["cursor"])["items"], [])
        self.assertIn("read-only", self.cli("peek", self.identifier))
        self.assertIn("requires --json", self.cli("jobs", "--include-remote", code=2))
        for action in ("cancel", "pause", "status"):
            self.cli(action, self.identifier, code=2)
        self.assertFalse(jobs.job_dir(self.identifier).exists())
        self.assertEqual(before, folder_state(self.folder))
        self.assertEqual(limits.count_active().records, [])

    def test_scope_and_local_jobs(self):
        local = self.make_job()
        self.finish(local)
        self.bridge()
        with patch.dict(os.environ, CLAUDE_CODE_HOST_SESSION_ID="stable", CLAUDE_CODE_SESSION_ID="host"):
            self.bridge(job_id=jobs.new_job_id(), runtime="claude", model="claude-opus-5-6", account="team")
        with patch.dict(os.environ, CODEX_THREAD_ID=""):
            self.bridge(job_id=jobs.new_job_id())
        self.assertEqual(len(peek.job_feed(None, include_finished=True, include_remote=True)["jobs"]), 4)
        for session in ("stable", "host"):
            row, = json_command("jobs", "--include-remote", "--session", session)["jobs"]
            self.assertEqual(row["runtime"], "claude")
        self.assertEqual(json_command("jobs", "--include-remote", "--session", "other")["jobs"], [])
        mine = json_command("jobs", "--include-remote", "--session", "manager", "--all")["jobs"]
        self.assertEqual({row["job_id"] for row in mine}, {local, self.identifier})
        self.assertEqual({row["backend"]: row["read_only"] for row in mine}, {"local": False, "bridge": True})
        with self.assertRaises(ValueError):
            self.bridge(session_id="forged")
        with patch.dict(os.environ, CLI_SUBAGENTS_JOB_ID=local):
            self.assertEqual(json_command("jobs", "--include-remote")["jobs"], [])
            with self.assertRaises(ValueError):
                peek.snapshot(self.identifier)
            with self.assertRaises(ValueError):
                self.bridge()

    def test_stale_is_unknown_until_a_fresh_update(self):
        self.bridge(state="queued", updated_at=self.now - 121)
        self.assertEqual(json_command("jobs", "--include-remote")["jobs"], [])
        data = json_command("jobs", "--include-remote", "--all")
        self.assertEqual(data["remote_active"], [])
        self.assertEqual(data["jobs"][0]["state"], "stale")
        self.assertIsNone(data["jobs"][0]["outcome"])
        self.bridge(updated_at=self.now - 20, thread_id="111111ffffff")
        self.bridge(updated_at=self.now - 50, state="queued")
        self.assertTrue(peek.snapshot(self.identifier)["running"])
        self.bridge(state="stale", updated_at=self.now - 10)
        self.assertFalse(peek.snapshot(self.identifier)["running"])
        self.bridge(state="done", worker_model=cloud.MODEL)
        self.bridge(state="running", updated_at=self.now + 1)
        data = peek.snapshot(self.identifier)
        self.assertEqual((data["state"], data["outcome"], data["model_check"]), ("done", "success", "match"))
        self.assertEqual(data["thread_id"], "111111ffffff")
        for changed in (dict(thread_id="222222ffffff"), dict(account="other"), dict(started_at=self.now - 99)):
            with self.assertRaises(ValueError):
                self.bridge(**changed)

    def test_source_history_cannot_hide_active_or_local_rows(self):
        local = self.make_job()
        self.finish(local)
        self.bridge(job_id="20000101-000000-aaaaaa")
        for n in range(23):
            self.bridge(job_id=f"20010101-000000-{n:06x}", state="failed")
        own = json_command("jobs", "--include-remote", "--all", "--limit", "1")
        self.assertEqual({row["job_id"] for row in own["jobs"]},
                         {local, "bridge-20000101-000000-aaaaaa", "bridge-20010101-000000-000016"})
        self.assertEqual(own["remote_active"][0]["count"], 1)
        # A local folder with the same full, prefixed ID wins every lookup.
        self.bridge()
        with patch.object(jobs, "new_job_id", return_value=self.identifier):
            collision = self.make_job()
            self.finish(collision)
        self.assertNotIn("read_only", peek.snapshot(self.identifier))
        matched = [row for row in json_command("jobs", "--include-remote", "--all")["jobs"]
                   if row["job_id"] == self.identifier]
        self.assertEqual([row["backend"] for row in matched], ["local"])

    def test_native_ledgers_and_unknown_owner(self):
        for backend in ("cloud", "ssh", "codespace"):
            job = jobs.new_job_id()
            plan = dict(job=job, account="primary", model=cloud.MODEL, effort="high", paths=["private.txt"],
                        created=self.now - 200, task="private task", cwd="private checkout")
            if backend != "cloud":
                plan.update(backend="codespace", host={"ssh": backend == "ssh", "name": "private host"})
            cloud.save_plan(plan)
            self.assertEqual(json_command("jobs", "--include-remote")["jobs"], [])
            folder = cloud.job_dir(job)
            identifier = f"{backend}-{job}"
            status = dict(state="unresolved", started=self.now - 5, remote_pending=True, approval="private words")
            write_json(folder / "status.json", status)
            self.assertEqual(json_command("jobs", "--include-remote", "--session", "manager")["jobs"], [])
            row, = json_command("jobs", "--include-remote")["jobs"]
            self.assertEqual(row["job_id"], identifier)
            self.assertEqual(row["state"], "waiting")
            self.assertNotIn("private", json.dumps(row))
            self.assertEqual(row["access"], "edit")
            for changes, expected in (({"started": self.now - 121}, "stale"), ({"remote_pending": False}, "stale"),
                                      ({"client_ended": self.now}, "stale"), ({"state": "discarded"}, "cancelled"),
                                      ({"state": "failed"}, "failed"), ({"state": "refused"}, "failed"),
                                      ({"state": "review", "model": cloud.MODEL}, "done"),
                                      ({"state": "review", "model": cloud.MODEL, "effort": "medium"}, "done"),
                                      ({"state": "review", "model": cloud.MODEL, "effort": "high"}, "done")):
                write_json(folder / "status.json", {**status, **changes, **observed.manager_identity()})
                before = folder_state(folder)
                detail = peek.snapshot(identifier)
                self.assertEqual(detail["state"], expected)
                self.assertEqual(detail["worker_effort"], changes.get("effort"))
                self.assertEqual(detail["effort_check"], {"high": "match", "medium": "mismatch"}
                                 .get(changes.get("effort"), "unverified"))
                self.assertFalse(detail["running"])
                self.assertEqual(detail["model_check"], "match" if expected == "done" else "unverified")
                self.assertNotIn("private", json.dumps(detail))
                self.assertEqual(before, folder_state(folder))
            self.assertTrue(any(row["job_id"] == identifier for row in
                                json_command("jobs", "--include-remote", "--all", "--session", "manager")["jobs"]))
            with self.assertRaises(ValueError):
                peek.snapshot(("ssh-" if backend == "cloud" else "cloud-") + job)

    def test_torn_oversized_and_unrelated_records(self):
        self.bridge()
        valid = read_json(self.path)
        write_json(self.home / "observed" / "other" / self.path.name, valid)
        for data in (b"{", b"[]", b"invalid", b"[" * 1500, b" " * 8192 + self.path.read_bytes(),
                     b'{"x":' + b"9" * 4700 + b'}'):
            self.path.write_bytes(data)
            self.assertEqual(peek.job_feed(None, include_remote=True, include_finished=True)["jobs"], [])
        with self.assertRaises(ValueError):
            self.bridge(job_id="../other")
        write_json(self.path, {**valid, "parent_job": "spoof", "read_only": False, "backend": "local",
                               "message": "private", "tool_calls": [{"tool": "private"}]})
        row, = peek.job_feed(None, include_remote=True)["jobs"]
        self.assertEqual((row["parent_job"], row["backend"], row["read_only"]), (None, "bridge", True))
        self.assertNotIn("private", json.dumps(peek.snapshot(self.identifier)))

    @prop(cases=150)
    def test_bad_values_never_appear_or_break_local_history(self, g):
        if not hasattr(self, "local"):
            self.local = self.make_job()
            self.finish(self.local)
            self.bridge()
            self.original = read_json(self.path)
        field = g.choice(list(self.original))
        bad = g.choice(([], {}, True, g.text() + "\x1b", float("inf"), float("nan"), -1, 0))
        write_json(self.path, {**self.original, field: bad})
        rows = peek.job_feed(1, include_finished=True, include_remote=True)["jobs"]
        self.assertEqual([row["job_id"] for row in rows], [self.local])
