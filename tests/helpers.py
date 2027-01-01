import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

FAKE_CLAUDE = Path(__file__).with_name("fake_claude.py")
FAKE_CODEX = Path(__file__).with_name("fake_codex.py")


def stop_job_runners(home: Path, wait: float = 2.0) -> None:
    """Ask the jobs a test left running to stop, so its folder can be removed.

    Uses the runner's own cancel marker and kills only a worker whose PID still
    belongs to the same process (checked by start time), never a bare PID.
    """

    from cli_subagents.fsutil import kill_tree, read_json, same_process

    active = []
    for folder in (home / "jobs").glob("*"):
        status = read_json(folder / "status.json", {}) or {}
        if status.get("state") not in ("queued", "starting", "running"):
            continue
        active.append(folder)
        try:
            (folder / "cancel").write_text("test teardown", encoding="utf-8")
        except OSError:
            pass
        pid, started = status.get("child_pid"), status.get("child_started")
        try:
            if pid and started is not None and same_process(int(pid), int(started)):
                kill_tree(int(pid))
        except (OSError, TypeError, ValueError):
            pass
    deadline = time.monotonic() + wait
    while active and time.monotonic() < deadline:
        active = [f for f in active if (read_json(f / "status.json", {}) or {}).get("state") in ("queued", "starting", "running")]
        time.sleep(0.1)


class TempHome(unittest.TestCase):
    """Isolated CLI_SUBAGENTS_HOME, primary setup and fake claude binary."""

    def setUp(self):
        from cli_subagents import fsutil, usage_view

        temp_parent = tempfile.gettempdir()
        repo_dir = str(Path(__file__).resolve().parents[1])
        # The fake Claude transcript includes the temp path twice, once in the
        # account home and again in the encoded project name.
        if os.name == "nt" and len(temp_parent) > 80 and len(repo_dir) < len(temp_parent):
            temp_parent = repo_dir
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=temp_parent))).resolve()
        self._runners = []
        self.enterContext(patch.object(fsutil, "_SPAWNED", self._runners))
        # X-1: admission's Claude refresh must not spawn the (fake) CLI in unrelated tests;
        # the test that covers it restores the real refresh and mocks the observation.
        self._real_refresh_claude = usage_view.refresh_claude
        self.enterContext(patch.object(usage_view, "refresh_claude", lambda config: None))
        self.home = self.root / "csa"
        self.primary = self.root / "primary"
        self.project = self.root / "project"
        self.user_home = self.root / "user"
        for folder in (self.home, self.primary, self.project, self.user_home):
            folder.mkdir()
        self.record = self.root / "record.jsonl"
        self.enterContext(patch.dict(
            os.environ,
            {
                "CLI_SUBAGENTS_HOME": str(self.home),
                "HOME": str(self.user_home),
                "USERPROFILE": str(self.user_home),
                "CLAUDE_CONFIG_DIR": str(self.root / "claude-config"),
                "CODEX_HOME": str(self.root / "codex-config"),
                "CLI_SUBAGENTS_CLAUDE_COMMAND": json.dumps([sys.executable, str(FAKE_CLAUDE)]),
                "CLI_SUBAGENTS_CODEX_COMMAND": json.dumps([sys.executable, str(FAKE_CODEX)]),
                "CLI_SUBAGENTS_AGY_COMMAND": json.dumps([sys.executable, str(Path(__file__).with_name("fake_agy.py"))]),
                "FAKE_CLAUDE_RECORD": str(self.record),
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            },
        ))
        self.addCleanup(self._stop_runners)
        for key in ("CLI_SUBAGENTS_DEPTH", "CLI_SUBAGENTS_JOB_ID", "FAKE_CLAUDE_LIMITED", "FAKE_CLAUDE_SCENARIO"):
            os.environ.pop(key, None)
        # A developer running tests from a real agent shell is not the test's caller.
        for key in list(os.environ):
            if (key == "GIT_CONFIG_COUNT" or key.startswith((
                    "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_", "CODEX_THREAD", "CODEX_SANDBOX", "CODEX_SESSION", "ANTIGRAVITY_"))
                    or key in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_AGENT",
                        "CLAUDE_CODE_HOST_SESSION_ID",
                        "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ORGANIZATION_UUID", "CLAUDE_CODE_USER_EMAIL")):
                os.environ.pop(key)

    def _stop_runners(self):
        try:
            stop_job_runners(self.home)
        finally:
            # A terminal status can arrive before the runner exits. Reap only
            # the processes this fixture started, before removing their logs.
            for process in self._runners:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    def write_config(self, accounts=("a1", "a2"), failover="on-limit", extra=""):
        lines = [
            "[claude]",
            f"primary = {json.dumps(str(self.primary))}",
            f'failover = "{failover}"',
            extra,
        ]
        for name in accounts:
            lines += ["[[claude.accounts]]", f'name = "{name}"', f"home = {json.dumps(str(self.root / 'homes' / name))}"]
        (self.home / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def records(self):
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text(encoding="utf-8").splitlines() if line.strip()]
