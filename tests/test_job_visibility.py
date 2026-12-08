from contextlib import redirect_stdout
import io
import json
import os
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import cli, jobs, mcp_server, messages
from cli_subagents.fsutil import write_json
from cli_subagents.runtimes.base import delegate_server


class JobVisibilityTests(TempHome):
    def setUp(self):
        super().setUp()
        (self.home / "config.toml").write_text("max_depth = 3\n", encoding="utf-8")
        for job, parent in (
            ("manager-job", None),
            ("worker", "manager-job"),
            ("z-sibling", "manager-job"),
            ("z-siblings-helper", "z-sibling"),
            ("z-other", None),
            ("helper", "worker"),
            ("grandhelper", "helper"),
            ("z-cycle", "z-cycle"),
        ):
            folder = jobs.job_dir(job)
            folder.mkdir(parents=True)
            write_json(folder / "spec.json", {"runtime": "claude", "parent_job": parent,
                                             "access": "edit", "cwd": str(self.project)})
            write_json(folder / "status.json", {"job_id": job, "runtime": "claude", "state": "done",
                                               "outcome": "success"})
            (folder / "result.md").write_text(f"Result of {job}", encoding="utf-8")

    def server(self, host, worker=None):
        responses = []
        entry = delegate_server(worker, 1, host) if worker else {"env": {}}
        with patch.dict(os.environ, entry["env"]):
            server = mcp_server.Server(responses.append, host=host, neutral=bool(worker))

        def call(name, **arguments):
            responses.clear()
            with patch.dict(os.environ, entry["env"]):
                server.handle({"id": 1, "method": "tools/call",
                               "params": {"name": name, "arguments": arguments, "_meta": {"progressToken": 1}}})
            result = responses[-1]["result"]
            return result["isError"], json.loads(result["content"][0]["text"])

        return call

    def test_worker_lists_only_transitive_helpers_before_applying_limit(self):
        for host in ("claude", "codex", "antigravity", "opencode"):
            with self.subTest(host=host):
                call = self.server(host, "worker")
                error, result = call("subagent_list", limit=2)
                self.assertFalse(error, result)
                self.assertEqual([row["job_id"] for row in result["jobs"]], ["helper", "grandhelper"])

    def test_managers_list_all_jobs(self):
        expected = {folder.name for folder in jobs.job_dir("worker").parent.iterdir()}
        for host in ("claude", "codex", "antigravity"):
            with self.subTest(host=host):
                call = self.server(host)
                error, result = call("subagent_list")
                self.assertFalse(error, result)
                self.assertEqual({row["job_id"] for row in result["jobs"]}, expected)
                self.assertFalse(call("subagent_result", job_id="z-sibling")[0])

    def test_cli_stays_unrestricted_and_preserves_session_filter(self):
        manager_spec = jobs.job_dir("manager-job") / "spec.json"
        spec = json.loads(manager_spec.read_text(encoding="utf-8"))
        write_json(manager_spec, {**spec, "host_session_id": "test-session"})
        with patch.dict(os.environ, delegate_server("worker", 1, "codex")["env"]):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(["peek", "z-other", "--json"]), 0)
            self.assertEqual(json.loads(out.getvalue())["job_id"], "z-other")

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(["jobs", "--json", "--all", "--session", "test-session"]), 0)
            self.assertEqual({row["job_id"] for row in json.loads(out.getvalue())["jobs"]},
                             {"manager-job", "worker", "helper", "grandhelper", "z-sibling", "z-siblings-helper"})

    def test_worker_can_read_and_wait_for_own_helpers(self):
        call = self.server("codex", "worker")
        for tool in ("status", "peek", "result"):
            error, result = call(f"subagent_{tool}", job_id="grandhelper")
            self.assertFalse(error, result)
            self.assertEqual(result["job_id"], "grandhelper")
        error, result = call("subagent_wait", job_ids=["helper", "grandhelper"])
        self.assertFalse(error, result)
        self.assertEqual([row["job_id"] for row in result["finished"]], ["helper", "grandhelper"])

    def test_each_tool_rejects_outside_targets(self):
        call = self.server("codex", "worker")
        messages.post_from_worker("helper", "An update from inside the subtree")
        with patch.object(jobs, "create_job", side_effect=AssertionError("unexpected job start")):
            for job in ("worker", "manager-job", "z-sibling", "z-siblings-helper", "z-other", "z-cycle", "unknown"):
                requests = {
                    "status": {"job_id": job},
                    "wait": {"job_ids": ["helper", job], "timeout_seconds": 1},
                    "peek": {"job_id": job},
                    "result": {"job_id": job},
                    "message": {"job_id": job, "text": "Follow up"},
                    "cancel": {"job_id": job},
                    "start": {"resume_job": job},
                }
                for tool, arguments in requests.items():
                    with self.subTest(job=job, tool=tool):
                        error, result = call(f"subagent_{tool}", **arguments)
                        self.assertTrue(error, result)
                        self.assertIn("not one of your helpers", result["error"])
            error, result = call("subagent_wait", job_id="z-sibling")
            self.assertTrue(error, result)
            self.assertIn("not one of your helpers", result["error"])
        self.assertTrue(messages.has_new_for_host("helper"))

    def test_continuation_does_not_cross_subtrees(self):
        jobs.record_continuation("helper", "z-other")
        jobs.update_status("z-other", continues="helper")
        jobs.record_continuation("z-sibling", "grandhelper")
        jobs.update_status("grandhelper", continues="z-sibling")
        call = self.server("codex", "worker")
        for tool, arguments in (
            ("list", {}),
            ("peek", {"job_id": "helper"}),
            ("status", {"job_id": "grandhelper"}),
            ("result", {"job_id": "grandhelper"}),
            ("wait", {"job_ids": ["grandhelper"]}),
        ):
            with self.subTest(tool=tool):
                error, result = call(f"subagent_{tool}", **arguments)
                self.assertFalse(error, result)
                self.assertNotIn("z-other", json.dumps(result))
                self.assertNotIn("z-sibling", json.dumps(result))
        for tool, arguments in (("message", {"job_id": "helper", "text": "Follow up"}),
                                ("start", {"resume_job": "helper", "prompt": "Continue", "cwd": str(self.project)})):
            with self.subTest(tool=tool):
                error, result = call(f"subagent_{tool}", **arguments)
                self.assertTrue(error, result)
                self.assertIn("not one of your helpers", result["error"])
                self.assertNotIn("z-other", result["error"])
