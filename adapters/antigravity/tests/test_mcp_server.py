import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


def _install_mcp_stub() -> None:
    if "mcp.server.fastmcp" in sys.modules:
        return
    try:
        import mcp.server.fastmcp  # noqa: F401

        return
    except ImportError:
        pass

    class _FastMCP:
        def __init__(self, *args, **kwargs):
            pass

        def tool(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

        def run(self, *args, **kwargs):
            pass

    mcp_module = types.ModuleType("mcp")
    server_module = types.ModuleType("mcp.server")
    fastmcp_module = types.ModuleType("mcp.server.fastmcp")
    fastmcp_module.FastMCP = _FastMCP
    server_module.fastmcp = fastmcp_module
    mcp_module.server = server_module
    sys.modules.setdefault("mcp", mcp_module)
    sys.modules.setdefault("mcp.server", server_module)
    sys.modules.setdefault("mcp.server.fastmcp", fastmcp_module)


_install_mcp_stub()

import mcp_server


class McpServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.enforce = Mock(
            return_value={
                "overages_changed": False,
                "workspace_added": False,
                "workspace_write_added": False,
            }
        )
        self.local_patch = patch.dict(
            os.environ, {"LOCALAPPDATA": str(self.root / "local")}
        )
        self.local_patch.start()
        self.trusted_patch = patch.object(
            mcp_server, "_require_trusted_workspace", lambda *args: None
        )
        self.trusted_patch.start()

    def tearDown(self):
        self.trusted_patch.stop()
        self.local_patch.stop()
        self.temp.cleanup()

    def run_kwargs(self, **overrides):
        kwargs = {
            "prompt": "hello",
            "cwd": str(self.project),
            "model": None,
            "effort": None,
            "timeout_seconds": 60,
            "mode": "advise",
            "add_dirs": [],
            "return_mode": "full",
            "summary_max_bullets": 5,
        }
        kwargs.update(overrides)
        return kwargs

    def test_validation_precedes_bridge_settings_enforcement(self):
        # AGY-25: bad add_dirs/mode/return-mode/prompt size must be rejected
        # before enforce_bridge_settings mutates AGY settings.
        outside = self.root / "outside"
        outside.mkdir()
        cases = [
            {"add_dirs": [str(outside)]},
            {"mode": "bogus"},
            {"return_mode": "bogus"},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                self.enforce.reset_mock()
                with patch.object(
                    mcp_server, "enforce_bridge_settings", self.enforce
                ):
                    with self.assertRaises(ValueError):
                        mcp_server._run_antigravity(**self.run_kwargs(**overrides))
                self.enforce.assert_not_called()

        self.enforce.reset_mock()
        with patch.object(mcp_server, "enforce_bridge_settings", self.enforce):
            result = mcp_server._run_antigravity(
                **self.run_kwargs(
                    prompt="x" * 13000, mode="workspace", return_mode="full"
                )
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["prompt_chars"], 13000)
        self.enforce.assert_not_called()

        # AGY-33 residual: a prompt that fits pre-contract but exceeds the
        # limit once the execution contract is assembled must also be
        # rejected before settings enforcement, and prompt.md must record
        # the assembled prompt (not the pre-contract text).
        self.enforce.reset_mock()

        def fake_run(**_kwargs):
            return {
                "exit_status": 0,
                "raw_output": "ANSWER",
                "output": "ANSWER",
                "backend": "pty",
                "used_cli_model_flag": False,
                "used_settings_model_fallback": False,
                "args_shape": [],
                "prompt_chars": 9999,
                "execution_prompt": "SHOULD NOT RUN",
            }

        with (
            patch.object(mcp_server, "enforce_bridge_settings", self.enforce),
            patch.object(
                mcp_server,
                "detect_capabilities",
                return_value={"backend_recommendation": "pty"},
            ),
            patch.object(
                mcp_server, "_load_model_catalog", return_value={"models": [], "warnings": []}
            ),
            patch.object(mcp_server, "run_agy_print", side_effect=fake_run),
        ):
            result = mcp_server._run_antigravity(
                **self.run_kwargs(
                    prompt="x" * 11800, mode="workspace", return_mode="full"
                )
            )
        self.assertFalse(result["ok"])
        self.assertGreater(result["prompt_chars"], mcp_server.MAX_PROMPT_CHARS)
        self.enforce.assert_not_called()
        recorded = Path(result["run_dir"]) / "prompt.md"
        recorded_text = recorded.read_text(encoding="utf-8")
        self.assertEqual(len(recorded_text), result["prompt_chars"])
        self.assertIn("Mandatory terminal execution contract", recorded_text)

    def test_unsupported_model_or_effort_flag_rejected_before_settings_file_changes(self):
        # AGY-25 residual: capability/flag rejection must happen before
        # enforce_bridge_settings, so a new trusted cwd is not persisted on a
        # delegation that is then refused for an unsupported flag.
        settings = self.root / "settings.json"
        settings.write_text('{"trustedWorkspaces": []}\n', encoding="utf-8")
        before = settings.read_bytes()
        fake_caps = {
            "backend_recommendation": "pty",
            "supports": {"model_flag": False, "effort_flag": False},
        }
        for overrides in ({"model": "unsupported-model"}, {"effort": "high"}):
            with self.subTest(overrides=overrides):
                with (
                    patch.object(mcp_server, "SETTINGS_PATH", settings),
                    patch.object(mcp_server, "detect_capabilities", return_value=fake_caps),
                    patch.object(
                        mcp_server, "_load_model_catalog", return_value={"models": [], "warnings": []}
                    ),
                ):
                    with self.assertRaises(RuntimeError):
                        mcp_server._run_antigravity(**self.run_kwargs(**overrides))
                self.assertEqual(settings.read_bytes(), before)

    def test_prune_only_finished_runs_and_tolerates_vanishing_dirs(self):
        # AGY-28: active (unfinished) run dirs must survive pruning, and a
        # dir vanishing between listing and stat() must not crash pruning.
        runs_root = self.root / "runs"
        runs_root.mkdir()
        finished = []
        for index in range(6):
            run_dir = runs_root / f"finished-{index}"
            run_dir.mkdir()
            (run_dir / "meta.json").write_text("{}")
            stamp = 1_700_000_000 + index * 100
            os.utime(run_dir, (stamp, stamp))
            finished.append(run_dir)
        import time as _time

        active = []
        for index in range(2):
            run_dir = runs_root / f"active-{index}"
            run_dir.mkdir()
            stamp = _time.time() - 3600
            os.utime(run_dir, (stamp, stamp))
            active.append(run_dir)
        # AGY-28 residual: meta-less dirs older than 7 days are crashed
        # leftovers and prunable; younger meta-less dirs are kept.
        crashed_old = runs_root / "crashed-old"
        crashed_old.mkdir()
        stamp = _time.time() - 8 * 86400
        os.utime(crashed_old, (stamp, stamp))
        crashed_young = runs_root / "crashed-young"
        crashed_young.mkdir()
        stamp = _time.time() - 86400
        os.utime(crashed_young, (stamp, stamp))

        mcp_server._prune_old_runs(runs_root, retain=3)

        self.assertFalse(crashed_old.exists())
        self.assertTrue(crashed_young.is_dir())
        for run_dir in active:
            self.assertTrue(run_dir.is_dir(), run_dir)
        survivors = {path.name for path in finished if path.exists()}
        self.assertEqual(
            survivors, {path.name for path in finished[-3:]}
        )

        class _FakeMeta:
            def __init__(self, finished_flag):
                self._finished = finished_flag

            def is_file(self):
                return self._finished

        class _FakeRun:
            def __init__(self, name, parent, mtime=None, vanish=False):
                self.name = name
                self._parent = types.SimpleNamespace(parent=parent)
                self._mtime = mtime
                self._vanish = vanish

            def is_dir(self):
                return True

            def is_symlink(self):
                return False

            def resolve(self):
                return self._parent

            def stat(self):
                if self._vanish:
                    raise FileNotFoundError(self.name)
                return types.SimpleNamespace(st_mtime=self._mtime)

            def __truediv__(self, _other):
                return _FakeMeta(True)

        resolved_root = runs_root.resolve()
        gone = _FakeRun("gone-finished", resolved_root, vanish=True)
        old = _FakeRun("old-finished", resolved_root, mtime=100.0)
        new = _FakeRun("new-finished", resolved_root, mtime=200.0)
        rmtree = Mock()
        with (
            patch.object(Path, "iterdir", return_value=[gone, old, new]),
            patch.object(mcp_server.shutil, "rmtree", rmtree),
        ):
            mcp_server._prune_old_runs(runs_root, retain=1)
        rmtree.assert_called_once()
        self.assertIs(rmtree.call_args.args[0], old)

    def test_fully_assembled_prompt_length_is_recorded(self):
        # AGY-33: mcp_server passes its prompt limit into the adapter and
        # records the contract-inclusive assembled prompt.
        captured = {}

        def fake_run(**kwargs):
            captured.update(kwargs)
            return {
                "exit_status": 0,
                "raw_output": "ANSWER",
                "output": "ANSWER",
                "backend": "pty",
                "used_cli_model_flag": False,
                "used_settings_model_fallback": False,
                "args_shape": [],
                "prompt_chars": 11999,
                "execution_prompt": "ASSEMBLED WITH CONTRACT",
            }

        fake_catalog = {"models": [], "warnings": []}
        with (
            patch.object(mcp_server, "enforce_bridge_settings", self.enforce),
            patch.object(
                mcp_server,
                "detect_capabilities",
                return_value={"backend_recommendation": "pty"},
            ),
            patch.object(mcp_server, "_load_model_catalog", return_value=fake_catalog),
            patch.object(mcp_server, "run_agy_print", side_effect=fake_run),
        ):
            result = mcp_server._run_antigravity(
                **self.run_kwargs(prompt="hi", mode="workspace")
            )
        self.enforce.assert_called_once()
        self.assertEqual(captured["max_prompt_chars"], mcp_server.MAX_PROMPT_CHARS)
        self.assertEqual(result["prompt_chars"], 11999)
        prompt_record = Path(result["run_dir"]) / "prompt.md"
        self.assertEqual(prompt_record.read_text(encoding="utf-8"), "ASSEMBLED WITH CONTRACT")

    def test_smoke_test_requires_exact_sentinel_and_success_exit(self):
        # AGY-34: smoke success needs the full output to be exactly MCP_OK
        # (cleaned) plus a success exit status.
        cases = [
            ("MCP_OK", 0, True),
            ("  MCP_OK\r\n", 0, True),
            ("\x1b]0;title\x1b\\MCP_OK", 0, True),
            ("The sentinel is MCP_OK", 0, False),
            ("MCP_OK\nextra detail", 0, False),
            ("MCP_OK", 1, False),
            ("", 0, False),
        ]
        for output, exit_status, expected_ok in cases:
            with self.subTest(output=output, exit_status=exit_status):
                captured = {}

                def fake_run(**kwargs):
                    captured.update(kwargs)
                    return {
                        "ok": exit_status == 0 and bool(output.strip()),
                        "exit_status": exit_status,
                        "output": output,
                        "warnings": [],
                    }

                with patch.object(mcp_server, "_run_antigravity", side_effect=fake_run):
                    result = mcp_server.antigravity_smoke_test(str(self.project))
                self.assertEqual(captured["return_mode"], "full")
                self.assertIs(result["ok"], expected_ok)


    def test_smoke_failure_sets_on_disk_meta_ok_false(self):
        # AGY-34 residual: sentinel failure must rewrite meta.json ok=false,
        # not just flip the returned dict.
        import json

        run_dir = self.root / "smoke-run"
        run_dir.mkdir()
        (run_dir / "meta.json").write_text(
            json.dumps({"ok": True, "warnings": [], "exit_status": 0})
        )

        def fake_run(**_kwargs):
            return {
                "ok": True,
                "exit_status": 0,
                "output": "something else entirely",
                "warnings": [],
                "run_dir": str(run_dir),
            }

        with patch.object(mcp_server, "_run_antigravity", side_effect=fake_run):
            result = mcp_server.antigravity_smoke_test(str(self.project))
        self.assertFalse(result["ok"])
        disk_meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertIs(disk_meta["ok"], False)
        self.assertTrue(
            any("MCP_OK" in warning for warning in disk_meta.get("warnings", []))
        )

        (run_dir / "meta.json").write_text(
            json.dumps({"ok": True, "warnings": [], "exit_status": 0})
        )

        def fake_ok_run(**_kwargs):
            return {
                "ok": True,
                "exit_status": 0,
                "output": "MCP_OK",
                "warnings": [],
                "run_dir": str(run_dir),
            }

        with patch.object(mcp_server, "_run_antigravity", side_effect=fake_ok_run):
            result = mcp_server.antigravity_smoke_test(str(self.project))
        self.assertTrue(result["ok"])
        disk_meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertIs(disk_meta["ok"], True)

    def _run_with_fake_output(self, output, exit_status=0, return_mode="full"):
        def fake_run(**_kwargs):
            return {
                "exit_status": exit_status,
                "raw_output": output,
                "output": output,
                "backend": "pty",
                "used_cli_model_flag": False,
                "used_settings_model_fallback": False,
                "args_shape": [],
                "prompt_chars": 10,
                "execution_prompt": "x",
            }

        with (
            patch.object(mcp_server, "enforce_bridge_settings", self.enforce),
            patch.object(
                mcp_server,
                "detect_capabilities",
                return_value={"backend_recommendation": "pty"},
            ),
            patch.object(mcp_server, "_load_model_catalog", return_value={"models": [], "warnings": []}),
            patch.object(mcp_server, "run_agy_print", side_effect=fake_run),
        ):
            return mcp_server._run_antigravity(
                **self.run_kwargs(mode="workspace", return_mode=return_mode)
            )

    def test_successful_answer_mentioning_failure_phrases_stays_success(self):
        # AGY-24: substring scan of whole answer must not fail a good answer.
        output = (
            "SUMMARY: When signed out, the app shows 'authentication required'.\n"
            "DETAILS: The quota message 'resource exhausted' and 'baseline model quota reached' "
            "appear only in this explanation of the error screen."
        )
        result = self._run_with_fake_output(output, exit_status=0)
        self.assertTrue(result["ok"], result.get("warnings"))

    def test_diagnostic_only_output_still_fails(self):
        # AGY-24: a sole diagnostic-format output (stderr merged, exit 0) is a failure.
        for output in (
            "authentication required",
            "authentication required.",
            "Authentication required!",
            "RESOURCE EXHAUSTED.",
            "jetski: no output produced - a tool required permission",
            # AGY-24 residual: the jetski diagnostic is a failure even when
            # trailing lines follow it.
            "jetski: no output produced - a tool required permission\nextra diagnostic line",
        ):
            with self.subTest(output=output):
                result = self._run_with_fake_output(output, exit_status=0)
                self.assertFalse(result["ok"])

    def test_diagnostic_phrase_inside_answer_with_punctuation_stays_success(self):
        # AGY-24 residual: punctuation tolerance is whole-output only.
        result = self._run_with_fake_output(
            "Authentication required! This sentence explains the sign-in screen.",
            exit_status=0,
        )
        self.assertTrue(result["ok"], result.get("warnings"))

    def test_none_exitstatus_is_never_ok(self):
        # AGY-21: None exit must fail even with answer text.
        result = self._run_with_fake_output("ANSWER", exit_status=None)
        self.assertFalse(result["ok"])

    def test_summary_parse_on_original_text_with_sharp_s(self):
        # AGY-31: upper() indices shift after ß (ß -> SS); parse on original.
        output = "Straße\nSUMMARY: short answer\nDETAILS: long details here"
        self.assertEqual(mcp_server._extract_summary(output), "short answer")

    def test_summary_fallback_caps_chars_not_only_lines(self):
        # AGY-31: fallback must cap total characters.
        output = "\n".join(["x" * 5000] + [f"line {i}" for i in range(20)])
        summary = mcp_server._extract_summary(output)
        self.assertLessEqual(len(summary), mcp_server.SUMMARY_FALLBACK_MAX_CHARS)

    def test_summary_section_branch_is_char_capped(self):
        # AGY-31 residual: SUMMARY/pre-DETAILS branches cap by chars too.
        output = "SUMMARY: " + "s" * 15000 + "\nDETAILS: body"
        summary = mcp_server._extract_summary(output)
        self.assertLessEqual(len(summary), mcp_server.SUMMARY_FALLBACK_MAX_CHARS)
        pre_details = "p" * 15000 + "\nDETAILS: body"
        summary2 = mcp_server._extract_summary(pre_details)
        self.assertLessEqual(len(summary2), mcp_server.SUMMARY_FALLBACK_MAX_CHARS)
        result = self._run_with_fake_output(output, exit_status=0, return_mode="file_summary")
        self.assertLessEqual(len(result["output"]), mcp_server.SUMMARY_FALLBACK_MAX_CHARS)
        self.assertTrue(result["output_truncated"])

    def test_output_truncated_from_actual_lengths(self):
        # AGY-31: output_truncated reflects actual shortening, not mode alone.
        result = self._run_with_fake_output("ANSWER", exit_status=0, return_mode="file_summary")
        self.assertEqual(result["output"], "ANSWER")
        self.assertFalse(result["output_truncated"])
        long_output = "SUMMARY: brief\nDETAILS: " + "detail " * 100
        result2 = self._run_with_fake_output(long_output, exit_status=0, return_mode="file_summary")
        self.assertTrue(result2["output_truncated"])
        result3 = self._run_with_fake_output(long_output, exit_status=0, return_mode="full")
        self.assertFalse(result3["output_truncated"])


if __name__ == "__main__":
    unittest.main()
