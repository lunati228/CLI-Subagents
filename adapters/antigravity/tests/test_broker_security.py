import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import types
import unittest
from unittest.mock import patch

import broker_security
from broker_security import (
    BrokerTokenLease,
    MAX_REQUEST_BYTES,
    consume_approval,
    issue_approval,
    parse_request,
    read_request_bytes,
    request_digest,
)


class BrokerSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.requests = self.root / "requests"
        self.approvals = self.root / "approvals"
        self.requests.mkdir()
        self.secret = self.root / "secret.bin"
        self.secret.write_bytes(b"s" * 32)
        self.approval_id = "a" * 32
        self.runtime_patch = patch.dict(
            "os.environ", {"ANTIGRAVITY_BRIDGE_RUNTIME_SECRET": "b" * 64}
        )
        self.runtime_patch.start()

    def tearDown(self):
        self.runtime_patch.stop()
        self.temp.cleanup()

    def request(self, command="Write-Output OK"):
        path = self.requests / "request.json"
        path.write_text(
            json.dumps(
                {
                    "cwd": str(self.root),
                    "command": command,
                    "timeout_seconds": 30,
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_one_use_approval_round_trip(self):
        path = self.request()
        raw = read_request_bytes(path)
        parsed = parse_request(raw, project_root=self.root, request_dir=self.requests)
        issue_approval(
            approval_id=self.approval_id,
            raw_request=raw,
            parsed_request=parsed,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        record = consume_approval(
            approval_id=self.approval_id,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        self.assertEqual(record["project_root"], str(self.root))
        with self.assertRaises(FileNotFoundError):
            consume_approval(
                approval_id=self.approval_id,
                secret_path=self.secret,
                approval_dir=self.approvals,
            )

    def test_modified_request_has_no_approval(self):
        path = self.request()
        raw = read_request_bytes(path)
        parsed = parse_request(raw, project_root=self.root, request_dir=self.requests)
        issue_approval(
            approval_id=self.approval_id,
            raw_request=raw,
            parsed_request=parsed,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        modified = raw.replace(b"OK", b"NOT_OK")
        record = consume_approval(
            approval_id=self.approval_id,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        self.assertNotEqual(record["request_sha256"], request_digest(modified))

    def test_wrong_runtime_cannot_consume_approval(self):
        path = self.request()
        raw = read_request_bytes(path)
        parsed = parse_request(raw, project_root=self.root, request_dir=self.requests)
        issue_approval(
            approval_id=self.approval_id,
            raw_request=raw,
            parsed_request=parsed,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        with patch.dict(
            "os.environ", {"ANTIGRAVITY_BRIDGE_RUNTIME_SECRET": "c" * 64}
        ):
            with self.assertRaises(ValueError):
                consume_approval(
                    approval_id=self.approval_id,
                    secret_path=self.secret,
                    approval_dir=self.approvals,
                )
        record = consume_approval(
            approval_id=self.approval_id,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        self.assertEqual(record["approval_id"], self.approval_id)

    def test_rejects_cwd_outside_project(self):
        path = self.request()
        value = json.loads(path.read_text())
        value["cwd"] = str(self.root.parent)
        raw = json.dumps(value).encode()
        with self.assertRaises(ValueError):
            parse_request(raw, project_root=self.root, request_dir=self.requests)

    def test_rejects_extra_request_fields(self):
        path = self.request()
        value = json.loads(path.read_text())
        value["extra"] = True
        with self.assertRaises(ValueError):
            parse_request(
                json.dumps(value).encode(),
                project_root=self.root,
                request_dir=self.requests,
            )

    def test_token_lease_is_exclusive_across_processes(self):
        local_app_data = self.root / "local"
        state = local_app_data / "Codex" / "antigravity-bridge"
        state.mkdir(parents=True)
        token = "d" * 32
        (state / "broker-tokens.json").write_text(
            json.dumps([token]), encoding="utf-8"
        )
        child_code = (
            "import sys\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
            "from broker_security import BrokerTokenLease\n"
            "with BrokerTokenLease(timeout_seconds=2):\n"
            " print('LOCKED', flush=True)\n"
            " sys.stdin.read(1)\n"
        )
        env = dict(os.environ)
        env["LOCALAPPDATA"] = str(local_app_data)
        process = subprocess.Popen(
            [sys.executable, "-c", child_code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            self.assertEqual(process.stdout.readline().strip(), "LOCKED")
            with patch.dict("os.environ", {"LOCALAPPDATA": str(local_app_data)}):
                broker_security._AVAILABLE_TOKENS = None
                with self.assertRaises(TimeoutError):
                    with BrokerTokenLease(timeout_seconds=0.2):
                        pass
        finally:
            process.stdin.write("x")
            process.stdin.flush()
            process.stdin.close()
            process.wait(timeout=5)
            process.stdout.close()
            process.stderr.close()
        with patch.dict("os.environ", {"LOCALAPPDATA": str(local_app_data)}):
            broker_security._AVAILABLE_TOKENS = None
            with BrokerTokenLease(timeout_seconds=1) as leased:
                self.assertEqual(leased, token)

    def test_rejects_relative_and_network_cwd_and_signs_resolved_cwd(self):
        # AGY-4 & AGY-7: relative cwd and UNC cwd rejected; signed approval binds resolved cwd.
        for bad_cwd in (".", "sub", r"\\attacker\share"):
            raw = json.dumps({"cwd": bad_cwd, "command": "echo hi", "timeout_seconds": 10}).encode()
            with self.assertRaises(ValueError, msg=bad_cwd):
                parse_request(raw, project_root=self.root, request_dir=self.requests)
        path = self.request()
        raw = read_request_bytes(path)
        parsed = parse_request(raw, project_root=self.root, request_dir=self.requests)
        issue_approval(
            approval_id=self.approval_id,
            raw_request=raw,
            parsed_request=parsed,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        record = consume_approval(
            approval_id=self.approval_id,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        self.assertEqual(record.get("cwd"), str(self.root))

    def test_approved_exec_sanitized_env_allowlist_and_absolute_taskkill(self):
        # AGY-8 & AGY-9: strict env allowlist and absolute System32\taskkill.exe on timeout.
        import approved_exec

        with patch.dict(
            os.environ,
            {
                "DATABASE_URL": "postgres://user:pass@host/db",
                "PIP_INDEX_URL": "https://user:pass@pypi.internal/simple",
                "ANTIGRAVITY_BRIDGE_RUNTIME_SECRET": "b" * 64,
                "PATH": os.environ.get("PATH", ""),
            },
            clear=False,
        ):
            env = approved_exec.sanitized_environment()
        self.assertNotIn("DATABASE_URL", env)
        self.assertNotIn("PIP_INDEX_URL", env)
        self.assertNotIn("ANTIGRAVITY_BRIDGE_RUNTIME_SECRET", env)
        self.assertIn("PATH", env)

        fake_proc = unittest.mock.Mock(pid=4321)
        fake_proc.wait.side_effect = [subprocess.TimeoutExpired("cmd", 1), 0]
        with (
            patch.object(approved_exec.os, "name", "nt"),
            patch.object(approved_exec.subprocess, "Popen", return_value=fake_proc),
            patch.object(approved_exec.subprocess, "run") as run_mock,
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                approved_exec.run_approved_command("echo hi", str(self.root), 1)
        argv = run_mock.call_args.args[0]
        self.assertTrue(argv[0].lower().endswith("\\system32\\taskkill.exe"), argv)
        self.assertIn("env", run_mock.call_args.kwargs)


    def test_previous_launch_approval_rejected_after_restart(self):
        # AGY-14: approvals bind to a per-launch identity, not a persistent secret.
        path = self.request()
        raw = read_request_bytes(path)
        parsed = parse_request(raw, project_root=self.root, request_dir=self.requests)
        issue_approval(
            approval_id=self.approval_id,
            raw_request=raw,
            parsed_request=parsed,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        fresh = broker_security.new_runtime_secret()
        self.assertRegex(fresh, r"^[0-9a-f]{64}$")
        self.assertNotEqual(fresh, "b" * 64)
        with patch.dict("os.environ", {"ANTIGRAVITY_BRIDGE_RUNTIME_SECRET": fresh}):
            with self.assertRaises(ValueError):
                consume_approval(
                    approval_id=self.approval_id,
                    secret_path=self.secret,
                    approval_dir=self.approvals,
                )
        record = consume_approval(
            approval_id=self.approval_id,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        self.assertEqual(record["approval_id"], self.approval_id)

    def test_launch_generates_fresh_runtime_secret_each_launch(self):
        # AGY-14: launch_mcp must not reuse the persistent runtime-secret file.
        import launch_mcp

        seen: list[str | None] = []
        fake_server = types.SimpleNamespace(
            mcp=types.SimpleNamespace(
                run=lambda *a, **k: seen.append(
                    os.environ.get("ANTIGRAVITY_BRIDGE_RUNTIME_SECRET")
                )
            )
        )
        previous = sys.modules.get("mcp_server")
        sys.modules["mcp_server"] = fake_server
        try:
            with patch.dict(
                os.environ,
                {
                    "ANTIGRAVITY_BRIDGE_RUNTIME_SECRET_FILE": str(
                        self.root / "missing-runtime-secret.txt"
                    )
                },
                clear=False,
            ):
                os.environ.pop("ANTIGRAVITY_BRIDGE_RUNTIME_SECRET", None)
                launch_mcp.main()
                launch_mcp.main()
        finally:
            if previous is None:
                sys.modules.pop("mcp_server", None)
            else:
                sys.modules["mcp_server"] = previous
        self.assertEqual(len(seen), 2)
        for value in seen:
            self.assertIsNotNone(value)
            self.assertRegex(value, r"^[0-9a-f]{64}$")
        self.assertNotEqual(seen[0], seen[1])

    def test_issue_blocks_while_slot_lock_held_so_consume_cannot_delete_newer(self):
        # AGY-15: issuance is serialized with consumption per approval slot.
        path = self.request()
        raw = read_request_bytes(path)
        parsed = parse_request(raw, project_root=self.root, request_dir=self.requests)
        issue_approval(
            approval_id=self.approval_id,
            raw_request=raw,
            parsed_request=parsed,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        done = threading.Event()
        errors: list[Exception] = []

        def issue_b() -> None:
            try:
                issue_approval(
                    approval_id=self.approval_id,
                    raw_request=raw,
                    parsed_request=parsed,
                    secret_path=self.secret,
                    approval_dir=self.approvals,
                )
                done.set()
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        with broker_security._approval_slot_lock(self.approvals, self.approval_id):
            thread = threading.Thread(target=issue_b)
            thread.start()
            self.assertFalse(done.wait(0.3))
        thread.join(timeout=5)
        self.assertTrue(done.is_set())
        self.assertEqual(errors, [])
        record = consume_approval(
            approval_id=self.approval_id,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        self.assertEqual(record["approval_id"], self.approval_id)

    def test_read_request_bytes_rejects_symlink_entry(self):
        # AGY-16: mocked lstat (O_NOFOLLOW unavailable on Windows; symlink
        # creation privilege varies) must still reject a link entry.
        target = self.request()
        fake = types.SimpleNamespace(
            st_mode=stat.S_IFLNK | 0o777,
            st_dev=1,
            st_ino=2,
            st_size=10,
            st_file_attributes=0,
        )
        with patch.object(broker_security.os, "lstat", return_value=fake):
            with self.assertRaises(ValueError):
                read_request_bytes(target)

    def test_read_request_bytes_rejects_real_symlink_when_possible(self):
        target = self.request()
        link = self.requests / "link.json"
        try:
            link.symlink_to(target)
        except OSError as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        with self.assertRaises(ValueError):
            read_request_bytes(link)

    def test_read_request_bytes_rejects_oversized_file(self):
        oversized = self.requests / "oversized.json"
        oversized.write_bytes(b"x" * (MAX_REQUEST_BYTES + 1))
        with self.assertRaises(ValueError):
            read_request_bytes(oversized)

    def test_capped_read_rejects_data_beyond_limit(self):
        # AGY-16: the read itself is capped at MAX+1 even if size lied.
        with self.assertRaises(ValueError):
            broker_security._read_capped(io.BytesIO(b"x" * (MAX_REQUEST_BYTES + 1)))
        data = broker_security._read_capped(io.BytesIO(b"x" * MAX_REQUEST_BYTES))
        self.assertEqual(len(data), MAX_REQUEST_BYTES)

    def test_approved_command_uses_powershell_on_windows(self):
        # AGY-18: AGY run_command text is PowerShell on Windows, not cmd.exe.
        import approved_exec

        fake_proc = unittest.mock.Mock(pid=4321)
        fake_proc.wait.return_value = 0
        with (
            patch.object(approved_exec.os, "name", "nt"),
            patch.object(approved_exec.subprocess, "Popen", return_value=fake_proc) as popen,
        ):
            rc = approved_exec.run_approved_command("Write-Output OK", str(self.root), 5)
        self.assertEqual(rc, 0)
        argv = popen.call_args.args[0]
        self.assertTrue(argv[0].lower().endswith("powershell.exe"), argv)
        self.assertIn("-Command", argv)
        self.assertEqual(argv[-1], "Write-Output OK")
        self.assertFalse(popen.call_args.kwargs.get("shell", False))

    def test_approved_command_uses_posix_sh_on_posix(self):
        import approved_exec

        fake_proc = unittest.mock.Mock(pid=4321)
        fake_proc.wait.return_value = 0
        with (
            patch.object(approved_exec.os, "name", "posix"),
            patch.object(approved_exec.subprocess, "Popen", return_value=fake_proc) as popen,
        ):
            rc = approved_exec.run_approved_command("echo hi", str(self.root), 5)
        self.assertEqual(rc, 0)
        argv = popen.call_args.args[0]
        self.assertEqual(argv, ["/bin/sh", "-c", "echo hi"])
        self.assertFalse(popen.call_args.kwargs.get("shell", False))

    def test_consume_rejects_oversized_approval_record(self):
        # Approval reads are capped: a padded-to-capacity record fails closed.
        path = self.request()
        raw = read_request_bytes(path)
        parsed = parse_request(raw, project_root=self.root, request_dir=self.requests)
        approval_path = issue_approval(
            approval_id=self.approval_id,
            raw_request=raw,
            parsed_request=parsed,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        record_bytes = approval_path.read_bytes()
        padding = broker_security.MAX_APPROVAL_BYTES + 1 - len(record_bytes)
        approval_path.write_bytes(record_bytes + b" " * padding)
        with self.assertRaises(ValueError):
            consume_approval(
                approval_id=self.approval_id,
                secret_path=self.secret,
                approval_dir=self.approvals,
            )

    def test_identity_differs_skips_zero_inode_as_documented_remnant(self):
        # AGY-16 remnant (documented, not "fixed"): filesystems reporting
        # st_ino == 0 cannot distinguish file objects, so identity comparison
        # is skipped there instead of rejecting every legitimate consume/read
        # (0 == 0 would never match a real nonzero inode, and nonzero-vs-zero
        # must not be treated as a proven swap). Nonzero identities still differ.
        def fake(dev, ino):
            return types.SimpleNamespace(st_dev=dev, st_ino=ino)

        differs = broker_security._identity_differs
        self.assertTrue(differs(fake(1, 10), fake(1, 11)))
        self.assertTrue(differs(fake(2, 10), fake(1, 10)))
        self.assertFalse(differs(fake(1, 10), fake(1, 10)))
        self.assertFalse(differs(fake(1, 0), fake(1, 10)))
        self.assertFalse(differs(fake(1, 10), fake(1, 0)))
        self.assertFalse(differs(fake(1, 0), fake(2, 0)))

    def test_read_request_bytes_accepts_zero_inode_lstat(self):
        # AGY-16 remnant pin: a zero-inode lstat (FS reporting no inode) must
        # not reject an otherwise valid request read.
        path = self.request()
        raw = path.read_bytes()
        real_stat = path.stat()
        fake_zero = types.SimpleNamespace(
            st_dev=real_stat.st_dev,
            st_ino=0,
            st_mode=real_stat.st_mode,
            st_size=real_stat.st_size,
            st_file_attributes=0,
        )
        with patch.object(broker_security.os, "lstat", return_value=fake_zero):
            self.assertEqual(read_request_bytes(path), raw)

    def test_token_restored_when_lock_setup_fails(self):
        # AGY-29: a token popped before lock acquisition must never be lost.
        token = "e" * 32
        original = broker_security._AVAILABLE_TOKENS
        broker_security._AVAILABLE_TOKENS = [token]
        try:
            with patch.object(
                broker_security, "_token_lock_path", side_effect=OSError("mkdir denied")
            ):
                with self.assertRaises(TimeoutError):
                    with BrokerTokenLease(timeout_seconds=0.3):
                        pass
            self.assertEqual(broker_security._AVAILABLE_TOKENS, [token])
            with patch.object(
                broker_security, "_try_lock_token", side_effect=RuntimeError("boom")
            ):
                with self.assertRaises(RuntimeError):
                    with BrokerTokenLease(timeout_seconds=0.3):
                        pass
            self.assertEqual(broker_security._AVAILABLE_TOKENS, [token])
        finally:
            broker_security._AVAILABLE_TOKENS = original

    def _write_inheritance_scripts(self):
        # AGY-14 subprocess chain: fake-agy spawns the hook child with no
        # env= argument, so the hook inherits fake-agy's environment exactly
        # as the real chain (launch_mcp -> server -> agy -> hook/broker)
        # relies on process-environment inheritance, never an explicit env.
        adapter_dir = repr(str(Path(__file__).resolve().parents[1]))
        scripts = {
            "hook_issue.py": textwrap.dedent(
                """\
                import sys
                from pathlib import Path
                sys.path.insert(0, __ADAPTER_DIR__)
                from broker_security import issue_approval, parse_request, read_request_bytes
                root = Path(sys.argv[1])
                requests = Path(sys.argv[2])
                secret = Path(sys.argv[3])
                approvals = Path(sys.argv[4])
                approval_id = sys.argv[5]
                raw = read_request_bytes(requests / "request.json")
                parsed = parse_request(raw, project_root=root, request_dir=requests)
                issue_approval(
                    approval_id=approval_id,
                    raw_request=raw,
                    parsed_request=parsed,
                    secret_path=secret,
                    approval_dir=approvals,
                )
                print("ISSUED", approval_id, flush=True)
                """
            ),
            "fake_agy.py": textwrap.dedent(
                """\
                import subprocess
                import sys
                # No env= here: the hook child inherits this process's env.
                result = subprocess.run([sys.executable, sys.argv[1], *sys.argv[2:]])
                sys.exit(result.returncode)
                """
            ),
            "broker_consume.py": textwrap.dedent(
                """\
                import sys
                from pathlib import Path
                sys.path.insert(0, __ADAPTER_DIR__)
                from broker_security import consume_approval
                record = consume_approval(
                    approval_id=sys.argv[3],
                    secret_path=Path(sys.argv[1]),
                    approval_dir=Path(sys.argv[2]),
                )
                print("CONSUMED", record["approval_id"], flush=True)
                """
            ),
        }
        paths = {}
        for name, source in scripts.items():
            path = self.root / name
            path.write_text(
                source.replace("__ADAPTER_DIR__", adapter_dir), encoding="utf-8"
            )
            paths[name] = path
        return paths["fake_agy.py"], paths["hook_issue.py"], paths["broker_consume.py"]

    def test_runtime_secret_reaches_hook_and_broker_via_env_inheritance(self):
        # AGY-14: the per-launch secret set by setUp in this process's env
        # must reach a hook two subprocess levels down (fake-agy -> hook,
        # both spawned with no env=) and a broker child the same way.
        self.request()
        fake_agy, hook, broker = self._write_inheritance_scripts()
        hook_args = [
            sys.executable,
            str(fake_agy),
            str(hook),
            str(self.root),
            str(self.requests),
            str(self.secret),
            str(self.approvals),
            self.approval_id,
        ]
        # No env= on either spawn: pure inheritance from this test process.
        agy_result = subprocess.run(
            hook_args, capture_output=True, text=True, timeout=15
        )
        self.assertEqual(agy_result.returncode, 0, agy_result.stderr)
        self.assertIn("ISSUED " + self.approval_id, agy_result.stdout)

        broker_args = [
            sys.executable,
            str(broker),
            str(self.secret),
            str(self.approvals),
            self.approval_id,
        ]
        broker_result = subprocess.run(
            broker_args, capture_output=True, text=True, timeout=15
        )
        self.assertEqual(broker_result.returncode, 0, broker_result.stderr)
        self.assertIn("CONSUMED " + self.approval_id, broker_result.stdout)
        # One-use across processes: the inherited broker really consumed it.
        second = subprocess.run(
            broker_args, capture_output=True, text=True, timeout=15
        )
        self.assertNotEqual(second.returncode, 0, second.stdout)
        self.assertIn("FileNotFoundError", second.stderr)

    def test_runtime_secret_stripped_env_fails_closed_in_broker_and_hook(self):
        # AGY-14: with ANTIGRAVITY_BRIDGE_RUNTIME_SECRET stripped, a broker
        # subprocess must fail closed (ValueError, approval unconsumed) and
        # a hook reached through fake-agy must likewise issue nothing.
        self.request()
        fake_agy, hook, broker = self._write_inheritance_scripts()
        path = self.requests / "request.json"
        raw = read_request_bytes(path)
        parsed = parse_request(raw, project_root=self.root, request_dir=self.requests)
        issue_approval(
            approval_id=self.approval_id,
            raw_request=raw,
            parsed_request=parsed,
            secret_path=self.secret,
            approval_dir=self.approvals,
        )
        self.assertIn("ANTIGRAVITY_BRIDGE_RUNTIME_SECRET", os.environ)
        stripped_env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() != "ANTIGRAVITY_BRIDGE_RUNTIME_SECRET".upper()
        }
        self.assertNotIn("ANTIGRAVITY_BRIDGE_RUNTIME_SECRET", stripped_env)

        broker_args = [
            sys.executable,
            str(broker),
            str(self.secret),
            str(self.approvals),
            self.approval_id,
        ]
        stripped = subprocess.run(
            broker_args, env=stripped_env, capture_output=True, text=True, timeout=15
        )
        self.assertNotEqual(stripped.returncode, 0, stripped.stdout)
        self.assertIn(
            "ValueError: bridge runtime secret is missing or invalid",
            stripped.stderr,
        )
        # Unconsumed: the same broker child with inherited env now succeeds.
        inherited = subprocess.run(
            broker_args, capture_output=True, text=True, timeout=15
        )
        self.assertEqual(inherited.returncode, 0, inherited.stderr)
        self.assertIn("CONSUMED " + self.approval_id, inherited.stdout)

        # Stripped hook (fake-agy launched stripped, hook inherits that)
        # fails closed too and publishes no approval file.
        hook_id = "f" * 32
        hook_result = subprocess.run(
            [
                sys.executable,
                str(fake_agy),
                str(hook),
                str(self.root),
                str(self.requests),
                str(self.secret),
                str(self.approvals),
                hook_id,
            ],
            env=stripped_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertNotEqual(hook_result.returncode, 0, hook_result.stdout)
        self.assertIn(
            "ValueError: bridge runtime secret is missing or invalid",
            hook_result.stderr,
        )
        self.assertFalse((self.approvals / f"{hook_id}.json").exists())


if __name__ == "__main__":
    unittest.main()
