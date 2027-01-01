"""Exercise both panel transports with disposable profiles and synthetic jobs."""

import http.client
import json
import os
import random
import string
import threading
import time
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import codex_panel, jobs
from cli_subagents.codex_panel import companion, data, mcp
from cli_subagents.config import state_dir
from cli_subagents.fsutil import process_start_time, write_json


class FeedTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        os.environ["CODEX_THREAD_ID"] = "host-thread"

    def test_owner_scope_remote_and_private_fields(self):
        feed = data.Feed()
        self.assertEqual(feed.read({"view": "init"}), {"session": True})
        now = time.time()
        own = jobs.create_job(runtime="claude", model="claude-haiku-5-5", prompt="Test parsing\nPrivate prompt body",
                              cwd=str(self.project), start=False)["job_id"]
        jobs.update_status(own, state="running", started_at=now - 100, account="a1",
                           runner_pid=os.getpid(), runner_started=process_start_time(os.getpid()))
        with patch.dict(os.environ, CODEX_THREAD_ID="elsewhere"):
            other = jobs.create_job(runtime="claude", prompt="Other session", cwd=str(self.project),
                                    start=False)["job_id"]
        bridge = "20261201-130001-aaa111"
        record = {"schema": 1, "job_id": bridge, "runtime": "codex", "model": "gpt-6.3-astra", "access": "read",
                  "account": "primary", "effort": "high", "started_at": now - 600, "updated_at": now - 500,
                  "owner_session": "host-thread", "state": "running", "thread_id": "111111aaa222"}
        write_json(self.home / "observed" / "bridge" / (bridge + ".json"), record)
        request = {"view": "jobs", "scope": "session"}
        rows = feed.read(request)["jobs"]
        self.assertEqual({row["job_id"] for row in rows}, {own, "bridge-" + bridge})
        self.assertIn("Test parsing", str(rows))
        self.assertNotIn("Private prompt body", str(rows))
        self.assertNotIn("host-thread", str(rows))
        self.assertNotIn(str(self.project), str(rows))
        self.assertNotIn(record["thread_id"], str(rows))
        self.assertEqual(next(row["state"] for row in rows if row["backend"] == "bridge"), "stale")
        detail = {"view": "detail", "scope": "session", "job": own}
        self.assertEqual(feed.read(detail)["state"], "running")
        remote = feed.read(dict(detail, job="bridge-" + bridge))
        self.assertEqual(remote["thread"], record["thread_id"])
        self.assertEqual(remote["state"], "stale")
        self.assertIn(other, str(feed.read(dict(request, scope="all"))))
        with self.assertRaises(ValueError):
            feed.read(dict(detail, job=other))
        jobs.update_status(own, state="done", outcome="cancelled")
        self.assertEqual(feed.read(detail)["outcome"], "cancelled")
        self.assertFalse(self.record.exists())

    def test_no_session_never_silently_selects_all(self):
        os.environ.pop("CODEX_THREAD_ID")
        feed = data.Feed()
        self.assertFalse(feed.read({"view": "init"})["session"])
        with patch.object(data.peek, "job_feed") as read:
            for request in ({"view": "jobs"}, {"view": "jobs", "scope": "session"},
                            {"view": "jobs", "scope": "all", "extra": 1}, {"view": "cancel"}):
                with self.assertRaises(ValueError):
                    feed.read(request)
            read.assert_not_called()
        for key in ("CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID"):
            with patch.dict(os.environ, {key: "1"}), self.assertRaises(ValueError):
                codex_panel.run("host-thread", no_open=True)

    def test_unlisted_job_never_reaches_peek(self):
        rng = random.Random(758)
        feed = data.Feed()
        with patch.object(data.peek, "snapshot") as peek:
            for _ in range(250):
                job = "".join(rng.choices(string.printable, k=rng.randrange(100)))
                with self.assertRaises(ValueError):
                    feed.read({"view": "detail", "scope": "session", "job": job})
            peek.assert_not_called()

    def test_projection_only_exposes_display_fields(self):
        row = {"job_id": "job-1", "state": "running", "message": "private", "prompt": "private",
               "paths": {"events": "private"}, "cost": {"kind": "billed", "usd": float("inf")},
               "heartbeat": "Codex: running echo private"}
        for title in ("Print token=private", "Open /home/private/notes", "Write C:\\private\\test",
                      "Send to private@example.test", "Use \u202eprivate"):
            result = data._row(dict(row, title=title))
            self.assertNotIn("private", json.dumps(result, allow_nan=False))
            self.assertEqual(result["activity"], "running a command")
            self.assertIsNone(result["cost"]["usd"])
        entry = dict(row, tool_calls=[{"tool": "Shell", "status": "done", "summary": "private", "result": "private"}])
        with patch.object(data.peek, "snapshot", return_value=entry):
            self.assertNotIn("private", str(data._detail("job-1")))

    def test_detail_tracks_the_same_local_state_as_the_list(self):
        job = jobs.create_job(runtime="claude", prompt="Test status", cwd=str(self.project), start=False)["job_id"]
        feed = data.Feed()
        request = {"view": "jobs", "scope": "session"}
        feed.read(request)
        detail = dict(request, view="detail", job=job)
        with patch.object(data.peek.messages, "open_questions", return_value=[{"text": "private"}]):
            jobs.update_status(job, state="running")
            for row in (feed.read(detail), feed.read(request)["jobs"][0]):
                self.assertEqual(row["state"], "waiting")
                self.assertNotIn("private", str(row))
        for state, outcome, expected in (
                ("starting", None, "running"), ("queued", None, "queued"), ("running", None, "running"),
                ("paused", "paused", "paused"), ("done", "cancelled", "cancelled"), ("done", "error", "failed"),
                ("done", "usage_limit", "failed"), ("done", "success", "done")):
            with self.subTest(state=state, outcome=outcome):
                jobs.update_status(job, state=state, outcome=outcome)
                for row in (feed.read(detail), feed.read(request)["jobs"][0]):
                    self.assertEqual((row["state"], row["outcome"]), (expected, outcome))

    def test_open_remote_detail_follows_pending_stale_then_review(self):
        job = "20260101-120001-aaa111"
        folder = self.home / "cloud" / "jobs" / job
        write_json(folder / "plan.json", {"job": job, "model": "gpt-6.3-astra", "account": "primary",
                                         "effort": "high", "created": 1000, "paths": []})
        status = {"owner_session": "host-thread", "state": "unresolved", "remote_pending": True}
        write_json(folder / "status.json", status)
        feed = data.Feed()
        request = {"view": "jobs", "scope": "session"}
        detail = dict(request, view="detail", job="cloud-" + job)
        with patch("time.time", return_value=1001) as clock:
            self.assertEqual(feed.read(request)["jobs"][0]["state"], "waiting")
            self.assertEqual(feed.read(detail)["state"], "waiting")
            clock.return_value = 1200
            self.assertEqual(feed.read(detail)["state"], "stale")
            self.assertEqual(feed.read(request)["jobs"][0]["state"], "stale")
            write_json(folder / "status.json", dict(status, state="review", collected_at=1200))
            self.assertEqual(feed.read(detail)["state"], "done")

    def test_cold_usage_skips_job_repair_and_cache_generation(self):
        job = jobs.create_job(runtime="claude", prompt="Check cache", cwd=str(self.project), start=False)["job_id"]
        status = jobs.job_dir(job) / "status.json"
        status.write_bytes(b"{")
        cache = state_dir() / "usage-snapshot.json"
        feed = data.Feed()
        self.assertTrue(feed.read({"view": "usage"})["pending"])
        self.assertEqual(status.read_bytes(), b"{")
        self.assertFalse(cache.exists())
        self.assertFalse(self.record.exists())

    def test_usage_skips_outdated_configuration_and_recovers_on_refresh(self):
        cache = state_dir() / "usage-snapshot.json"
        report = {"generated_at": 12345, "accounts": [{"account": "old", "windows": []}], "spend": []}
        write_json(cache, report)
        os.utime(cache, (1, 1))
        feed = data.Feed()
        with patch.object(data.usage_view, "snapshot", side_effect=AssertionError):
            pending = feed.read({"view": "usage"})
            self.assertTrue(pending["pending"])
            self.assertEqual(pending["accounts"], [])
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), report)
            report["accounts"][0].update(account="new", check_failed=True)
            write_json(cache, report)
            updated = feed.read({"view": "usage"})
            self.assertFalse(updated["pending"])
            self.assertEqual(updated["accounts"][0]["account"], "new")
            self.assertTrue(updated["accounts"][0]["stale"])

    def test_usage_reads_cache_only_and_projects_caps(self):
        usage = {"generated_at": 12345, "accounts": [{"account": "main", "runtime": "codex", "check_error": "private",
                     "windows": [{"name": "week", "left_percent": 15.0, "resets_at": 34567, "notes": "private"}]}],
                     "spend": [{"account": "main", "used_usd": 1.5, "cap_usd": 30, "extra": "private"}]}
        write_json(state_dir() / "usage-snapshot.json", usage)
        with patch.object(data.usage_view, "snapshot", side_effect=AssertionError):
            result = data.Feed().read({"view": "usage"})
        self.assertEqual(result["accounts"][0]["windows"][0]["left_percent"], 15.0)
        self.assertEqual(result["spend"][0]["used_usd"], 1.5)
        self.assertNotIn("private", str(result))


class NativeTests(TempHome):
    def test_capability_and_resource(self):
        for cap in (None, {}, {"extensions": []}, {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": mcp.MIME}}}):
            self.assertFalse(mcp.supported(cap))
        self.assertTrue(mcp.supported({"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": [mcp.MIME]}}}))
        show, read = mcp.TOOLS
        self.assertEqual(show["_meta"]["openai/ui"]["entrypoints"], [{"type": "global"}, {"type": "thread"}])
        self.assertEqual(show["_meta"]["ui"]["visibility"], ["model"])
        self.assertNotIn("openai/ui", read["_meta"])
        self.assertEqual(read["_meta"]["ui"]["visibility"], ["app"])
        app = mcp.resource()["contents"][0]
        self.assertEqual(app["uri"], show["_meta"]["ui"]["resourceUri"])
        self.assertEqual(app["_meta"]["openai/ui"]["preferredDisplayMode"], "inline")
        self.assertIn("fullscreen", app["_meta"]["openai/ui"]["availableDisplayModes"])
        for word in ("ui/initialize", "ui/notifications/initialized", "tools/call", "This session", "Spend"):
            self.assertIn(word, app["text"])
        for word in ("innerHTML", "localStorage", "https:", "{{script}}"):
            self.assertNotIn(word, app["text"])

    def test_open_needs_no_arguments_and_cannot_set_scope(self):
        panel = mcp.Panel()
        for args in ({}, {"scope": "all"}, {"session": "someone-else"}):
            result = panel.call("subagent_panel", args)
            self.assertEqual(bool(result.get("isError")), bool(args))
            self.assertNotIn("csa panel", str(result["content"]))

    def test_hidden_data_and_isolated_views(self):
        panel = mcp.Panel()
        first, second = [panel.call("subagent_panel", {})["_meta"]["panelData"]["panel"] for _ in range(2)]
        self.assertNotEqual(first, second)
        request = {"view": "jobs", "scope": "all", "panel": first}
        with patch.object(data.peek, "job_feed", return_value={"jobs": [
                {"job_id": "job-1", "state": "running", "title": "Widget only"}]}):
            result = panel.call("subagent_panel_read", request)
        self.assertIn("Widget only", str(result["_meta"]))
        self.assertNotIn("Widget only", str(result["content"]))
        self.assertNotIn("structuredContent", result)
        for args in (dict(request, panel=None), dict(request, view="cancel"),
                     dict(request, panel=second, view="detail", job="job-1")):
            self.assertTrue(panel.call("subagent_panel_read", args)["isError"])
        with patch.object(data.peek, "snapshot", side_effect=RuntimeError("private")):
            error = panel.call("subagent_panel_read", dict(request, view="detail", job="job-1"))
            self.assertTrue(error["isError"])
            self.assertNotIn("private", str(error))


class CompanionTests(TempHome):
    def setUp(self):
        super().setUp()
        self.server = self.enterContext(companion.Server("host"))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def request(self, method="POST", path="/read", body='{"view":"init"}', **headers):
        auth = {"Authorization": "Bearer " + self.server.token, "Origin": self.server.origin,
                "Content-Type": "application/json"}
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            connection.request(method, path, body if method == "POST" else None,
                               {**auth, **headers} if method == "POST" else headers)
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def test_no_data_in_shell_and_only_authenticated_same_origin_reads(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertIn("script-src 'nonce-", headers["Content-Security-Policy"])
        self.assertNotIn(self.server.token.encode(), body)
        self.assertNotIn(self.server.token, str(headers))
        status, headers, body = self.request()
        self.assertEqual(status, 200)
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual(json.loads(body), {"session": True})
        self.assertEqual(self.request("GET")[0], 404)
        for overrides in ({"Origin": "null"}, {"Host": "localhost"}, {"Authorization": ""},
                          {"Origin": "https://example.test"}, {"Authorization": "Bearer wrong"},
                          {"path": "/read?view=jobs"}, {"path": "/cancel"}):
            self.assertEqual(self.request(**overrides)[0], 403)
        for overrides in ({"body": "["}, {"body": " " * 1025}, {"body": '{"view":"start"}'},
                          {"Content-Type": "text/plain"}):
            self.assertEqual(self.request(**overrides)[0], 400)

    def test_timeout_and_default_browser_do_not_print_private_url(self):
        with patch.object(companion.webbrowser, "open", return_value=True) as launch, \
                patch.object(companion, "time") as clock, patch("builtins.print") as output:
            clock.monotonic.side_effect = [0, 1801]
            self.assertEqual(codex_panel.run(), 0)
        link = launch.call_args.args[0]
        self.assertRegex(link, r"^http://127\.0\.0\.1:\d+/#[-_A-Za-z0-9]{43}$")
        self.assertNotIn(link, str(output.call_args_list))
