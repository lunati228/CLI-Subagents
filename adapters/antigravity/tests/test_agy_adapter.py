import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from agy_adapter import _with_execution_contract
import capabilities


class AgyAdapterTests(unittest.TestCase):
    def test_execution_contract_uses_valid_json_and_forward_slash_broker(self):
        contract = _with_execution_contract(
            "Task",
            project_root=Path(r"C:\Project\Example"),
            request_dir=Path(r"C:\Project\Example\.requests"),
            broker_path=Path(r"C:\Users\Example\.codex\tools\bridge\reviewed_exec.cmd"),
            approval_id="a" * 32,
        )
        objects = re.findall(r"`(\{[^`]+\})`", contract)
        self.assertEqual(len(objects), 1)
        value = json.loads(objects[0])
        self.assertEqual(value["cwd"], r"C:\Project\Example")
        self.assertIn(
            "C:/Users/Example/.codex/tools/bridge/reviewed_exec.cmd " + "a" * 32,
            contract,
        )

    def test_live_capability_probe_uses_plan_mode_and_deny_all_hook_workspace(self):
        # AGY-13: live capability probes must run inside a temporary deny-all hook workspace with --mode=plan.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            seen = []

            def fake_sub(argv, cwd, timeout):
                seen.append(("sub", list(argv), Path(cwd).resolve(), (Path(cwd) / ".agents" / "hooks.json").is_file()))
                return 0, "CAPABILITY_OK"

            def fake_pty(argv, cwd, timeout):
                seen.append(("pty", list(argv), Path(cwd).resolve(), (Path(cwd) / ".agents" / "hooks.json").is_file()))
                return 0, "CAPABILITY_OK"

            with (
                patch.object(capabilities, "_run_subprocess", side_effect=fake_sub),
                patch.object(capabilities, "run_pty", side_effect=fake_pty),
            ):
                result = capabilities._probe_live(root, 30)
            self.assertTrue(result["direct_stdout"]["ok"])
            self.assertTrue(result["pty"]["ok"])
            self.assertEqual(len(seen), 2)
            for _kind, argv, probe_cwd, has_hook in seen:
                self.assertIn("--mode=plan", argv)
                self.assertNotEqual(probe_cwd, root)
                self.assertTrue(probe_cwd.is_relative_to(root))
                self.assertTrue(has_hook)


if __name__ == "__main__":
    unittest.main()
