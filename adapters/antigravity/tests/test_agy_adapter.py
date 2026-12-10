import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import agy_adapter
import approved_exec
from hook_command import hook_command
from agy_adapter import _with_execution_contract, run_agy_print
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
        # AGY-18: the execution contract names the shell explicitly.
        self.assertIn(approved_exec.approved_shell_name(), contract)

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


    def test_agy_cmd_resolved_to_absolute_via_path(self):
        # AGY-17: a bare AGY_CMD must become the absolute PATH-resolved
        # executable so the review gate's strict resolve() succeeds.
        with tempfile.TemporaryDirectory() as temp:
            fake_exe = Path(temp) / "agy.exe"
            fake_exe.write_text("fixture")
            with (
                patch.dict(os.environ, {"AGY_CMD": "agy"}),
                patch.object(capabilities.shutil, "which", return_value=str(fake_exe)),
            ):
                self.assertEqual(capabilities._agy_cmd(), str(fake_exe.resolve()))
            with (
                patch.dict(os.environ, {"AGY_CMD": "agy-missing-name"}),
                patch.object(capabilities.shutil, "which", return_value=None),
            ):
                self.assertEqual(capabilities._agy_cmd(), "agy-missing-name")

    def test_fully_assembled_prompt_validated_before_launch(self):
        # AGY-33: the execution contract is appended inside run_agy_print, so
        # the size limit must be re-checked on the assembled prompt and the
        # assembled length/text recorded before anything launches.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()

            @contextmanager
            def fake_harness(**_kwargs):
                yield types.SimpleNamespace(
                    workspace=root / "harness",
                    request_dir=root / "requests",
                    broker_path=root / "reviewed_exec.cmd",
                    approval_id="a" * 32,
                )

            caps = {"agy_cmd": "agy", "supports": {"model_flag": False, "effort_flag": False}}
            launched = Mock(return_value=(0, "done"))
            with (
                patch.object(agy_adapter, "gated_executor_workspace", fake_harness),
                patch.object(agy_adapter, "run_pty", launched),
            ):
                result = run_agy_print(
                    prompt="hello",
                    cwd=root,
                    model=None,
                    effort=None,
                    timeout="60s",
                    wall_timeout_seconds=90,
                    add_dirs=[],
                    audit_dir=root / "audit",
                    capabilities=caps,
                    max_prompt_chars=12000,
                )
            launched.assert_called_once()
            self.assertIn("Mandatory terminal execution contract", result["execution_prompt"])
            self.assertEqual(result["prompt_chars"], len(result["execution_prompt"]))
            self.assertGreater(result["prompt_chars"], len("hello"))
            print_arg = launched.call_args.args[0][-2]
            self.assertTrue(print_arg.startswith("--print="))
            self.assertIn("Mandatory terminal execution contract", print_arg)

            launched.reset_mock()
            with (
                patch.object(agy_adapter, "gated_executor_workspace", fake_harness),
                patch.object(agy_adapter, "run_pty", launched),
            ):
                with self.assertRaises(ValueError):
                    run_agy_print(
                        prompt="x" * 12000,
                        cwd=root,
                        model=None,
                        effort=None,
                        timeout="60s",
                        wall_timeout_seconds=90,
                        add_dirs=[],
                        audit_dir=root / "audit",
                        capabilities=caps,
                        max_prompt_chars=12000,
                    )
            launched.assert_not_called()

    def test_live_probe_none_exit_is_never_ok(self):
        # AGY-21: CAPABILITY_OK text with exit None must not count as ok.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            with (
                patch.object(capabilities, "_run_subprocess", return_value=(None, "CAPABILITY_OK")),
                patch.object(capabilities, "run_pty", return_value=(None, "CAPABILITY_OK")),
            ):
                result = capabilities._probe_live(root, 30)
            self.assertFalse(result["direct_stdout"]["ok"])
            self.assertFalse(result["pty"]["ok"])

    def test_hook_command_rejects_shell_significant_chars(self):
        # AGY-30 + residual: mirror GATE-31 SHELL_SIGNIFICANT (incl comma)
        # plus apostrophe and parentheses, which bootstrap already rejected
        # for bridge paths but hook args/broker paths did not.
        for bad_char in ('&', '|', '^', '%', '<', '>', ',', ';', '$', '`', "'", '(', ')'):
            with self.subTest(bad_char=bad_char):
                with self.assertRaises(ValueError):
                    hook_command([f"C:\\tools\\a{bad_char}b\\python.exe", "gate"])
        self.assertIn("gate", hook_command([r"C:\tools\bridge\python.exe", "gate"]))

    def test_broker_path_with_shell_metachars_rejected(self):
        # AGY-30: broker path is interpolated unquoted into the terminal command.
        for bad in (Path(r"C:\tools\a&b\reviewed_exec.cmd"), Path(r"C:\tools\a|b\reviewed_exec.cmd"), Path(r"C:\tools\a%b\reviewed_exec.cmd"), Path(r"C:\Bob's\reviewed_exec.cmd"), Path(r"C:\tools\a(b)\reviewed_exec.cmd")):
            with self.subTest(bad=str(bad)):
                with self.assertRaises(ValueError):
                    _with_execution_contract(
                        "Task",
                        project_root=Path(r"C:\Project\Example"),
                        request_dir=Path(r"C:\Project\Example\.requests"),
                        broker_path=bad,
                        approval_id="a" * 32,
                    )


    def test_capabilities_ignore_flags_and_version_on_nonzero_exit(self):
        # AGY-21 remnant: partial output from a timed-out (124) or otherwise
        # failed --help/--version probe must not be trusted as capabilities.
        help_text = "  --model <name>\n  --print <prompt>\nAvailable subcommands:\n  models  list\n"
        for exit_status in (124, 1, None):
            with self.subTest(exit_status=exit_status):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp).resolve()

                    def fake_sub(argv, cwd, timeout):
                        if "--version" in argv:
                            return exit_status, "agy 9.9-partial\n"
                        return exit_status, help_text

                    with patch.object(capabilities, "_run_subprocess", side_effect=fake_sub):
                        result = capabilities.detect_capabilities(root, use_cache=False)
                self.assertIsNone(result["agy_version"])
                self.assertEqual(result["flags"], [])
                self.assertEqual(result["subcommands"], [])
                self.assertFalse(result["supports"]["model_flag"])
                self.assertFalse(result["supports"]["models_subcommand"])


if __name__ == "__main__":
    unittest.main()
