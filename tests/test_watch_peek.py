"""csa watch (the manager's heartbeat), csa peek (read-only) and subagent_peek. Fake CLIs only."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import sys
import threading
import time
import unittest
from unittest.mock import patch

from helpers import TempHome
from cli_subagents import cli, jobs, messages, peek, tools, watch as watch_module
from cli_subagents.fsutil import process_start_time, write_json, write_text

DEAD_PID = 999_999_99


def claude_tool(call_id, name, data):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": name, "input": data}]}}


def claude_result(call_id, text, error=False):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": call_id, "content": text, "is_error": error}]}}


def claude_text(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def folder_state(folder: Path) -> dict:
    """Every file under a job folder with its size, modification time and content hash."""

    state = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            data = path.read_bytes()
            state[str(path.relative_to(folder))] = (len(data), path.stat().st_mtime_ns, hashlib.sha256(data).hexdigest())
    return state


class JobFiles(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        self.fast = patch.object(watch_module, "POLL_SECONDS", 0.05)
        self.fast.start()

    def tearDown(self):
        self.fast.stop()
        super().tearDown()

    def make_job(self, runtime="claude", events=(), model="claude-haiku-5-5", **status):
        job = jobs.create_job(runtime=runtime, prompt="task", cwd=str(self.project), model=model, start=False)["job_id"]
        self.append(job, events)
        now = time.time()
        jobs.update_status(job, **{"state": "running", "account": "a1", "started_at": now - 75,
                                   "runner_pid": os.getpid(), "runner_started": process_start_time(os.getpid()),
                                   **status})
        return job

    def append(self, job, events):
        with (jobs.job_dir(job) / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write("".join(json.dumps(event) + "\n" for event in events))

    def finish(self, job, result="all done", outcome="success", **fields):
        write_text(jobs.job_dir(job) / "result.md", result)
        jobs.mark_pending(job)
        jobs.update_status(job, state="done", outcome=outcome, finished_at=time.time(), **fields)

    def watch_in_thread(self, job, **options):
        out = io.StringIO()
        box = {}
        thread = threading.Thread(target=lambda: box.setdefault("code", watch_module.watch(job, out=out, **options)),
                                  daemon=True)
        thread.start()
        return thread, out, box


class WatchTests(JobFiles):
    def test_silent_while_running_then_exits_with_the_result_when_done(self):
        job = self.make_job(events=[claude_tool("t1", "Bash", {"command": "python -m pytest -q"})])
        thread, out, box = self.watch_in_thread(job, every=0)
        time.sleep(0.6)
        self.assertTrue(thread.is_alive())  # never exits early while the job runs
        running = out.getvalue().splitlines()
        self.assertTrue(all(line.startswith("[csa] ") for line in running), running)
        self.assertEqual(len(running), 2)  # the start line and the peek/message line, nothing else
        self.finish(job, "The answer is 42.")
        thread.join(5)
        self.assertFalse(thread.is_alive())
        text = out.getvalue()
        self.assertEqual(box["code"], 0)
        self.assertIn(f"[csa] DONE · success · job {job}", text)
        self.assertIn("The answer is 42.", text)
        self.assertIn(f"csa message {job} --watch", text)
        self.assertFalse(jobs.claim_delivery(job))  # the watcher delivered it: no wake-up hook later

    def test_heartbeat_line_is_neutral_and_short(self):
        job = self.make_job(events=[claude_text("secret reasoning the manager doesn't need"),
                                    claude_tool("t1", "Bash", {"command": "python -m pytest -q"})])
        thread, out, box = self.watch_in_thread(job, every=0.1)
        time.sleep(0.5)
        self.finish(job)
        thread.join(5)
        beats = [line for line in out.getvalue().splitlines() if "steps," in line or "step," in line]
        self.assertTrue(beats)
        self.assertIn("Haiku: 1 step, running tests", beats[0])
        self.assertNotIn("secret", out.getvalue())
        self.assertTrue(all(len(line) < 160 for line in beats))

    def test_failed_job_prints_how_to_continue_it(self):
        job = self.make_job(session_id="session-1")
        thread, out, box = self.watch_in_thread(job, every=0)
        self.finish(job, "", outcome="usage_limit", message="usage limit reached", session_id="session-1")
        thread.join(5)
        text = out.getvalue()
        self.assertEqual(box["code"], 1)
        self.assertIn("[csa] FAILED · usage_limit", text)
        self.assertIn(f"csa message {job} --watch", text)
        self.assertIn(f"csa peek {job}", text)

    def test_failed_legacy_job_without_session_does_not_claim_nothing_ran(self):
        # CORE-13 in the watch frame: a legacy attempt with a recorded exit ran,
        # so the final frame must stay neutral instead of saying nothing ran.
        job = self.make_job()
        self.finish(job, "", outcome="error", message="worker exited",
                    attempts=[{"account": "a1", "exit_code": 1, "outcome": "error"}])
        out = io.StringIO()
        self.assertEqual(watch_module.watch(job, every=0, out=out), 1)
        text = out.getvalue()
        self.assertNotIn("nothing ran", text)
        self.assertIn("work may already have happened", text)
        self.assertIn(f"csa peek {job}", text)

    def test_failed_never_started_job_says_nothing_ran(self):
        job = self.make_job()
        self.finish(job, "", outcome="error", message="refused before launch",
                    attempts=[{"account": "a1", "before_start": True, "outcome": "error"}])
        out = io.StringIO()
        self.assertEqual(watch_module.watch(job, every=0, out=out), 1)
        self.assertIn("nothing ran", out.getvalue())

    def test_cancelled(self):
        job = self.make_job()
        thread, out, box = self.watch_in_thread(job, every=0)
        self.finish(job, "", outcome="cancelled")
        thread.join(5)
        self.assertIn(f"[csa] CANCELLED · job {job}", out.getvalue())
        self.assertEqual(box["code"], 1)

    def test_question_ends_the_watch_once(self):
        job = self.make_job()
        messages.post_from_worker(job, "progress so far: half done")
        thread, out, box = self.watch_in_thread(job, every=0)
        time.sleep(0.3)
        self.assertTrue(thread.is_alive())  # a note alone doesn't end it
        question = messages.post_from_worker(job, "Use Postgres or SQLite?", kind="question")
        thread.join(5)
        text = out.getvalue()
        self.assertEqual(box["code"], 0)
        self.assertIn(f"[csa] QUESTION · job {job} · id {question['id']}", text)
        self.assertIn("Use Postgres or SQLite?", text)
        self.assertIn("progress so far: half done", text)
        self.assertIn(f"csa message {job} --reply-to {question['id']} --watch", text)
        # Shown once: a new watcher keeps waiting instead of stopping on the same question again.
        thread, out, box = self.watch_in_thread(job, every=0)
        time.sleep(0.3)
        self.assertTrue(thread.is_alive())
        self.finish(job)
        thread.join(5)
        self.assertIn("[csa] DONE", out.getvalue())

    def test_every_unseen_question_is_shown_and_only_what_was_shown_is_marked(self):
        # Review finding: two open questions (the worker asked again after its first wait timed out)
        # were both marked delivered although the watch printed only the first.
        job = self.make_job()
        first = messages.post_from_worker(job, "Which database?", kind="question")
        second = messages.post_from_worker(job, "Still need the database choice", kind="question")
        answered = messages.post_from_worker(job, "Old question", kind="question")
        messages.post_to_worker(job, "done already", reply_to=answered["id"])
        out = io.StringIO()
        self.assertEqual(watch_module.watch(job, every=0, out=out), 0)
        text = out.getvalue()
        self.assertIn(f"[csa] QUESTION · job {job} · id {second['id']}", text)
        self.assertIn(f"Earlier unanswered question [{first['id']}]: Which database?", text)
        self.assertNotIn("Old question", text)
        delivered = messages.delivered(job)
        self.assertEqual(delivered, {first["id"], second["id"]})  # the answered one was not printed, nor marked

    def test_unanswered_questions_come_with_the_end_summary(self):
        job = self.make_job()
        question = messages.post_from_worker(job, "Port 8080 or 9090?", kind="question")
        self.finish(job, "used 8080")
        out = io.StringIO()
        watch_module.watch(job, every=0, out=out)
        self.assertIn(f"Unanswered question [{question['id']}]: Port 8080 or 9090?", out.getvalue())

    def test_max_wait_returns_still_running(self):
        job = self.make_job()
        code = watch_module.watch(job, every=0, max_wait=0.2, out=(out := io.StringIO()))
        self.assertEqual(code, 0)
        self.assertIn(f"[csa] STILL RUNNING · job {job}", out.getvalue())
        self.assertIn(f"csa watch {job}", out.getvalue())

    def test_watching_a_continued_job_watches_its_continuation(self):
        old = self.make_job()
        self.finish(old, "first", outcome="usage_limit")
        new = self.make_job()
        jobs.update_status(new, continues=old)
        jobs.record_continuation(old, new)
        thread, out, box = self.watch_in_thread(old, every=0)
        time.sleep(0.2)
        self.finish(new, "second")
        thread.join(5)
        self.assertIn(f"continued by {new}", out.getvalue())
        self.assertIn("second", out.getvalue())

    def test_long_results_are_capped_with_a_pointer_to_the_rest(self):
        job = self.make_job()
        self.finish(job, "x" * 5000)
        out = io.StringIO()
        watch_module.watch(job, every=0, out=out, result_chars=500)
        text = out.getvalue()
        self.assertIn("(first 500 of 5000 characters)", text)
        self.assertIn(f"csa result {job}", text)
        self.assertLess(len(text), 1500)

    def test_a_lost_runner_ends_the_watch(self):
        job = self.make_job(runner_pid=DEAD_PID, runner_started=None, session_id="s-1")
        jobs.update_status(job, updated_at=time.time() - 60)
        status = jobs.read_json(jobs.job_dir(job) / "status.json")
        status["updated_at"] = time.time() - 60
        write_json(jobs.job_dir(job) / "status.json", status)
        out = io.StringIO()
        self.assertEqual(watch_module.watch(job, every=0, out=out), 1)
        self.assertIn("FAILED · lost", out.getvalue())


class PeekTests(JobFiles):
    def events(self):
        return [
            {"type": "system", "subtype": "init", "session_id": "s-1", "model": "claude-haiku-5-5"},
            claude_tool("t1", "Read", {"file_path": str(self.project / "app.py")}),
            claude_result("t1", "def main(): ..."),
            claude_tool("t2", "Edit", {"file_path": str(self.project / "app.py")}),
            claude_result("t2", "The file was updated."),
            claude_tool("t3", "Bash", {"command": "python -m pytest -q"}),
            claude_result("t3", "Exit code 1\n2 failed, 10 passed", error=True),
            claude_text("Two tests fail; fixing the date parser next."),
        ]

    def test_peek_changes_nothing_in_the_job_folder(self):
        job = self.make_job(events=self.events())
        messages.post_from_worker(job, "a note")
        messages.post_from_worker(job, "which branch?", kind="question")
        folder = jobs.job_dir(job)
        before = folder_state(folder)
        for _ in range(3):
            peek.snapshot(job)
            tools.call("subagent_peek", {"job_id": job})
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["peek", job])
        self.assertEqual(folder_state(folder), before)
        self.assertTrue(messages.has_new_for_host(job))  # nothing was marked delivered

    def test_peek_does_not_record_a_dead_runner(self):
        job = self.make_job(events=self.events(), runner_pid=DEAD_PID, runner_started=None)
        status_path = jobs.job_dir(job) / "status.json"
        status = jobs.read_json(status_path)
        status["updated_at"] = time.time() - 60
        write_json(status_path, status)
        before = folder_state(jobs.job_dir(job))
        data = peek.snapshot(job)
        self.assertEqual(data["state"], "lost")
        self.assertFalse(data["running"])
        self.assertIn(f"csa message {job} --watch", data["verdict"])
        self.assertEqual(folder_state(jobs.job_dir(job)), before)

    def test_peek_shows_the_work(self):
        job = self.make_job(events=self.events())
        messages.post_from_worker(job, "which branch?", kind="question")
        data = peek.snapshot(job, tool_calls=2)
        self.assertTrue(data["running"])
        self.assertTrue(data["runner"]["alive"])
        self.assertEqual(data["steps"], 3)
        self.assertEqual(data["now"], "Haiku: running tests")
        self.assertEqual([call["tool"] for call in data["tool_calls"]], ["Edit", "Bash"])
        self.assertEqual(data["tool_calls"][-1]["status"], "exit 1")
        self.assertEqual(data["tool_calls"][-1]["result"], "Exit code 1")
        self.assertEqual(data["files_edited"], ["app.py"])
        self.assertEqual(data["last_message"], "Two tests fail; fixing the date parser next.")
        self.assertEqual(data["open_questions"][0]["text"], "which branch?")
        self.assertIn("Still running", data["verdict"])
        self.assertTrue(data["paths"]["events"].endswith("events.jsonl"))
        quiet = peek.snapshot(job, text=False)
        self.assertNotIn("last_message", quiet)
        text = peek.render(data)
        self.assertIn("Now: Haiku: running tests (3 steps so far)", text)
        self.assertIn("Open question", text)

    def test_the_first_line_peek_and_the_feed_say_plan_and_separate_process(self):
        path = self.home / "config.toml"
        path.write_text('[claude]\nplan = "max-20x"\n', encoding="utf-8")
        job = self.make_job(state="running", account="primary")
        said = "account primary (max-20x plan; separate process, not part of this app)"
        self.assertIn(said, peek.peek(job))
        out = io.StringIO()
        watch_module.watch(job, max_wait=0.01, out=out)
        self.assertIn(said, out.getvalue().splitlines()[0])
        for config, plan in (('[claude]\n', None), ('[[claude.accounts]]\nname = "key"\nkind = "api"\n', "API key"),
                             ('[[claude.accounts]]\nname = "key"\nkind = "openrouter"\n', "OpenRouter")):
            path.write_text(config, encoding="utf-8")
            jobs.update_status(job, account="key" if plan else "primary")
            row = next(row for row in peek.job_feed(None)["jobs"] if row["job_id"] == job)
            self.assertEqual(row["account_plan"], plan)

    def test_peek_names_the_newest_job_of_the_chain(self):
        old = self.make_job(events=self.events())
        self.finish(old, "", outcome="usage_limit")
        new = self.make_job()
        jobs.record_continuation(old, new)
        data = peek.snapshot(old)
        self.assertEqual(data["chain"]["latest"]["job_id"], new)
        self.assertTrue(data["chain"]["latest"]["running"])
        self.assertIn(f"watch or message {new}", data["verdict"])

    def test_peek_says_dont_resume_while_a_stopped_jobs_worker_lives(self):
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            job = self.make_job(child_pid=sleeper.pid, child_started=process_start_time(sleeper.pid))
            jobs.update_status(job, state="done", outcome="lost", finished_at=time.time())
            data = peek.snapshot(job)
            self.assertTrue(data["worker"]["alive"])
            self.assertTrue(data["running"])
            self.assertIn("don't resume it", data["verdict"])
        finally:
            sleeper.kill()
            sleeper.wait()

    def test_peek_reads_an_antigravity_log(self):
        events = [
            {"event": "init", "init": {"model": "gemini-4-neon-high"}},
            {"event": "step_update", "step_update": {"step_index": 1, "step_type": "tool", "tool_name": "run_command",
                                                     "tool_info": {"parameters": {"CommandLine": "python -m pytest -q"}}}},
            {"event": "step_update", "step_update": {"step_index": 2, "step_type": "agent_response",
                                                     "text_delta": "Tests pass."}},
        ]
        job = self.make_job(runtime="antigravity", model="gemini-4-neon-high", events=events)
        data = peek.snapshot(job)
        self.assertEqual(data["steps"], 1)
        self.assertEqual(data["now"], "Neon: running tests")
        self.assertEqual(data["tool_calls"][0]["tool"], "run_command")
        self.assertEqual(data["last_message"], "Tests pass.")

    def test_mcp_tool_is_listed_and_returns_the_snapshot(self):
        names = [item["name"] for item in tools.definitions()]
        self.assertIn("subagent_peek", names)
        job = self.make_job(events=self.events())
        data = tools.call("subagent_peek", {"job_id": job, "tool_calls": 1, "include_text": False})
        self.assertEqual(len(data["tool_calls"]), 1)
        self.assertNotIn("last_message", data)
        with self.assertRaises(tools.ToolError):
            tools.call("subagent_peek", {"job_id": "20990101-000000-ffffff"})


class CommandLineTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config()
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        self.fast = patch.object(watch_module, "POLL_SECONDS", 0.05)
        self.fast.start()

    def tearDown(self):
        self.fast.stop()
        super().tearDown()

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_run_watch_starts_from_a_prompt_file_and_waits_for_the_result(self):
        task = self.root / "task.md"
        task.write_text("Say \"hi\" — and nothing else.\n", encoding="utf-8")
        code, text = self.run_cli("run", "--watch", "--every", "0", "--cwd", str(self.project),
                                  "--prompt-file", str(task))
        self.assertEqual(code, 0, text)
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("[csa] started job "))
        self.assertIn("[csa] DONE · success", text)
        job = lines[0].split()[-1]
        self.assertEqual(jobs.read_spec(job).prompt, "Say \"hi\" — and nothing else.\n")

    def test_message_watch_continues_a_stopped_job_and_watches_the_new_one(self):
        code, text = self.run_cli("run", "--watch", "--every", "0", "--cwd", str(self.project), "first task")
        self.assertEqual(code, 0, text)
        job = text.splitlines()[0].split()[-1]
        reply = self.root / "reply.md"
        reply.write_text("now the second part", encoding="utf-8")
        code, text = self.run_cli("message", job, "--watch", "--every", "0", "--text-file", str(reply))
        self.assertEqual(code, 0, text)
        self.assertIn("continued its conversation as job", text)
        new = text.splitlines()[0].split()[-1]
        self.assertNotEqual(new, job)
        self.assertEqual(jobs.read_spec(new).prompt, "now the second part")
        self.assertIn(f"[csa] DONE · success · job {new}", text)

    def test_start_takes_a_prompt_file_too(self):
        task = self.root / "task.md"
        task.write_text("from a file", encoding="utf-8")
        code, text = self.run_cli("start", "--cwd", str(self.project), "--prompt-file", str(task))
        self.assertEqual(code, 0, text)
        job = json.loads(text)["job_id"]
        self.assertEqual(jobs.read_spec(job).prompt, "from a file")
        jobs.wait_for(job, 30)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["start", "--cwd", str(self.project)]), 2)  # neither prompt nor file

    def test_foreground_run_announces_truncated_result_before_claiming(self):
        # CLI-42: a result cut at the read cap must say so (with the full path)
        # on stdout before delivery is claimed, not pass as if complete.
        args = SimpleNamespace(watch=False, follow=False, relay_file=None)
        base = {"job_id": "job1", "state": "done", "outcome": "success", "result": "x" * 10}

        def run(truncated):
            result = {**base, "result_truncated": truncated, "result_path": "/fake/result.md"}
            seen_at_claim = []
            out, err = io.StringIO(), io.StringIO()

            def claim(job_id):
                seen_at_claim.append(out.getvalue())
                return True

            with (patch.object(cli, "_start", return_value={"job_id": "job1"}),
                  patch.object(cli, "_sync_wait_seconds", return_value=1),
                  patch.object(jobs, "wait_for", return_value={"job_id": "job1"}),
                  patch.object(jobs, "read_result", return_value=result),
                  patch.object(jobs, "claim_delivery", side_effect=claim),
                  contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
                code = cli.cmd_run(args)
            return code, out.getvalue(), seen_at_claim

        code, text, seen = run(True)
        self.assertEqual(code, 0)
        self.assertIn("truncated", text)
        self.assertIn("/fake/result.md", text)
        self.assertIn("x" * 10, text)
        self.assertEqual(len(seen), 1)
        self.assertIn("truncated", seen[0])  # notice already printed when delivery was claimed

        code, text, seen = run(False)
        self.assertEqual(code, 0)
        self.assertEqual(text, "x" * 10 + "\n")  # non-truncated output unchanged
        self.assertEqual(len(seen), 1)

    def test_peek_json_and_flag_conflicts(self):
        code, text = self.run_cli("run", "--watch", "--every", "0", "--cwd", str(self.project), "a task")
        job = text.splitlines()[0].split()[-1]
        code, text = self.run_cli("peek", job, "--json")
        self.assertEqual(json.loads(text)["outcome"], "success")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["run", "--watch", "--follow", "x"]), 2)
            self.assertEqual(cli.main(["run", "--prompt-file", str(self.root / "missing.md"), "--cwd", str(self.project)]), 2)


if __name__ == "__main__":
    unittest.main()
