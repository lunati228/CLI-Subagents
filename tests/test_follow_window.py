import contextlib
import io
import re
import time
from pathlib import Path
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import cli, jobs, messages
from cli_subagents.follow import CodexDescriber, Follower, follow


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
