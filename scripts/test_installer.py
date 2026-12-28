"""Parse the published commands. Never execute an install or contact a provider."""

from pathlib import Path
import shlex
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from cli_subagents.cli import build_parser


class Installer(unittest.TestCase):
    def test_codex_only_example(self):
        parser = build_parser()
        lines = (ROOT / "llms-install.md").read_text(encoding="utf-8").splitlines()
        commands = [shlex.split(line)[1:] for line in lines if line.startswith("csa ") and
                    ("--host codex" in line or line.startswith("csa doctor --runtime codex"))]
        preview, apply, doctor = map(parser.parse_args, commands)
        self.assertEqual(preview.command, "setup")
        self.assertTrue(preview.dry_run)
        self.assertFalse(apply.dry_run)
        preview.dry_run = False
        self.assertEqual(vars(preview), vars(apply))
        self.assertEqual(apply.host, ["codex"])
        self.assertEqual(apply.account, ["codex:spare=~/.codex-spare"])
        self.assertTrue(apply.no_sandbox and apply.no_context)
        self.assertEqual((doctor.command, doctor.runtime, doctor.live), ("doctor", "codex", False))

    def test_delegate_preserves_an_explicit_model_and_effort(self):
        guide = (ROOT / "commands/delegate.md").read_text(encoding="utf-8")
        examples = guide.split("`")[1::2]
        command, = [line for line in examples if line.startswith("csa run ")]
        runtime, = [line for line in examples if line == "--runtime codex"]
        options = [line for line in examples if line.startswith("--") and " " not in line]
        self.assertEqual(options, ["--account", "--model", "--effort", "--strict-pins"])
        account, model, effort, pins = options
        args = shlex.split(command.replace("<absolute path of the current project>", ".").replace("<task file>", "task.md"))
        job = build_parser().parse_args([*args[1:], *shlex.split(runtime), account, "spare", model, "chosen",
                                         effort, "high", pins])
        self.assertEqual((job.runtime, job.account), ("codex", "spare"))
        self.assertEqual((job.command, job.watch, job.access, job.prompt_file), ("run", True, "read", "task.md"))
        self.assertEqual((job.model, job.effort, job.strict_pins), ("chosen", "high", True))
        self.assertIn("strict_pins: true", examples)
