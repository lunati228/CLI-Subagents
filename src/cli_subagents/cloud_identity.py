"""Compare login identities using the pinned Codex client's public, read-only account method."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time


@contextmanager
def probe_dir(scratch):
    """Windows can keep an exited child's working directory locked briefly."""
    temp = tempfile.TemporaryDirectory(dir=scratch)
    try:
        yield temp.name
    finally:
        for delay in (0.1, 0.4, 1, 2, 4, 8):
            try:
                temp.cleanup()
                break
            except PermissionError:
                time.sleep(delay)
        else:
            temp.cleanup()


def chatgpt_id(binary: str, env: dict[str, str], auth_options: list[str], scratch=None, *, workspace=False, binding=None):
    """Return only the opaque user ID in memory. Never print account responses."""
    with probe_dir(scratch) as empty:
        server = subprocess.Popen(
            [binary, "app-server", "--stdio", *auth_options],
            cwd=empty, env={**env, "CODEX_SQLITE_HOME": str(Path(empty) / "db")},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        def request(method, params, number=None):
            data = {"method": method, "params": params}
            if number is not None:
                data["id"] = number
            server.stdin.write(json.dumps(data).encode() + b"\n")
            server.stdin.flush()
            if number is None:
                return
            for line in server.stdout:
                reply = json.loads(line)
                if reply.get("id") == number and not reply.get("method"):
                    return reply.get("result")

        timer = threading.Timer(180, server.kill)
        timer.start()
        try:
            if not request("initialize", {"clientInfo": {"name": "csa_identity", "version": "1"}}, 1):
                return None
            request("initialized", {})
            result = request("account/read", {"refreshToken": False}, 2)
            if isinstance(result, dict) and (result.get("account") or {}).get("type") == "chatgpt":
                user = result.get("userId")
                if isinstance(user, str) and user.strip():
                    if workspace or binding:
                        limits = request("account/rateLimits/read", {}, 3)
                        account = limits.get("accountId") if isinstance(limits, dict) else None
                        if binding:
                            if not account or limits.get("ordinaryUsageAllowed") is not True:
                                return None
                            return hashlib.sha256(json.dumps([binding, user, account]).encode()).hexdigest()
                        return account
                    return user
        except (ValueError, AttributeError, OSError):
            return None
        finally:
            timer.cancel()
            try:
                server.stdin.close()
                server.wait(timeout=10)
            except (subprocess.TimeoutExpired, OSError):
                server.kill()
                server.wait()
            server.stdout.close()
