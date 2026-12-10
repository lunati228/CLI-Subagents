import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from executor_workspace import gated_executor_workspace


class ExecutorWorkspaceTests(unittest.TestCase):
    def test_creates_gate_without_touching_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project"
            project.mkdir()
            marker = project / ".agents" / "hooks.json"
            existed_before = marker.exists()
            with (
                patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}),
                patch("broker_security._AVAILABLE_TOKENS", ["a" * 32]),
            ):
                with gated_executor_workspace(
                    project_root=project,
                    objective="test objective",
                    agy_cmd="agy.exe",
                    audit_dir=project / ".test-audit",
                ) as harness:
                    workspace = harness.workspace
                    data = json.loads((workspace / ".agents" / "hooks.json").read_text())
                    command = data["codex-gemini-review-gate"]["PreToolUse"][0]["hooks"][0]["command"]
                    self.assertIn("review_gate.py", command)
                    self.assertIn("--config-b64", command)
                    self.assertEqual((workspace / "objective.txt").read_text(), "test objective")
                    self.assertTrue(harness.request_dir.is_dir())
                    self.assertTrue(harness.request_dir.is_relative_to(workspace))
                    self.assertEqual(harness.broker_path.name, "reviewed_exec.cmd")
                    self.assertEqual(harness.approval_id, "a" * 32)
            self.assertEqual(marker.exists(), existed_before)

    def test_rejects_project_root_overlapping_adapter(self):
        adapter_dir = Path(__file__).resolve().parents[1]
        repo_root = adapter_dir.parents[1]
        with self.assertRaises(ValueError):
            with gated_executor_workspace(
                project_root=repo_root,
                objective="test objective",
                agy_cmd="agy.exe",
                audit_dir=repo_root / ".test-audit",
            ):
                pass


    def test_hook_config_uses_absolute_agy_path(self):
        # AGY-17: the gate config must carry an absolute agy path, or the
        # gate's Path.resolve(strict=True) fails for a bare command name.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project"
            project.mkdir()
            fake_exe = root / "bin" / "agy.exe"
            fake_exe.parent.mkdir()
            fake_exe.write_text("fixture")
            with (
                patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}),
                patch("broker_security._AVAILABLE_TOKENS", ["b" * 32]),
                patch("shutil.which", return_value=str(fake_exe)),
            ):
                with gated_executor_workspace(
                    project_root=project,
                    objective="test objective",
                    agy_cmd="agy.exe",
                    audit_dir=project / ".test-audit",
                ) as harness:
                    data = json.loads(
                        (harness.workspace / ".agents" / "hooks.json").read_text()
                    )
                    command = data["codex-gemini-review-gate"]["PreToolUse"][0]["hooks"][0][
                        "command"
                    ]
            config_b64 = command.split("--config-b64", 1)[1].strip().strip('"')
            config = json.loads(base64.urlsafe_b64decode(config_b64))
            self.assertEqual(config["agy"], str(fake_exe.resolve()))
            self.assertTrue(Path(config["agy"]).is_absolute())


if __name__ == "__main__":
    unittest.main()
