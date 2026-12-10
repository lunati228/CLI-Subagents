import contextlib
import io
import json
import math
import re
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import cli, jobs, messages
from cli_subagents.follow import CodexDescriber, Follower, _review_records, failed_start, follow


class FollowWindowTests(TempHome):
    def setUp(self):
        super().setUp()
        self.write_config(accounts=("a1",))

    def job(self):
        return jobs.create_job(runtime="claude", prompt="p", cwd=str(self.project), start=False)["job_id"]

    def test_window_bounds_the_call_and_continuation_repeats_it(self):
        job_id, out = self.job(), io.StringIO()
        start = time.monotonic()
        self.assertEqual(follow(job_id, max_wait=540, out=out, window=1), 0)
        self.assertLess(time.monotonic() - start, 3)
        self.assertGreaterEqual(time.monotonic() - start, 1)
        lines = out.getvalue().splitlines()
        token = re.search(r"token ([0-9a-f]{32})$", lines[0]).group(1)
        self.assertIn(f"csa follow {job_id} --from 0 --window 1 # csa-token {token}", lines)
        self.assertTrue(lines[-1].endswith(f"job {job_id} · token {token}"))
        self.assertIn("STILL RUNNING", lines[-1])

    def test_question_continuation_keeps_window(self):
        job_id, out = self.job(), io.StringIO()
        messages.post_from_worker(job_id, "Which file?", kind="question")
        self.assertEqual(follow(job_id, max_wait=0, out=out, window=60), 0)
        self.assertRegex(out.getvalue(), rf"csa follow {job_id} --from 0 --window 60 # csa-token [0-9a-f]{{32}}")
        self.assertIn("[csa] QUESTION", out.getvalue())

    def test_default_terminal_wait_and_explicit_max_wait_unchanged(self):
        job_id = self.job()
        self.assertEqual(Follower(job_id, None, 540).max_wait, 540)
        self.assertEqual(Follower(job_id, None, 10, window=60).max_wait, 10)
        out = io.StringIO()
        follow(job_id, max_wait=0, out=out)
        command = next(line for line in out.getvalue().splitlines() if line.startswith("csa follow"))
        self.assertNotIn("--window", command)

    def test_a_relay_call_never_outlasts_claude_codes_background_move(self):
        # 2026-11-10: Claude Code moved a background relay's 180-second follow call to the background
        # (despite a 600 s timeout), and the relay lost the call's status. Relay calls stop at 150 s.
        job_id = self.job()
        self.assertEqual(Follower(job_id, None, 540, window=300).max_wait, 150)
        self.assertEqual(Follower(job_id, None, 540, window=100).max_wait, 100)
        out = io.StringIO()
        follow(job_id, max_wait=0, out=out, window=300)
        self.assertRegex(out.getvalue(), rf"csa follow {job_id} --from 0 --window 300 #")  # the protocol keeps the option

    def test_all_three_commands_forward_window(self):
        job_id = self.job()
        for argv in (["run", "--follow", "--window", "23", "p"],
                     ["follow", job_id, "--window", "23"],
                     ["message", job_id, "--follow", "--window", "23", "p"]):
            with self.subTest(argv=argv), patch("cli_subagents.cli._start", return_value={"job_id": job_id}), \
                    patch("cli_subagents.tools.call", return_value={}), \
                    patch("cli_subagents.follow.follow", return_value=0) as watching:
                self.assertEqual(cli.main(argv), 0)
                self.assertEqual(watching.call_args.kwargs["window"], 23)

    def test_window_default_and_invalid_values(self):
        parser = cli.build_parser()
        self.assertEqual(parser.parse_args(["follow", "job", "--window"]).window, 100)
        self.assertIsNone(parser.parse_args(["follow", "job"]).window)
        for value in ("0", "-1", "0.5", "nan"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(["follow", "job", "--window", value])

    def test_opencode_default_model_gets_the_deepseek_relay_policy(self):
        # RT-35: with no explicit/native model the plugin selects csa's DeepSeek
        # fallback, so the relay must use the neutral (status-only) policy for it.
        import json as _json

        opencode_dir = self.root / "opencode-config"
        opencode_dir.mkdir()
        config_path = self.home / "config.toml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8")
            + f'[opencode]\nprimary = {_json.dumps(str(opencode_dir))}\n',
            encoding="utf-8",
        )
        job_id = jobs.create_job(runtime="opencode", prompt="p", cwd=str(self.project), start=False)["job_id"]
        follower = Follower(job_id, None, 0, window=60)
        self.assertTrue(follower.neutral)
        self.assertEqual(follower.name, "DeepSeek")
        other = jobs.create_job(
            runtime="opencode", prompt="p", cwd=str(self.project),
            model="provider/glm-5.3-flash-free", start=False)["job_id"]
        self.assertFalse(Follower(other, None, 0, window=60).neutral)
        (opencode_dir / "opencode.json").write_text(
            _json.dumps({"model": "provider/native-glm"}), encoding="utf-8")
        self.assertFalse(Follower(job_id, None, 0, window=60).neutral)

    def test_codex_reasoning_is_one_short_line(self):
        describer = CodexDescriber()
        for text, expected in (
            ("**Checking tests**\n\nI will read the failure. Then make a fix.\nMore detail.",
             "thinking: Checking tests: I will read the failure."),
            ("Check the logs first.\nThen inspect the config.", "thinking: Check the logs first."),
            ("**Checking**", "thinking: Checking"),
        ):
            self.assertEqual(describer.describe({"type": "item.completed", "item": {"type": "reasoning", "text": text}}),
                             [expected])
        lines = describer.describe({"type": "item.completed", "item": {"type": "reasoning", "text": "word " * 200}})
        self.assertEqual(len(lines), 1)
        self.assertLessEqual(len(lines[0]), len("thinking: ") + 200)

    # CORE-20 .. CORE-31 regression tests -------------------------------------

    def test_review_jsonl_records_survive_unicode_line_separators(self):
        path = self.project / "review.jsonl"
        reason = "a b c\x85d"
        records = [
            {"id": "r1", "decision": "deny", "tool": "Bash", "reason": reason},
            {"id": "r2", "decision": "approve", "tool": "Read"},
        ]
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
        found = _review_records(path)
        self.assertEqual([r["id"] for r in found], ["r1", "r2"])
        self.assertEqual(found[0]["reason"], reason)

    def test_question_answer_command_follows_the_job(self):
        job_id, out = self.job(), io.StringIO()
        messages.post_from_worker(job_id, "Which file?", kind="question")
        self.assertEqual(follow(job_id, max_wait=0, out=out, window=60), 0)
        answer = next(line for line in out.getvalue().splitlines() if line.startswith("csa message"))
        self.assertIn("--follow", answer)
        self.assertIn("--from 0", answer)
        self.assertIn("--window 60", answer)

        job_id, out = self.job(), io.StringIO()
        messages.post_from_worker(job_id, "Which file?", kind="question")
        self.assertEqual(follow(job_id, max_wait=0, out=out), 0)
        answer = next(line for line in out.getvalue().splitlines() if line.startswith("csa message"))
        self.assertIn("--follow", answer)
        self.assertIn("--from 0", answer)
        self.assertNotIn("--window", answer)

    def test_failed_start_frames_the_existing_job_for_a_message_rejection(self):
        job_id = self.job()
        out = io.StringIO()
        self.assertEqual(failed_start("job is paused", out, job_id=job_id), 1)
        lines = out.getvalue().splitlines()
        self.assertIn(f"· job {job_id} · token ", lines[0])
        self.assertIn(f"· job {job_id} · token ", lines[-1])
        tokens = [re.search(r"token ([0-9a-f]{32})$", line).group(1) for line in (lines[0], lines[-1])]
        self.assertEqual(tokens[0], tokens[1])
        # An invalid id must not inject into the frame: a fresh id is minted instead.
        out = io.StringIO()
        self.assertEqual(failed_start("nope", out, job_id="bad\ninjected"), 1)
        self.assertNotIn("injected", out.getvalue())
        self.assertRegex(out.getvalue().splitlines()[0], r"· job \d{8}-\d{6}-[0-9a-f]{6} · token [0-9a-f]{32}$")

    def test_sync_wait_covers_the_runner_deadline(self):
        created = time.time() - 100
        base = dict(runtime="claude", account=None, model=None, resume_account=None,
                    resume_activity_at=None, resume_from_model=None)
        continuation = SimpleNamespace(created=created, timeout_seconds=10, resume_session="sess", **base)
        with patch("cli_subagents.jobs.read_spec", return_value=continuation):
            wait = cli._sync_wait_seconds("job1")
        expected = created + 10 + 45 * 60 - time.time() + 60
        self.assertAlmostEqual(wait, expected, delta=2)
        self.assertGreater(wait, 10 + 960)  # the old timeout+960 bound was too short

        fresh = SimpleNamespace(created=created, timeout_seconds=10, resume_session=None, **base)
        with patch("cli_subagents.jobs.read_spec", return_value=fresh):
            self.assertAlmostEqual(cli._sync_wait_seconds("job1"),
                                   created + 10 + 15 * 60 - time.time() + 60, delta=2)

    def test_sync_wait_antigravity_cache_branch_mirrors_the_runner_deadline(self):
        # Runner: queue = max(2700, ceil(cache_until - created)); deadline = created + timeout + queue.
        # The cache window dominates here, so the bound must include the full timeout on top of it.
        created = time.time() - 100
        activity = created + 3600
        cache_until = activity + 60 * 60  # resume_cache_minutes = 60
        spec = SimpleNamespace(created=created, timeout_seconds=600, resume_session="sess",
                               resume_account="acct", runtime="antigravity", account=None, model=None,
                               resume_activity_at=activity, resume_from_model=None)
        config = SimpleNamespace(failover="on-limit", default_model="",
                                 resume_cache_minutes=60, opus_resume_cache_minutes=5)
        fake_config = SimpleNamespace(runtime=lambda name: config)
        with patch("cli_subagents.jobs.read_spec", return_value=spec), \
                patch("cli_subagents.config.load_config", return_value=fake_config):
            wait = cli._sync_wait_seconds("job1")
        expected_min = created + 600 + math.ceil(cache_until - created) - time.time()
        self.assertGreaterEqual(wait, expected_min)
        self.assertAlmostEqual(wait, expected_min + 60, delta=2)  # + the grace minute

    def test_sync_run_waits_past_timeout_plus_960_for_a_continuation(self):
        job_id = self.job()
        created = time.time() - 5
        spec = SimpleNamespace(created=created, timeout_seconds=10, resume_session="sess", runtime="claude",
                               account=None, model=None, resume_account=None, resume_activity_at=None,
                               resume_from_model=None)
        seen = {}

        def wait_for(got, seconds):
            seen["seconds"] = seconds
            return {"job_id": got, "state": "done", "outcome": "success"}

        with patch("cli_subagents.cli._start", return_value={"job_id": job_id}), \
                patch("cli_subagents.jobs.read_spec", return_value=spec), \
                patch("cli_subagents.jobs.wait_for", side_effect=wait_for), \
                patch("cli_subagents.jobs.read_result",
                      return_value={"job_id": job_id, "state": "done", "outcome": "success", "result": "ok"}), \
                patch("cli_subagents.tools.summarize", return_value={}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["run", "--timeout", "10", "prompt"]), 0)
        self.assertGreater(seen["seconds"], 10 + 960)
        self.assertAlmostEqual(seen["seconds"], created + 10 + 45 * 60 - time.time() + 60, delta=3)

    def _broken_stream(self, marker):
        outer = self

        class BrokenAt:
            def __init__(self):
                self.lines = []

            def write(self, text):
                if marker in text:
                    raise BrokenPipeError("broken pipe")
                self.lines.append(text)
                return len(text)

            def flush(self):
                pass

        return BrokenAt()

    def test_result_is_claimed_only_after_the_frame_is_written(self):
        job_id = self.job()
        jobs.write_text(jobs.job_dir(job_id) / "result.md", "hello result")
        jobs.mark_pending(job_id)
        jobs.update_status(job_id, state="done", outcome="success", account="a1",
                           attempts=[{"account": "a1"}])
        self.assertTrue(jobs.is_pending(job_id))
        with self.assertRaises(BrokenPipeError):
            follow(job_id, None, 0, self._broken_stream("===== RESULT ====="))
        self.assertTrue(jobs.is_pending(job_id))  # not claimed: the frame never arrived
        out = io.StringIO()
        self.assertEqual(follow(job_id, None, 0, out), 0)
        self.assertIn("hello result", out.getvalue())
        self.assertIn("[csa] DONE", out.getvalue())
        self.assertFalse(jobs.is_pending(job_id))

    def test_question_is_marked_only_after_the_frame_is_written(self):
        job_id = self.job()
        jobs.update_status(job_id, state="running")
        question = messages.post_from_worker(job_id, "Which file?", kind="question")
        with self.assertRaises(BrokenPipeError):
            follow(job_id, None, 0, self._broken_stream("===== QUESTION ====="))
        self.assertNotIn(question["id"], messages.followed(job_id))
        out = io.StringIO()
        self.assertEqual(follow(job_id, None, 0, out), 0)
        self.assertIn("[csa] QUESTION", out.getvalue())
        self.assertIn(question["id"], messages.followed(job_id))

    def _finished_answer_job(self, answer, note=None):
        job_id = self.job()
        event = {"type": "assistant", "message": {"content": [{"type": "text", "text": answer}]}}
        (jobs.job_dir(job_id) / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
        jobs.write_text(jobs.job_dir(job_id) / "result.md", answer)
        if note is not None:
            messages.post_from_worker(job_id, note)
        jobs.update_status(job_id, state="done", outcome="success", account="a1")
        out = io.StringIO()
        follower = Follower(job_id, None, 0, out, window=60)
        follower.quiet = True
        follower.identity_shown = True
        follower.status = jobs.read_status(job_id)
        return follower, out

    def test_quiet_final_answer_is_not_echoed_as_progress(self):
        answer = "word " * 200  # 1000 chars: quiet status text caps at 600
        follower, out = self._finished_answer_job(answer)
        self.assertEqual(follower.finish(), 0)
        text = out.getvalue()
        self.assertIn("===== RESULT =====", text)
        self.assertIn("[csa] DONE", text)
        self.assertNotIn("STILL RUNNING", text)
        self.assertEqual(text.count(answer), 1)

    def test_quiet_final_answer_suppressed_with_an_outbox_note(self):
        answer = "word " * 200
        follower, out = self._finished_answer_job(answer, note="a note for the main session")
        self.assertEqual(follower.finish(), 0)
        text = out.getvalue()
        self.assertIn("STILL RUNNING", text)  # the note still goes out first
        self.assertIn("a note for the main session", text)
        self.assertNotIn(answer[:500], text)  # not even the truncated progress echo

        follower.out = io.StringIO()
        self.assertEqual(follower.finish(), 0)
        text = follower.out.getvalue()
        self.assertIn("[csa] DONE", text)
        self.assertEqual(text.count(answer), 1)
