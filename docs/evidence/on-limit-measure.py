"""Measure the limited-once job before and after the `on_limit` hook.

A fake Codex worker is usage-limited until a marker file exists; the configured
`on_limit` command creates the marker. Before the hook existed the same job
ended `usage_limit` with the command never run; after, it succeeds on the same
account after one hook run. Prints one JSON line.

Run from the repository root:  python docs/evidence/on-limit-measure.py
Uses only the fake CLI in tests/ and a temporary CLI_SUBAGENTS_HOME.
"""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tests"))


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="on-limit-measure-", dir=str(REPO))).resolve()
    try:
        home = root / "csa"
        project = root / "project"
        for folder in (home, project, root / "user"):
            folder.mkdir(parents=True)
        marker = root / "switched.marker"
        hook_count = root / "hook-count.txt"
        hook = root / "hook.py"
        hook.write_text(
            "from pathlib import Path\n"
            f"Path({str(hook_count)!r}).open('a').write('x\\n')\n"
            "print('switched')\n"
            f"Path({str(marker)!r}).write_text('ok')\n"
            "print('hook done')\n",
            encoding="utf-8",
        )
        os.environ.update({
            "CLI_SUBAGENTS_HOME": str(home),
            "HOME": str(root / "user"),
            "USERPROFILE": str(root / "user"),
            "CLAUDE_CONFIG_DIR": str(root / "claude-config"),
            "CODEX_HOME": str(root / "codex-config"),
            "CLI_SUBAGENTS_CODEX_COMMAND": json.dumps([sys.executable, str(REPO / "tests" / "fake_codex.py")]),
            "FAKE_CLAUDE_RECORD": str(root / "record.jsonl"),
            "FAKE_CODEX_LIMIT_UNTIL_MARKER": str(marker),
            "PYTHONPATH": str(REPO / "src"),
        })
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy"):
            os.environ.pop(key, None)
        (home / "config.toml").write_text(
            "[codex]\n"
            f"primary = {json.dumps(str(root / 'codex-primary'))}\n"
            "include_primary = false\n"
            'failover = "off"\n'
            'proxy = "http://127.0.0.1:25345"\n'
            "on_limit = " + json.dumps('"' + sys.executable + '" "' + str(hook) + '"') + "\n"
            "on_limit_timeout = 120\n"
            "on_limit_retries = 3\n\n"
            "[[codex.accounts]]\n"
            'name = "a1"\n'
            f"home = {json.dumps(str(root / 'codex' / 'a1'))}\n",
            encoding="utf-8",
        )
        from cli_subagents import jobs
        from cli_subagents.runner import Runner

        record = jobs.create_job(runtime="codex", prompt="task", cwd=str(project), access="read", start=False)
        runner = Runner(record["job_id"])
        started = time.monotonic()
        code = runner.run()
        wall = time.monotonic() - started
        status = jobs.read_status(runner.job_id)
        runs = len([line for line in hook_count.read_text(encoding="utf-8").splitlines() if line]) \
            if hook_count.exists() else 0
        print(json.dumps({
            "outcome": status.get("outcome"),
            "runner_exit_code": code,
            "wall_seconds": round(wall, 3),
            "attempts": len(status.get("attempts", [])),
            "on_limit_runs": runs,
        }))
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
