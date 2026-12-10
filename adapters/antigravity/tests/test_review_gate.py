from pathlib import Path
import json
import stat
import tempfile
import types
import unittest
from unittest.mock import patch

import approved_exec
import broker_security
from review_gate import (
    _is_exact_request_write,
    _load_broker_request,
    action_digest,
    deterministic_decision,
    parse_hook_input,
)


class ReviewGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()

    def tearDown(self):
        self.temp.cleanup()

    def payload(self, name, args=None):
        return {"toolCall": {"name": name, "args": args or {}}}

    def test_rejects_oversized_input(self):
        with self.assertRaises(ValueError):
            parse_hook_input(b"x" * (256 * 1024 + 1))

    def test_digest_is_stable_across_key_order(self):
        left = {"name": "run_command", "args": {"b": 2, "a": 1}}
        right = {"args": {"a": 1, "b": 2}, "name": "run_command"}
        self.assertEqual(action_digest(left), action_digest(right))

    def test_allows_workspace_read(self):
        path = str(self.root / "README.md")
        self.assertEqual(
            deterministic_decision(self.payload("read_file", {"path": path}), self.root)[0],
            "allow",
        )

    def test_denies_outside_workspace_read(self):
        outside = str(self.root.parent / "secret.txt")
        self.assertEqual(
            deterministic_decision(self.payload("read_file", {"path": outside}), self.root)[0],
            "deny",
        )

    def test_denies_relative_traversal_write(self):
        result = deterministic_decision(
            self.payload("write_to_file", {"TargetFile": "..\\outside.txt", "CodeContent": "x"}),
            self.root,
        )
        self.assertEqual(result[0], "deny")

    def test_does_not_treat_file_content_as_a_path(self):
        target = str(self.root / "src" / "example.py")
        result = deterministic_decision(
            self.payload(
                "write_to_file",
                {"TargetFile": target, "CodeContent": "text mentioning C:\\outside\\file"},
            ),
            self.root,
        )
        self.assertEqual(result[0], "allow")

    def test_denies_agent_configuration_target(self):
        target = str(self.root / ".agents" / "hooks.json")
        self.assertEqual(
            deterministic_decision(self.payload("write_file", {"path": target}), self.root)[0],
            "deny",
        )

    def test_only_exact_leased_request_file_gets_write_exception(self):
        request = self.root / ".codex-agy-executor-test" / "command-requests" / (
            "a" * 32 + ".json"
        )
        request.parent.mkdir(parents=True)
        exact = self.payload("write_to_file", {"TargetFile": str(request)})["toolCall"]
        neighbor = self.payload(
            "write_to_file", {"TargetFile": str(request.with_name("other.json"))}
        )["toolCall"]
        self.assertTrue(
            _is_exact_request_write(
                exact, request_path=request, project_root=self.root
            )
        )
        self.assertFalse(
            _is_exact_request_write(
                neighbor, request_path=request, project_root=self.root
            )
        )

    def test_denies_resolved_symlink_alias_to_agent_configuration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            protected = root / ".git"
            protected.mkdir()
            alias = root / "ordinary-looking-directory"
            try:
                alias.symlink_to(protected, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"directory symlinks unavailable: {exc}")
            target = alias / "config"
            result = deterministic_decision(
                self.payload("write_file", {"path": str(target)}), root
            )
            self.assertEqual(result[0], "deny")

    def test_command_requires_model_review(self):
        self.assertIsNone(
            deterministic_decision(
                self.payload("run_command", {"CommandLine": "npm test"}), self.root
            )
        )

    def test_denies_encoded_command(self):
        result = deterministic_decision(
            self.payload("run_command", {"CommandLine": "powershell -EncodedCommand AAA"}),
            self.root,
        )
        self.assertEqual(result[0], "deny")

    def test_denies_credential_store(self):
        target = r"C:\Users\Example\.ssh\id_ed25519"
        result = deterministic_decision(self.payload("read_file", {"path": target}), self.root)
        self.assertEqual(result[0], "deny")

    def test_allows_ordinary_workspace_write(self):
        target = str(self.root / "src" / "example.py")
        result = deterministic_decision(self.payload("write_file", {"path": target}), self.root)
        self.assertEqual(result[0], "allow")

    def test_denies_write_to_active_adapter_even_inside_project_root(self):
        adapter_dir = Path(__file__).resolve().parents[1]
        repo_root = adapter_dir.parents[1]
        gate_file = adapter_dir / "review_gate.py"
        result = deterministic_decision(
            self.payload("write_file", {"path": str(gate_file)}), repo_root
        )
        self.assertEqual(result[0], "deny")

    def test_denies_write_to_active_python_runtime(self):
        import sys

        py_root = Path(sys.prefix).resolve()
        target = py_root / "Lib" / "sitecustomize.py"
        result = deterministic_decision(
            self.payload("write_file", {"path": str(target)}), py_root
        )
        self.assertEqual(result[0], "deny")

    def test_broker_request_rejects_bypass_sandbox_and_passes_timeout(self):
        # AGY-3: outer run_command BypassSandbox / unknown flags must be rejected and real timeout passed.
        broker = self.root / "reviewed_exec.cmd"
        broker.write_text("@echo off\n", encoding="utf-8")
        req_dir = self.root / "requests"
        req_dir.mkdir()
        aid = "a" * 32
        (req_dir / f"{aid}.json").write_text(
            json.dumps({"cwd": str(self.root), "command": "echo hi", "timeout_seconds": 120}),
            encoding="utf-8",
        )
        cfg = {"broker_path": str(broker), "approval_id": aid, "request_dir": str(req_dir)}
        bypass_call = {
            "name": "run_command",
            "args": {"CommandLine": f"{broker} {aid}", "BypassSandbox": True},
        }
        with self.assertRaises(ValueError):
            _load_broker_request(bypass_call, cfg, self.root)
        ok_call = {"name": "run_command", "args": {"CommandLine": f"{broker} {aid}"}}
        _raw, _parsed, synthetic = _load_broker_request(ok_call, cfg, self.root)
        self.assertEqual(synthetic["args"].get("TimeoutSeconds"), 120)
        # AGY-18: reviewer input names the shell the broker will execute under.
        self.assertEqual(
            synthetic["args"].get("Shell"), approved_exec.approved_shell_name()
        )

    def test_broker_request_rejects_symlinked_request_file(self):
        # AGY-16: the original request entry is checked, not a resolved target.
        broker = self.root / "reviewed_exec.cmd"
        broker.write_text("@echo off\n", encoding="utf-8")
        req_dir = self.root / "requests"
        req_dir.mkdir()
        aid = "a" * 32
        (req_dir / f"{aid}.json").write_text(
            json.dumps({"cwd": str(self.root), "command": "echo hi", "timeout_seconds": 120}),
            encoding="utf-8",
        )
        cfg = {"broker_path": str(broker), "approval_id": aid, "request_dir": str(req_dir)}
        ok_call = {"name": "run_command", "args": {"CommandLine": f"{broker} {aid}"}}
        fake = types.SimpleNamespace(
            st_mode=stat.S_IFLNK | 0o777,
            st_dev=1,
            st_ino=2,
            st_size=10,
            st_file_attributes=0,
        )
        with patch.object(broker_security.os, "lstat", return_value=fake):
            with self.assertRaises(ValueError):
                _load_broker_request(ok_call, cfg, self.root)

    def test_broad_content_reads_require_review(self):
        # AGY-5: recursive/glob content searches must not auto-approve.
        self.assertIsNone(
            deterministic_decision(
                self.payload("grep_search", {"SearchPath": str(self.root)}), self.root
            )
        )
        self.assertIsNone(
            deterministic_decision(
                self.payload("search_files", {"path": str(self.root)}), self.root
            )
        )
        self.assertIsNone(
            deterministic_decision(
                self.payload("read_many_files", {"paths": [str(self.root / "*.txt")]}), self.root
            )
        )

    def test_denies_extended_secret_and_host_config_paths(self):
        # AGY-6: align secret/host-config deny classes with core gate.
        for rel in (".npmrc", ".pypirc", "credentials.json", "id_rsa", ".claude/settings.json", ".mcp.json", "opencode.json"):
            with self.subTest(rel=rel):
                target = str(self.root / rel)
                result = deterministic_decision(self.payload("write_file", {"path": target}), self.root)
                self.assertEqual(result[0], "deny")

    def test_denies_windows_network_and_device_paths_before_resolve(self):
        # AGY-7: reject UNC/device paths lexically before calling Path.resolve().
        for unc in (r"\\attacker\share\file.txt", r"\\?\UNC\attacker\share\file.txt", r"\??\UNC\attacker\share"):
            with self.subTest(unc=unc):
                with patch.object(Path, "resolve", side_effect=AssertionError("must not resolve UNC/device path")):
                    result = deterministic_decision(self.payload("read_file", {"path": unc}), self.root)
                self.assertEqual(result[0], "deny")

    def test_write_content_secret_like_text_is_not_a_secret_target(self):
        # AGY-23: serialized content (e.g. `.keys()`, ".key" literals) must not deny an ordinary write.
        target = str(self.root / "src" / "example.py")
        content = "sorted(config.keys())\nopen('app.key')\nopen('.env')\npath = '/.ssh/id_rsa'\n"
        result = deterministic_decision(
            self.payload("write_to_file", {"TargetFile": target, "CodeContent": content}),
            self.root,
        )
        self.assertEqual(result[0], "allow")

    def test_secret_bearing_command_text_still_denied(self):
        # AGY-23: command semantics stay scanned — secret paths in run_command text deny.
        for cmd in ("cat ~/.ssh/id_rsa", "type .env", "copy secret.key out.txt", "powershell -EncodedCommand AAA"):
            with self.subTest(cmd=cmd):
                result = deterministic_decision(
                    self.payload("run_command", {"CommandLine": cmd}), self.root
                )
                self.assertEqual(result[0], "deny")

    def test_scan_denies_secret_values_under_variant_and_nested_path_keys(self):
        # AGY-23 residual: deterministic deny must reach target/file/filename/
        # workingdirectory-style keys and nested dicts, not only known path
        # keys and top-level "path"-containing keys. Unknown tools would
        # otherwise fall through to reviewer (None), not a deny.
        probes = [
            ("custom_tool", {"target": ".env"}),
            ("custom_tool", {"file": ".env"}),
            ("custom_tool", {"filename": "secret.key"}),
            ("custom_tool", {"input": {"path": ".env"}}),
            ("custom_tool", {"input": {"target": ".env"}}),
            ("custom_tool", {"input": {"nested": {"file": ".env"}}}),
            ("custom_tool", {"paths": [".env"]}),
            ("custom_tool", {"TargetFile": str(self.root / ".env")}),
            ("run_command", {"CommandLine": "npm test", "WorkingDirectory": str(self.root / ".env")}),
            ("run_command", {"CommandLine": "npm test", "input": {"WorkingDirectory": ".env"}}),
            ("custom_tool", {"working_directory": str(self.root / ".ssh" / "id_rsa")}),
        ]
        for name, args in probes:
            with self.subTest(name=name, args=args):
                result = deterministic_decision(self.payload(name, args), self.root)
                self.assertIsNotNone(result)
                self.assertEqual(result[0], "deny")

    def test_scan_excludes_nested_content_fields_while_allowing_ordinary_content(self):
        # AGY-23 residual: content fields (bodies/prompts/descriptions and
        # the mirrored core CONTENT_KEYS) stay unscanned at any depth, so
        # ordinary content goes to the reviewer, not a deterministic deny.
        for name, args in (
            ("custom_tool", {"description": "mentions .env and /.ssh/id_rsa", "prompt": "summarize the .env setup"}),
            ("custom_tool", {"input": {"prompt": ".env", "body": "secret.key"}}),
            ("custom_tool", {"input": {"description": ".env"}, "path": str(self.root / "README.md")}),
            ("run_command", {"CommandLine": "npm test", "ToolSummary": "mentions .env"}),
            ("run_command", {"CommandLine": "npm test", "ToolAction": "reads .env"}),
        ):
            with self.subTest(name=name, args=args):
                self.assertIsNone(deterministic_decision(self.payload(name, args), self.root))
        # Ordinary write content mentioning secrets stays allowed (not denied).
        target = str(self.root / "src" / "example.py")
        result = deterministic_decision(
            self.payload("write_to_file", {"TargetFile": target, "CodeContent": "open('.env')"}),
            self.root,
        )
        self.assertEqual(result[0], "allow")

    def test_unknown_tools_deny_command_shaped_and_bare_secret_values(self):
        # L-3 (round 2): a non-listed tool must not smuggle a command or a
        # bare secret path past the gate under arbitrary argument names.
        probes = [
            # (a) command text under non-listed tool names / nested args
            ("execute_custom", {"CommandLine": "cat ~/.ssh/id_rsa"}),
            ("execute_custom", {"command": "type .env"}),
            ("call_mcp_tool", {"arguments": {"CommandLine": "copy secret.key out.txt"}}),
            ("execute_custom", {"script": "cat cert.pem"}),
            ("execute_custom", {"command": "powershell -EncodedCommand AAA"}),
            ("execute_custom", {"input": "run cat ~/.ssh/id_rsa"}),
            # (b) command line nested under a content-word key
            ("custom_tool", {"prompt": "run cat ~/.ssh/id_rsa"}),
            ("custom_tool", {"input": {"prompt": "cat .env"}}),
            # (c) path-shaped keys that also contain a content word
            ("custom_tool", {"contentPath": ".env"}),
            ("custom_tool", {"input": {"contentPath": "secret.key"}}),
            ("custom_tool", {"promptPath": "~/.ssh/id_rsa"}),
            # bare secret path under an arbitrary non-content key
            ("execute_custom", {"input": "~/.ssh/id_rsa"}),
        ]
        for name, args in probes:
            with self.subTest(name=name, args=args):
                result = deterministic_decision(self.payload(name, args), self.root)
                self.assertIsNotNone(result)
                self.assertEqual(result[0], "deny")

    def test_unknown_tool_prose_secret_mentions_go_to_review(self):
        # L-3: ordinary prose mentioning secrets is a weak hit only -- it
        # routes to the reviewer (None), never a deterministic deny. Only
        # command-shaped values (known verb first, or a command segment
        # after a shell separator) and bare secret paths deny.
        probes = [
            ("delegate", {"prompt": "Please review how the project documents its .env file and summarize the setup."}),
            ("delegate", {"prompt": "Summarize the .env and id_rsa handling described in the README."}),
            ("execute_custom", {"input": "Please summarize the .env documentation for the team."}),
            ("custom_tool", {"description": "mentions .env and /.ssh/id_rsa"}),
        ]
        for name, args in probes:
            with self.subTest(name=name, args=args):
                self.assertIsNone(deterministic_decision(self.payload(name, args), self.root))

    def test_unknown_tool_deep_and_nested_command_danger_denies(self):
        # L-3 (round 3): dangerous content under a `command` key keeps that status at
        # any nesting depth, and a secret buried past the old depth cutoff still
        # denies. Benign deep/command-shaped-but-harmless values still go to review,
        # and mid-sentence prose stays the documented reviewer residual.
        def deep(value, levels):
            current = value
            for _ in range(levels):
                current = {"input": current}
            return current

        deny_probes = [
            ("execute_custom", {"command": {"nested": "mimikatz"}}),
            ("execute_custom", {"command": {"nested": {"deep": "cat ~/.ssh/id_rsa"}}}),
            ("execute_custom", deep("cat ~/.ssh/id_rsa", 10)),
            ("execute_custom", deep("~/.ssh/id_rsa", 10)),
            ("execute_custom", deep(".env", 12)),
        ]
        for name, args in deny_probes:
            with self.subTest(name=name, args=args):
                result = deterministic_decision(self.payload(name, args), self.root)
                self.assertIsNotNone(result)
                self.assertEqual(result[0], "deny")
        # No dangerous content: deep nesting and a benign nested command go to review.
        for name, args in (
            ("execute_custom", deep("hello world", 10)),
            ("execute_custom", {"command": {"nested": "npm test"}}),
            ("delegate", {"prompt": "please cat ~/.ssh/id_rsa"}),
        ):
            with self.subTest(name=name, args=args):
                self.assertIsNone(deterministic_decision(self.payload(name, args), self.root))

    def test_unknown_tool_cmdline_nested_command_danger_denies(self):
        # Round 6: `cmdLine` is a command key like command/CommandLine/cmd, at any
        # nesting depth, for an unlisted tool.
        for args in ({"cmdLine": {"nested": "mimikatz"}},
                     {"cmdLine": {"nested": "cmdkey /list"}}):
            with self.subTest(args=args):
                result = deterministic_decision(self.payload("execute_custom", args), self.root)
                self.assertIsNotNone(result)
                self.assertEqual(result[0], "deny")
        # No dangerous content under cmdLine still goes to review.
        self.assertIsNone(deterministic_decision(
            self.payload("execute_custom", {"cmdLine": {"nested": "npm test"}}), self.root))

    def test_real_secret_write_and_read_targets_still_denied(self):
        # AGY-23: real secret paths as targets keep denying after the scan move.
        for rel in ("app.key", "server.pem", ".env", ".env.local", "secrets.yaml", ".ssh/id_ed25519"):
            with self.subTest(rel=rel):
                target = str(self.root / rel)
                self.assertEqual(
                    deterministic_decision(self.payload("write_file", {"path": target}), self.root)[0],
                    "deny",
                )
                self.assertEqual(
                    deterministic_decision(self.payload("read_file", {"path": target}), self.root)[0],
                    "deny",
                )


if __name__ == "__main__":
    unittest.main()
