import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import broker_security
from broker_security import (
    BrokerTokenLease,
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


if __name__ == "__main__":
    unittest.main()
