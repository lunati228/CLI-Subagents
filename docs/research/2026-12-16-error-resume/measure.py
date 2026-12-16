"""One fake OpenCode job that loses its connection until the on_limit hook has run.

python docs/research/2026-12-16-error-resume/measure.py <src folder>   # prints one JSON line
Uses only tests/fake_opencode.py and a temporary CLI_SUBAGENTS_HOME.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, sys.argv[1])

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    root = Path(folder).resolve()
    home, project, marker, hook = root / "csa", root / "project", root / "switched", root / "hook.py"
    home.mkdir()
    project.mkdir()
    hook.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('ok')\nprint('new exit')\n")
    for name in list(os.environ):
        if name.startswith(("OPENCODE_", "CSA_", "CLI_SUBAGENTS_")):
            os.environ.pop(name)
    os.environ.update({
        "CLI_SUBAGENTS_HOME": str(home), "HOME": str(root), "USERPROFILE": str(root),
        "CLAUDE_CONFIG_DIR": str(root / "claude"), "CODEX_HOME": str(root / "codex"),
        "CLI_SUBAGENTS_OPENCODE_COMMAND": json.dumps([sys.executable, str(REPO / "tests" / "fake_opencode.py")]),
        "FAKE_OPENCODE_SCENARIO": "transport", "FAKE_OPENCODE_FAIL_UNTIL": str(marker),
        **{f"XDG_{name}_HOME": str(root / name.lower()) for name in ("DATA", "CONFIG", "STATE", "CACHE")},
    })
    command = json.dumps(f'"{sys.executable}" "{hook}"')
    (home / "config.toml").write_text(f"[opencode]\non_limit = {command}\non_limit_for_errors = true\n", encoding="utf-8")
    from cli_subagents import jobs
    from cli_subagents.runner import Runner

    record = jobs.create_job(runtime="opencode", prompt="task", cwd=str(project), access="read", start=False)
    started = time.monotonic()
    Runner(record["job_id"]).run()
    status = jobs.read_status(record["job_id"])
    print(json.dumps({"outcome": status["outcome"], "attempts": len(status["attempts"]), "hook_ran": marker.exists(),
                      "wall_seconds": round(time.monotonic() - started, 2)}))
